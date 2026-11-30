"""
Illustration placement: keep image placeholders where the source has them.

Two jobs share one locator:

    place_missing      translator safety net: a placeholder the model dropped is put
                       back where the source has it (was: by paragraph count, which
                       broke on CRLF sources and put every image under the title)
    scan / apply       repair for finished chapters: find placeholders far from their
                       source position, propose a new spot, move them on request
                       (the old translation is archived first)

Locating one placeholder:

    estimate   the share of source text before the image, mapped onto the same share
               of translated text (by characters), kept between the placeholders that
               are already in place
    AI check   the worker gets the source lines around the image and the numbered
               translated paragraphs near the estimate, and names the paragraph the
               image follows. The answer must quote that paragraph and land near the
               estimate, otherwise the estimate is used and the spot is marked unsure.

Positions are "slots" counted in text paragraphs: slot s puts the image after the
s-th text paragraph (0 = before the first). Placeholder paragraphs do not count, so
moving one image never shifts the slot of another.
"""

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from .placeholder import is_placeholder_line as _strict_ph, placeholder_filename as _strict_name

Log = Optional[Callable[[str], None]]

# A present placeholder is a repair candidate when its share of the text before it
# differs from the source by more than this (or it sits right under the title).
_DRIFT = 0.10
_SRC_BEFORE, _SRC_AFTER = 8, 5
_EXCERPT = 320


_TAG = re.compile(r"</?[a-z]{2,8}_preserve>", re.IGNORECASE)
_FILE = re.compile(r"[^\s{}\[\]()<>:/\\]+\.(?:jpe?g|png|gif|webp|bmp|avif|tiff?)", re.IGNORECASE)


_PAIRS = (("[", "]"), ("(", ")"), ("*", "*"), ("_", "_"), ('"', '"'), ("“", "”"), ("「", "」"))
# Model typos and translated labels: "Ilustration PlaceHolder", "Ilustrasi Placeholder".
_LOOSE = re.compile(r"^(?:image|illustration|ilustration|illustrasi|ilustrasi|gambar)\s*place\s?holder\b",
                    re.IGNORECASE)


def _unwrap(line: str) -> str:
    """Translations wrap the line in many ways: "[Illustration Placeholder: a.jpg]", "![…]", quotes, preserve tags."""
    s = _TAG.sub("", line).strip()
    while len(s) > 2:
        if s.startswith("!["):
            s = s[1:]
        if (s[0], s[-1]) not in _PAIRS:
            break
        s = s[1:-1].strip()
    return s


def is_placeholder_line(line: str) -> bool:
    s = _unwrap(line)
    return _strict_ph(s) or (len(s) < 200 and bool(_LOOSE.match(s)))


def _file(line: str) -> Optional[str]:
    """The image file a placeholder names ("00006.jpeg 第六章" and "{a.png}" included)."""
    s = _unwrap(line)
    name = _strict_name(s) or (s.split(":", 1)[1] if ":" in s else "")
    m = _FILE.search(name)
    return m.group(0).lower() if m else None


def normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _is_ph_para(p: str) -> bool:
    lines = [l for l in p.split("\n") if l.strip()]
    return bool(lines) and all(is_placeholder_line(l) for l in lines)


def _text_len(p: str) -> int:
    return sum(len(l.strip()) for l in p.split("\n") if l.strip() and not is_placeholder_line(l))


# ── layouts ─────────────────────────────────────────────────────────────────

def raw_layout(raw: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Non-empty source lines and every placeholder with its share of text before it."""
    lines = [l.strip() for l in normalize_newlines(raw).split("\n") if l.strip()]
    phs: List[Dict[str, Any]] = []
    chars = 0
    for i, line in enumerate(lines):
        if is_placeholder_line(line):
            f = _file(line)
            phs.append({"id": f"{len(phs)}:{f or ''}", "text": _unwrap(line), "file": f,
                        "line": i, "before": chars, "order": len(phs)})
        else:
            chars += len(line)
    for p in phs:
        p["ratio"] = p["before"] / chars if chars else 0.0
    return lines, phs


def split_body(translated: str) -> Tuple[List[str], str]:
    """Body paragraphs and the untouched glossary table tail."""
    from .extractor import strip_glossary_table
    full = normalize_newlines(translated)
    body = strip_glossary_table(full)
    if body and full.startswith(body) and len(body) < len(full):
        tail = full[len(body):]
    else:
        body, tail = full, ""
    return [p.strip() for p in body.split("\n\n") if p.strip()], tail


def join_body(paras: List[str], tail: str) -> str:
    body = "\n\n".join(paras)
    return body.rstrip() + "\n\n" + tail.lstrip("\n") if tail else body


Pos = Tuple[int, int]  # (paragraph index, line index)


def _match(raw_phs: List[Dict[str, Any]], paras: List[str]) -> Dict[int, Dict[str, Any]]:
    """
    Raw placeholder order → {pos, line} of the same placeholder in the translation.

    Named images match by file; unnamed ones ("Image PlaceHolder", or a file the
    translation renamed) take the next unclaimed placeholder between their matched
    neighbours, so a chapter of bare placeholders still lines up in order.
    """
    found = []
    for j, p in enumerate(paras):
        for k, line in enumerate(p.split("\n")):
            if is_placeholder_line(line):
                found.append({"pos": (j, k), "file": _file(line), "line": line.strip()})
    claimed: set = set()
    out: Dict[int, Dict[str, Any]] = {}
    for r in raw_phs:
        if not r["file"]:
            continue
        for i, f in enumerate(found):
            if i not in claimed and f["file"] == r["file"]:
                claimed.add(i)
                out[r["order"]] = f
                break
    raw_files = {r["file"] for r in raw_phs if r["file"]}
    for r in raw_phs:
        if r["order"] in out:
            continue
        lo = max((out[o]["pos"] for o in out if o < r["order"]), default=(-1, -1))
        hi = min((out[o]["pos"] for o in out if o > r["order"]), default=(10 ** 9, 0))
        for i, f in enumerate(found):
            if i in claimed or (f["file"] and f["file"] in raw_files):
                continue
            if lo < f["pos"] < hi:
                claimed.add(i)
                out[r["order"]] = f
                break
    return out


def _text_indices(paras: List[str]) -> List[int]:
    return [j for j, p in enumerate(paras) if not _is_ph_para(p)]


def _slot_at(paras: List[str], pos: Pos) -> int:
    j, k = pos
    before = sum(1 for i in range(j) if not _is_ph_para(paras[i]))
    # A placeholder line inside a text paragraph sits after that paragraph's text.
    return before + (1 if k > 0 and not _is_ph_para(paras[j]) else 0)


def _cum(paras: List[str]) -> List[int]:
    """cum[s] = text characters before slot s."""
    out = [0]
    for j in _text_indices(paras):
        out.append(out[-1] + _text_len(paras[j]))
    return out


def _slot_ratio(cum: List[int], slot: int) -> float:
    return cum[slot] / cum[-1] if cum[-1] else 0.0


def _estimate(cum: List[int], ratio: float, lo: int, hi: int) -> int:
    target = ratio * cum[-1]
    return min(range(lo, hi + 1), key=lambda s: abs(cum[s] - target))


def _remove(paras: List[str], positions: set) -> List[str]:
    """Drop placeholder lines at the given positions; a paragraph left empty disappears."""
    out: List[str] = []
    for j, p in enumerate(paras):
        kept = [line for k, line in enumerate(p.split("\n")) if (j, k) not in positions]
        if any(l.strip() for l in kept):
            out.append("\n".join(kept))
    return out


def _insert(paras: List[str], slot: int, text: str, order: int, raw_phs: List[Dict[str, Any]]) -> None:
    """Insert a placeholder paragraph at `slot`, after any image there that comes first in the source."""
    order_at = {f["pos"][0]: o for o, f in _match(raw_phs, paras).items()}
    t = _text_indices(paras)
    idx = (t[slot - 1] + 1) if slot > 0 and t else 0
    while idx < len(paras) and _is_ph_para(paras[idx]) and order_at.get(idx, -1) < order:
        idx += 1
    paras.insert(idx, text)


def _bounds(raw_ph: Dict[str, Any], anchors: Dict[int, int], n_slots: int) -> Tuple[int, int]:
    """Slots between the nearest placeholders in place before and after this one."""
    lo = max((s for o, s in anchors.items() if o < raw_ph["order"]), default=0)
    hi = min((s for o, s in anchors.items() if o > raw_ph["order"]), default=n_slots)
    return (lo, hi) if lo <= hi else (0, n_slots)


# ── AI locator ──────────────────────────────────────────────────────────────

_SYSTEM = (
    "You align an illustration in a translated light-novel chapter with its source. The source lines "
    "are numbered S1, S2, … and the marker ▶ ILLUSTRATION ◀ shows exactly where the illustration "
    "sits. The translation is shown as numbered paragraphs, possibly as several separate excerpts.\n"
    "Match by meaning, never by position:\n"
    "- after: the paragraph that translates the source line right before the marker. If that line "
    "was left untranslated, use the closest earlier source line that was translated. after_source "
    "is the label of the source line you matched.\n"
    "- before: the same for the source line right after the marker (or the closest later one).\n"
    "Use null when no shown paragraph translates any source line on that side.\n"
    "Reply with JSON only, nothing else: "
    "{\"after\": N, \"after_source\": \"S…\", \"after_quote\": \"first six words of paragraph N\", "
    "\"before\": M, \"before_source\": \"S…\", \"before_quote\": \"first six words of paragraph M\"}"
)

_CONFIRM_SYSTEM = (
    "You check where an illustration belongs in a translated light-novel chapter. The source shows "
    "the lines around the illustration. Two candidate spots in the translation are shown, A and B, "
    "each as the paragraph before and after the spot. Pick the spot whose surrounding paragraphs "
    "translate the source lines around the illustration. Answer with one letter: A, B, or N if "
    "neither matches."
)


def _clip(text: str, n: int = _EXCERPT) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 110].rstrip() + " … " + text[-100:].lstrip()


def _norm_words(text: str) -> List[str]:
    text = (text or "").lower().replace("’", "'").replace("‘", "'")
    return re.findall(r"[\w']+", text)


def _compact(text: str) -> str:
    return re.sub(r"[\s\"'“”‘’「」『』*_]+", "", (text or "").lower())


def _quote_matches(quote: str, para: str) -> bool:
    q = _norm_words(quote)[:6]
    if not q:
        # A line of only punctuation ("……."): compare the characters themselves.
        c = _compact(quote)
        return bool(c) and _compact(para).startswith(c)
    words = _norm_words(para)
    if len(q) == 1:
        return words[:1] == q
    return words[: len(q)] == q or " ".join(q) in " ".join(words)


def _response_text(response: Any) -> str:
    try:
        content = response.choices[0].message.content
    except Exception:
        return ""
    if isinstance(content, list):
        return "".join(str(c.get("text", "")) if isinstance(c, dict) else str(c) for c in content)
    return content or ""


def _parse(text: str) -> Optional[Dict[str, Any]]:
    for m in reversed(list(re.finditer(r"\{[^{}]*\"(?:after|before)\"[^{}]*\}", text or ""))):
        try:
            return json.loads(m.group(0))
        except Exception:
            continue
    return None


def _as_int(v) -> Optional[int]:
    try:
        return None if v is None or v == "" else int(str(v).strip().lstrip("S").lstrip("s"))
    except (TypeError, ValueError):
        return None


_SRC_QUOTE = ("「", "『", "“", '"', "«", "‘")


def _dialogue_estimate(raw_lines: List[str], raw_ph: Dict[str, Any], paras: List[str]) -> Optional[int]:
    """
    Slot from the dialogue order: when source and translation have the same number of
    dialogue lines, the k-th source line and the k-th quoted paragraph are the same
    utterance, so the image goes after the dialogue before it plus the narration
    lines in between (capped at the next dialogue).
    """
    from .chapter_check import is_dialogue
    text_lines = [(i, l) for i, l in enumerate(raw_lines) if not is_placeholder_line(l)]
    src_d = [i for i, l in text_lines if l.lstrip().startswith(_SRC_QUOTE)]
    t = _text_indices(paras)
    tr_d = [s + 1 for s, j in enumerate(t) if is_dialogue(paras[j])]  # slot right after each
    if not src_d or len(src_d) != len(tr_d):
        return None
    line = raw_ph["line"]
    k = sum(1 for i in src_d if i < line)
    if k == 0:
        between = sum(1 for i, _ in text_lines if i < line)
        return min(between, tr_d[0] - 1)
    between = sum(1 for i, _ in text_lines if src_d[k - 1] < i < line)
    cap = tr_d[k] - 1 if k < len(tr_d) else len(t)
    return min(tr_d[k - 1] + between, cap)


def _segments(centres: List[int], span: int, lo: int, hi: int) -> List[Tuple[int, int]]:
    """Merged slot ranges [a, b] around each centre, inside lo..hi."""
    ranges = sorted((max(lo, c - span), min(hi, c + span)) for c in centres)
    out: List[Tuple[int, int]] = []
    for a, b in ranges:
        if out and a <= out[-1][1] + 2:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _source_block(raw_lines: List[str], raw_ph: Dict[str, Any]) -> Tuple[str, Optional[int], Optional[int]]:
    """Numbered source lines around the image, and the labels right before / after it."""
    i = raw_ph["line"]
    before = [l for l in raw_lines[max(0, i - _SRC_BEFORE * 2): i]][-_SRC_BEFORE:]
    after = [l for l in raw_lines[i + 1: i + 1 + _SRC_AFTER * 2]][:_SRC_AFTER]
    out: List[str] = []
    n = 0
    last_before = first_after = None
    for l in before:
        if is_placeholder_line(l):
            out.append("[another illustration]")
            continue
        n += 1
        out.append(f"S{n} {_clip(l)}")
        last_before = n
    out.append("▶ ILLUSTRATION ◀")
    for l in after:
        if is_placeholder_line(l):
            out.append("[another illustration]")
            continue
        n += 1
        out.append(f"S{n} {_clip(l)}")
        if first_after is None:
            first_after = n
    return "\n".join(out), last_before, first_after


def _complete(client, system: str, user: str, log: Log) -> str:
    try:
        response = client.complete(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            stream=False, max_tokens=8000,
        )
        return _response_text(response)
    except Exception as e:
        if log:
            log(f"[Ilustrasi] AI gagal: {e}")
        return ""


def _ask(client, raw_lines: List[str], raw_ph: Dict[str, Any], paras: List[str],
         segments: List[Tuple[int, int]], log: Log) -> Optional[Dict[str, Any]]:
    """One model call. Returns {slot, sure} or None when the model found nothing."""
    src, last_before, first_after = _source_block(raw_lines, raw_ph)
    t = _text_indices(paras)
    shown: List[str] = []
    numbers: List[int] = []
    for a, b in segments:
        if shown:
            shown.append("[…]")
        for s in range(a + 1, min(b, len(t)) + 1):
            j = t[s - 1]
            shown.append(f"[{s}] {_clip(paras[j])}")
            numbers.append(s)
            k = j + 1
            # Images already in place help the model keep its bearings.
            while k < len(paras) and _is_ph_para(paras[k]):
                shown.append("    [illustration already here]")
                k += 1
    if not numbers:
        return None
    user = ("SOURCE:\n" + src + "\n\nTRANSLATION (numbered paragraphs):\n" + "\n".join(shown))
    obj = _parse(_complete(client, _SYSTEM, user, log))
    if not obj:
        return None
    shown_set = set(numbers)

    def verified(n, quote):
        """The paragraph number, corrected by its quote when the two disagree."""
        if n is None and not quote:
            return None
        if n in shown_set and _quote_matches(quote, paras[t[n - 1]]):
            return n
        hits = [s for s in numbers if _quote_matches(quote, paras[t[s - 1]])]
        if len(hits) == 1:
            return hits[0]
        return -1 if n is not None else None  # answered, but cannot be checked

    after = verified(_as_int(obj.get("after")), str(obj.get("after_quote") or ""))
    before = verified(_as_int(obj.get("before")), str(obj.get("before_quote") or ""))
    # Exact only when the matched source lines are the ones touching the image.
    exact_after = _as_int(obj.get("after_source")) == last_before or last_before is None
    exact_before = _as_int(obj.get("before_source")) == first_after or first_after is None
    if after and after > 0 and before and before > 0:
        return {"slot": after, "sure": before == after + 1 and exact_after and exact_before}
    if after and after > 0:
        return {"slot": after, "sure": False}
    if before and before > 0:
        # Only the line after the image was found; at the very start that is exact.
        return {"slot": before - 1, "sure": before == 1 and exact_before}
    return None


def _confirm(client, raw_lines: List[str], raw_ph: Dict[str, Any], paras: List[str],
             a: int, b: int, log: Log) -> Optional[int]:
    """Second opinion between two slots: returns the one the model picks, or None."""
    src, _, _ = _source_block(raw_lines, raw_ph)
    t = _text_indices(paras)

    def spot(s):
        before = _clip(paras[t[s - 1]]) if s > 0 else "(start of chapter)"
        after = _clip(paras[t[s]]) if s < len(t) else "(end of chapter)"
        return f"  paragraph before: {before}\n  paragraph after: {after}"

    user = f"SOURCE:\n{src}\n\nSPOT A:\n{spot(a)}\n\nSPOT B:\n{spot(b)}"
    answer = _complete(client, _CONFIRM_SYSTEM, user, log).strip().upper()
    m = re.search(r"\b([ABN])\b", answer)
    if not m or m.group(1) == "N":
        return None
    return a if m.group(1) == "A" else b


def locate(client, raw_lines: List[str], raw_ph: Dict[str, Any], paras: List[str],
           lo: int, hi: int, log: Log = None, current: Optional[int] = None) -> Dict[str, Any]:
    """Best slot for one placeholder in `paras` (which must not contain it)."""
    cum = _cum(paras)
    est = _estimate(cum, raw_ph["ratio"], lo, hi)
    dlg = _dialogue_estimate(raw_lines, raw_ph, paras)
    if dlg is not None and lo <= dlg <= hi:
        est = dlg  # exact whenever the dialogue lines up
    n_text = len(cum) - 1
    if client is None or n_text == 0 or lo == hi:
        return {"slot": est, "method": "estimate", "sure": lo == hi}
    span = max(15, int(n_text * 0.06))
    centres = [est, _estimate(cum, raw_ph["ratio"], lo, hi)]
    if current is not None and lo <= current <= hi:
        centres.append(current)
    segments = _segments(centres, span, lo, hi)
    first = None
    for attempt in range(3):
        res = _ask(client, raw_lines, raw_ph, paras, segments, log)
        if res is None:
            break
        slot = res["slot"]
        # An answer on an excerpt's edge may lie beyond it: look once more around it.
        at_edge = any((slot <= a and a > lo) or (slot >= b and b < hi) for a, b in segments
                      if a <= slot <= b)
        if at_edge and attempt == 0:
            segments = _segments([slot], span, lo, hi)
            continue
        if res["sure"]:
            return {"slot": slot, "method": "ai", "sure": True}
        if first is None:
            first = res  # not certain yet: ask once more
            continue
        if res["slot"] == first["slot"]:
            return {"slot": slot, "method": "ai", "sure": True}  # two answers agree
        pick = _confirm(client, raw_lines, raw_ph, paras, first["slot"], res["slot"], log)
        return {"slot": pick if pick is not None else first["slot"], "method": "ai", "sure": False}
    if first is not None:
        return {"slot": first["slot"], "method": "ai", "sure": False}
    return {"slot": est, "method": "estimate", "sure": False}


# ── translator safety net ───────────────────────────────────────────────────

def place_missing(translated: str, raw: str, client=None, log: Log = None) -> Tuple[str, int]:
    """Reinsert placeholders the model dropped. Only inserts; text is never changed."""
    if not (translated or "").strip() or not (raw or "").strip():
        return translated, 0
    raw_lines, raw_phs = raw_layout(raw)
    if not raw_phs:
        return translated, 0
    paras, tail = split_body(translated)
    if not paras:
        return translated, 0
    matched = _match(raw_phs, paras)
    missing = [p for p in raw_phs if p["order"] not in matched]
    if not missing:
        return translated, 0
    anchors = {o: _slot_at(paras, m["pos"]) for o, m in matched.items()}
    n_slots = len(_text_indices(paras))
    placed = []
    for ph in missing:
        lo, hi = _bounds(ph, anchors, n_slots)
        res = locate(client, raw_lines, ph, paras, lo, hi, log)
        placed.append((ph, res))
        anchors[ph["order"]] = res["slot"]
    for ph, res in placed:
        _insert(paras, res["slot"], ph["text"], ph["order"], raw_phs)
        if log:
            how = "dicek AI" if res["method"] == "ai" else "perkiraan posisi"
            log(f"[Placeholder] {ph['text']} dikembalikan setelah paragraf {res['slot']} ({how})")
    return join_body(paras, tail), len(placed)


# ── repair for finished chapters ────────────────────────────────────────────

def fingerprint(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


def chapter_candidates(chapter: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Placeholders of a finished chapter that are missing or far from their source position (no AI)."""
    translated = chapter.get("translatedContent") or ""
    if chapter.get("status") != "done" or not translated.strip():
        return []
    if (chapter.get("translationLog") or {}).get("method") == "raw":
        return []  # the raw itself, so already in place
    _, raw_phs = raw_layout(chapter.get("rawContent") or "")
    if not raw_phs:
        return []
    paras, _ = split_body(translated)
    matched = _match(raw_phs, paras)
    cum = _cum(paras)
    n_slots = len(cum) - 1
    out = []
    for ph in raw_phs:
        m = matched.get(ph["order"])
        if m is None:
            out.append({"ph": ph, "kind": "missing", "pos": None, "slot": None, "line": ph["text"]})
            continue
        slot = _slot_at(paras, m["pos"])
        drift = abs(_slot_ratio(cum, slot) - ph["ratio"])
        under_title = slot <= 1 and _estimate(cum, ph["ratio"], 0, n_slots) >= 3
        if drift > _DRIFT or under_title:
            out.append({"ph": ph, "kind": "moved", "pos": m["pos"], "slot": slot,
                        "line": _TAG.sub("", m["line"]).strip()})
    return out


def _context(paras: List[str], slot: int) -> Dict[str, str]:
    t = _text_indices(paras)
    return {
        "before": _clip(paras[t[slot - 1]], 220) if slot > 0 and t else "",
        "after": _clip(paras[t[slot]], 220) if slot < len(t) else "",
    }


def _base(paras: List[str], cands: List[Dict[str, Any]]) -> List[str]:
    """The chapter without its flagged placeholders: the layout every slot refers to."""
    return _remove(paras, {c["pos"] for c in cands if c["pos"] is not None})


def propose_chapter(chapter: Dict[str, Any], client_factory=None, log: Log = None) -> List[Dict[str, Any]]:
    """Proposals for one chapter. client_factory() → LLMClient, or None for estimates only."""
    cands = chapter_candidates(chapter)
    if not cands:
        return []
    translated = chapter.get("translatedContent") or ""
    raw_lines, raw_phs = raw_layout(chapter.get("rawContent") or "")
    paras, _ = split_body(translated)
    base = _base(paras, cands)
    flagged = {c["ph"]["order"] for c in cands}
    anchors = {o: _slot_at(base, m["pos"]) for o, m in _match(raw_phs, base).items() if o not in flagged}
    n_slots = len(_text_indices(base))
    cum = _cum(base)
    fp = fingerprint(translated)
    client = client_factory() if client_factory else None
    out = []
    for c in cands:
        ph = c["ph"]
        lo, hi = _bounds(ph, anchors, n_slots)
        cur = c["slot"]
        res = locate(client, raw_lines, ph, base, lo, hi, log, current=cur)
        if cur is not None and abs(res["slot"] - cur) <= 1:
            continue  # already where the source has it
        if cur is not None and client is not None and res["method"] == "ai":
            # Moving an image the model placed itself needs a second opinion: the
            # current spot against the new one (shown in alternating order).
            pair = (res["slot"], cur) if ph["order"] % 2 else (cur, res["slot"])
            pick = _confirm(client, raw_lines, ph, base, pair[0], pair[1], log)
            if pick == cur:
                continue
            if pick is None:
                res = dict(res, sure=False)
        i = ph["line"]
        prev_src = next((l for l in reversed(raw_lines[:i]) if not is_placeholder_line(l)), "")
        next_src = next((l for l in raw_lines[i + 1:] if not is_placeholder_line(l)), "")
        cur_c = None if cur is None else min(cur, n_slots)
        out.append({
            "chapterId": chapter.get("id"),
            "chapterNumber": str(chapter.get("chapterNumber", "")),
            "chapterTitle": chapter.get("title", ""),
            "id": ph["id"],
            "placeholder": c["line"],
            "kind": c["kind"],
            "sourcePercent": round(ph["ratio"] * 100),
            "sourceBefore": _clip(prev_src, 160),
            "sourceAfter": _clip(next_src, 160),
            "fromSlot": cur_c,
            "fromPercent": None if cur_c is None else round(_slot_ratio(cum, cur_c) * 100),
            "from": None if cur_c is None else _context(base, cur_c),
            "toSlot": res["slot"],
            "toPercent": round(_slot_ratio(cum, res["slot"]) * 100),
            "to": _context(base, res["slot"]),
            # Paragraphs around the new spot so the user can nudge it: [{n, text}],
            # where slot n puts the image right after paragraph n.
            "around": [{"n": s, "text": _clip(base[_text_indices(base)[s - 1]], 220)}
                       for s in range(max(1, res["slot"] - 6), min(n_slots, res["slot"] + 7) + 1)],
            "method": res["method"],
            "sure": bool(res["sure"]),
            "fingerprint": fp,
        })
    return out


def scan_series(chapters: List[Dict[str, Any]], client_factory=None, log: Log = None,
                parallel: int = 3) -> Dict[str, Any]:
    todo = [c for c in chapters if chapter_candidates(c)]
    results: List[Dict[str, Any]] = []
    errors: List[str] = []

    def run(ch):
        try:
            return propose_chapter(ch, client_factory, log)
        except Exception as e:
            errors.append(f"Bab {ch.get('chapterNumber', '?')}: {e}")
            return []

    if client_factory and parallel > 1 and len(todo) > 1:
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            for items in pool.map(run, todo):
                results.extend(items)
    else:
        for ch in todo:
            results.extend(run(ch))
    return {"items": results, "checkedChapters": len(todo), "errors": errors}


def apply_moves(chapter: Dict[str, Any], moves: List[Dict[str, Any]]) -> Optional[str]:
    """
    New translatedContent with the chosen placeholders moved (or reinserted), or None.
    Slots refer to the chapter as scanned, so the caller checks the fingerprint first.
    """
    cands = {c["ph"]["id"]: c for c in chapter_candidates(chapter)}
    moves = [m for m in moves if m.get("id") in cands]
    if not moves:
        return None
    _, raw_phs = raw_layout(chapter.get("rawContent") or "")
    paras, tail = split_body(chapter.get("translatedContent") or "")
    # Every flagged placeholder comes out so slots match the preview; the ones the
    # user did not pick go back to their old slot.
    base = _base(paras, list(cands.values()))
    n_slots = len(_text_indices(base))
    picked = {m["id"]: int(m["slot"]) for m in moves}
    for c in sorted(cands.values(), key=lambda c: c["ph"]["order"]):
        pid = c["ph"]["id"]
        if pid in picked:
            slot = picked[pid]
        elif c["slot"] is not None:
            slot = c["slot"]
        else:
            continue  # missing and not chosen: stays missing
        _insert(base, max(0, min(slot, n_slots)), c["line"], c["ph"]["order"], raw_phs)
    return join_body(base, tail)


def repair_preview(series_id: str, client_factory=None, log: Log = None) -> Dict[str, Any]:
    from .storage.chapters import get_chapters
    return scan_series(get_chapters(series_id), client_factory, log)


def repair_apply(series_id: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Move the chosen placeholders; each changed chapter is archived to version history first."""
    from .storage.chapters import get_chapter, archive_current_translation, update_chapter_translation
    by_chapter: Dict[str, List[Dict[str, Any]]] = {}
    for it in items or []:
        if it.get("chapterId") and it.get("id") is not None and it.get("slot") is not None:
            by_chapter.setdefault(it["chapterId"], []).append(it)
    moved = chapters = 0
    skipped: List[str] = []
    for cid, moves in by_chapter.items():
        ch = get_chapter(series_id, cid)
        label = f"Bab {(ch or {}).get('chapterNumber', '?')}"
        if not ch:
            skipped.append(f"{label}: tidak ditemukan")
            continue
        if ch.get("status") == "processing":
            skipped.append(f"{label}: sedang diterjemahkan")
            continue
        if fingerprint(ch.get("translatedContent") or "") != moves[0].get("fingerprint"):
            skipped.append(f"{label}: terjemahannya berubah sejak pratinjau, periksa ulang")
            continue
        new = apply_moves(ch, moves)
        if new is None or new == ch.get("translatedContent"):
            continue
        archive_current_translation(series_id, cid)
        update_chapter_translation(series_id, cid, new)
        moved += len(moves)
        chapters += 1
    return {"moved": moved, "chapters": chapters, "skipped": skipped}
