"""
MCP bridge: LWNTL as the workbench for an agent running in Antigravity (or any
MCP client signed in with the user's own subscription).

The agent translates; LWNTL does everything around it:

    begin_series      the series rules once (the same system prompt the app sends),
                      the output contract, and the work queue
    next_chapter      the next chapter (or part of an oversized one) with only the
                      glossary entries it uses, the story so far, and what the
                      checks will expect
    submit_translation
                      the deterministic chapter checks gate every part: a missing
                      illustration, source characters, dropped dialogue or a lost
                      scene marker sends the part back with the exact problems.
                      The last part saves the chapter like an app translation
                      (archive, summary, glossary auto-apply).
    qa_report / read_paragraphs / edit_paragraph / apply_safe_fixes
                      the volume QA pass over the same data the app shows

Nothing here calls a model. All writes go through the storage functions, which
hold cross-process locks, so the app can stay open while the agent works; the app
picks the changes up through notify() (see poll_changes in api.py).
"""

import hashlib
import re
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from .chapter_check import check_chapter, split_paragraphs
from .extractor import parse_glossary_from_translation, strip_glossary_table
from .placeholder import is_placeholder_line, unwrap_placeholders, wrap_placeholders
from .prompt_builder import (build_glossary_table, filter_glossary_by_content, get_profile_instructions_template,
                             is_blank_prompt, resolve_system_prompt, resolve_template_vars)
from .storage.atomic import read_json, write_json
from .storage.chapters import (_chapter_sort_key, archive_current_translation, get_chapter, get_chapters,
                               update_chapter_fields)
from .storage.config import get_active_profile_name, get_profile_data_dir
from .storage.series import get_all_series, get_series

Log = Callable[[str], None]

# Same threshold as the user's Antigravity pipeline: above it a chapter degrades
# (dropped passages, an early stop), so it is translated in parts.
MAX_PART_LINES = 1500
# Checks that send a part back. Everything else is reported as a warning.
_BLOCKING = {"missing_placeholder", "residual_source", "residual_brackets", "scene_marker_count",
             "dialogue_coverage", "segment_coverage", "duplicate_paragraph"}
_MARKERS = ("<LWNTL_DONE/>", "[DONE]", "[SELESAI]", "[END]")

OUTPUT_CONTRACT = """\
# How to work with LWNTL (overrides any output-format rule above)

- Translate exactly the text inside SOURCE of each next_chapter result, nothing before or after it.
- Illustration lines arrive as <LWNTL_PRESERVE>Image PlaceHolder: file.jpg</LWNTL_PRESERVE>. Copy each one
  exactly, tags included, as its own paragraph at the same position.
- Separate paragraphs with one blank line. One line of dialogue is one paragraph.
- Do NOT append the glossary table, a `---` separator, <LWNTL_DONE/> or any note to the text. New terms go in
  the `new_terms` argument of submit_translation; on the last part also send `summary`.
- `new_terms`: names and world terms that are NOT in the glossary you were given, using the rendering your
  translation actually uses. Characters always count (note their gender); one-off generic words do not.
- `summary`: 3-6 sentences in the target language: what happened, who appeared, any name or address form
  established. It becomes the story context for the next chapters.
- The glossary given with each chapter is non-negotiable. Look up anything else with glossary_lookup.
- When submit_translation answers accepted=false, fix exactly the listed problems in your translation and
  submit the same part again. Do not retranslate from scratch, do not skip the part.
"""


# ── helpers ─────────────────────────────────────────────────────────────────

def _norm(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _fingerprint(text: str) -> str:
    return hashlib.sha1(_norm(text).encode("utf-8")).hexdigest()[:16]


def _ordered(chapters: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(chapters, key=lambda c: (_chapter_sort_key(c.get("chapterNumber")), c.get("createdAt", "")))


def _series_or_raise(series_id: str) -> Dict[str, Any]:
    series = get_series(series_id)
    if not series:
        raise ValueError(f"Series {series_id} not found in profile '{get_active_profile_name()}'. Call list_series.")
    return series


def _chapter_or_raise(series_id: str, chapter_id: str) -> Dict[str, Any]:
    ch = get_chapter(series_id, chapter_id)
    if not ch:
        raise ValueError(f"Chapter {chapter_id} not found")
    return ch


def notify(series_id: str) -> None:
    """Tell a running app that this series changed (it polls the file)."""
    try:
        path = get_profile_data_dir() / ".mcp_events.json"
        try:
            data = read_json(path)
        except Exception:
            data = {"seq": 0, "events": []}
        seq = int(data.get("seq", 0)) + 1
        events = (data.get("events") or [])[-49:] + [{"seq": seq, "seriesId": series_id,
                                                      "at": datetime.utcnow().isoformat() + "Z"}]
        write_json(path, {"seq": seq, "events": events})
    except Exception:
        pass


def poll_changes(since: int) -> Dict[str, Any]:
    """For the app: series the MCP server changed after event `since` (-1: just read the position)."""
    try:
        data = read_json(get_profile_data_dir() / ".mcp_events.json")
    except Exception:
        return {"seq": 0, "seriesIds": []}
    seq = int(data.get("seq", 0))
    if since < 0:
        return {"seq": seq, "seriesIds": []}
    ids = sorted({e["seriesId"] for e in data.get("events") or [] if int(e.get("seq", 0)) > since})
    return {"seq": seq, "seriesIds": ids}


def plan_parts(raw: str, max_lines: int = MAX_PART_LINES) -> List[List[int]]:
    """
    Line ranges [start, end) covering the raw, each at most `max_lines` long.

    Cuts fall only on a blank line between paragraphs, never next to an illustration
    and never between a line of dialogue and the line answering it; a scene marker
    near the target is preferred.
    """
    from .chapter_check import is_scene_marker
    lines = _norm(raw).split("\n")
    n = len(lines)
    if n <= max_lines:
        return [[0, n]]
    parts = -(-n // max_lines)
    size = n / parts
    cuts: List[int] = []
    start = 0
    for k in range(1, parts):
        target = int(round(k * size))
        best, best_score = None, None
        for c in range(max(start + 1, target - 120), min(n - 1, target + 120)):
            if lines[c].strip():
                continue  # a cut is a blank line
            prev = next((lines[i] for i in range(c - 1, -1, -1) if lines[i].strip()), "")
            nxt = next((lines[i] for i in range(c + 1, n) if lines[i].strip()), "")
            if is_placeholder_line(prev) or is_placeholder_line(nxt):
                continue
            quoted = lambda s: s.lstrip().startswith(("「", "『", "“", '"'))
            score = abs(c - target)
            if is_scene_marker(prev.strip()) or is_scene_marker(nxt.strip()):
                score -= 80
            if quoted(prev) and quoted(nxt):
                score += 40  # mid-exchange
            if best_score is None or score < best_score:
                best, best_score = c, score
        if best is None:
            best = target
        if best - start > max_lines:
            best = start + max_lines
        cuts.append(best)
        start = best
    bounds = [0] + cuts + [n]
    return [[bounds[i], bounds[i + 1]] for i in range(len(bounds) - 1)]


def _part_raw(raw: str, rng: List[int]) -> str:
    return "\n".join(_norm(raw).split("\n")[rng[0]:rng[1]]).strip("\n")


def _draft(chapter: Dict[str, Any]) -> Dict[str, Any]:
    """The chapter's MCP draft, rebuilt when the raw changed since it was planned."""
    raw = chapter.get("rawContent") or ""
    d = chapter.get("mcpDraft") or {}
    if d.get("rawFingerprint") != _fingerprint(raw):
        d = {"rawFingerprint": _fingerprint(raw), "plan": plan_parts(raw), "parts": {}}
    return d


def _rules(series: Dict[str, Any]) -> str:
    """The app's system prompt without the per-chapter layers (glossary, story so far)."""
    base = resolve_system_prompt(series).get("text") or ""
    text = resolve_template_vars(base, series).strip() if base else ""
    instructions = (series.get("instructions") or "").strip()
    if is_blank_prompt(instructions):
        instructions = ""
    template = get_profile_instructions_template().strip()
    instructions = instructions or ("" if is_blank_prompt(template) else template)
    if instructions:
        text += f"\n\n# Custom Instructions:\n{resolve_template_vars(instructions, series)}"
    return text


def _story_so_far(series: Dict[str, Any], chapters: List[Dict[str, Any]], current: Dict[str, Any]) -> str:
    from .context_window import _build_memory_context, _build_rolling_context
    rolling, _ = _build_rolling_context(chapters, current.get("createdAt", ""))
    memory = _build_memory_context(series.get("memory") or [])
    return "\n".join(x for x in (memory.strip(), rolling.strip()) if x)


def _counts(series: Dict[str, Any]) -> Dict[str, int]:
    out = {"pending": 0, "done": 0, "error": 0, "other": 0}
    for c in get_chapters(series["id"]):
        s = c.get("status")
        out[s if s in out else "other"] += 1
    return out


# ── tools ───────────────────────────────────────────────────────────────────

def list_series() -> Dict[str, Any]:
    rows = []
    for s in get_all_series():
        c = _counts(s)
        rows.append({"seriesId": s["id"], "title": s.get("title", ""), "source": s.get("sourceLanguage", ""),
                     "target": s.get("targetLanguage", ""), "pending": c["pending"] + c["error"], "done": c["done"]})
    return {"profile": get_active_profile_name(), "series": rows,
            "hint": "Pick one and call begin_series. The profile is the one active in the LWNTL app."}


def _queue(series_id: str) -> List[Dict[str, Any]]:
    out = []
    for c in _ordered(get_chapters(series_id)):
        raw = c.get("rawContent") or ""
        if not raw.strip():
            continue
        d = c.get("mcpDraft") or {}
        out.append({"chapterId": c["id"], "number": str(c.get("chapterNumber", "")), "title": c.get("title", ""),
                    "status": c.get("status"), "lines": len(_norm(raw).split("\n")),
                    "parts": len(plan_parts(raw)), "draftPartsDone": len(d.get("parts") or {})})
    return out


def begin_series(series_id: str) -> Dict[str, Any]:
    series = _series_or_raise(series_id)
    queue = _queue(series_id)
    todo = [q for q in queue if q["status"] != "done"]
    return {
        "series": {"seriesId": series_id, "title": series.get("title", ""),
                   "source": series.get("sourceLanguage", ""), "target": series.get("targetLanguage", "")},
        "rules": _rules(series),
        "contract": OUTPUT_CONTRACT,
        "queue": queue,
        "remaining": len(todo),
        "next": "Read rules and contract in full, then call next_chapter." if todo
                else "Every chapter is done. Run the QA pass: qa_report.",
    }


def next_chapter(series_id: str, chapter_id: str = "", retranslate: bool = False) -> Dict[str, Any]:
    series = _series_or_raise(series_id)
    chapters = _ordered(get_chapters(series_id))
    in_progress = lambda c: bool((c.get("mcpDraft") or {}).get("parts")) and (c.get("rawContent") or "").strip()
    if chapter_id:
        ch = next((c for c in chapters if c["id"] == chapter_id), None)
        if not ch:
            raise ValueError(f"Chapter {chapter_id} not found")
        if ch.get("status") == "done" and not retranslate and not in_progress(ch):
            return {"done": True, "message": "This chapter is already done. Pass retranslate=true to redo it."}
    else:
        # A chapter with parts already submitted comes first (also a done chapter
        # being redone), then the open chapters in reading order.
        open_ = [c for c in chapters if c.get("status") != "done" and (c.get("rawContent") or "").strip()]
        ch = next((c for c in chapters if in_progress(c)), None) or (open_[0] if open_ else None)
        if not ch:
            return {"done": True, "message": "No chapters left. Run the QA pass: call qa_report."}
    if ch.get("status") == "processing":
        raise ValueError(f"Chapter {ch.get('chapterNumber')} is being translated in the LWNTL app right now.")

    draft = _draft(ch)
    if ch.get("mcpDraft") != draft:
        update_chapter_fields(series_id, ch["id"], mcpDraft=draft)  # the plan stays fixed across sessions
    plan = draft["plan"]
    k = next((i for i in range(1, len(plan) + 1) if str(i) not in draft["parts"]), len(plan))
    raw = ch.get("rawContent") or ""
    part_raw = _part_raw(raw, plan[k - 1])
    glossary = filter_glossary_by_content(series.get("glossary") or [], part_raw)

    from .chapter_check import is_scene_marker
    src_lines = [l.strip() for l in part_raw.split("\n") if l.strip()]
    expect = {
        "illustrations": [l for l in src_lines if is_placeholder_line(l)],
        "sceneMarkers": sum(1 for l in src_lines if is_scene_marker(l)),
        "dialogueLines": sum(1 for l in src_lines if l.startswith(("「", "『", "“", '"'))),
    }
    previous_tail = ""
    if k > 1 and str(k - 1) in draft["parts"]:
        prev = split_paragraphs(draft["parts"][str(k - 1)])
        previous_tail = "\n\n".join(prev[-6:])

    return {
        "chapterId": ch["id"],
        "chapterNumber": str(ch.get("chapterNumber", "")),
        "title": ch.get("title", ""),
        "part": k,
        "parts": len(plan),
        "sourceLines": [plan[k - 1][0] + 1, plan[k - 1][1]],
        "glossary": (build_glossary_table(glossary) if glossary else "(no glossary entry occurs in this text)"),
        "glossaryNote": ("A name may appear only in part (surname or given name alone): render that part with the "
                         "matching word from the full-name entry, never a new romanization."),
        "storySoFar": _story_so_far(series, chapters, ch) if k == 1 else "",
        "previousPartEnd": previous_tail,
        "expect": expect,
        "source": wrap_placeholders(part_raw),
        "submit": (f"Translate SOURCE, then call submit_translation(series_id, chapter_id='{ch['id']}', part={k}, "
                   "text=...)" + (", with summary and new_terms." if k == len(plan) else ", with new_terms.")
                   + (" Continue seamlessly from previousPartEnd: no heading, no recap." if k > 1 else "")),
    }


def _clean(text: str) -> Tuple[str, List[Dict[str, str]]]:
    """Agent text → body, plus any glossary table it appended anyway."""
    t = _norm(text).strip()
    t = re.sub(r"^```[a-z]*\n|\n```$", "", t)
    table = parse_glossary_from_translation(t).get("entries") or []
    t = strip_glossary_table(t)
    for m in _MARKERS:
        if m in t:
            t = t[:t.index(m)]
    t = unwrap_placeholders(t).rstrip()
    while t.endswith("---"):
        t = t[:-3].rstrip()
    return t, [{"source": e.get("sourceTerm", ""), "translation": e.get("translatedTerm", ""),
                "note": e.get("notes", "")} for e in table]


def _problems(findings: List[Dict[str, Any]], keep) -> List[Dict[str, Any]]:
    return [{"type": f["type"], "paragraph": f.get("para"), "detail": f.get("detail", ""), "text": f.get("text", "")}
            for f in findings if keep(f)]


def submit_translation(series_id: str, chapter_id: str, part: int, text: str,
                       new_terms: Optional[List[Dict[str, str]]] = None, summary: str = "",
                       override_reason: str = "", log: Log = print) -> Dict[str, Any]:
    series = _series_or_raise(series_id)
    ch = _chapter_or_raise(series_id, chapter_id)
    if ch.get("status") == "processing":
        raise ValueError("The LWNTL app is translating this chapter right now.")
    draft = _draft(ch)
    plan = draft["plan"]
    part = int(part)
    if not 1 <= part <= len(plan):
        raise ValueError(f"This chapter has {len(plan)} part(s); part {part} does not exist.")
    body, table_terms = _clean(text)
    if not body.strip():
        return {"accepted": False, "problems": [{"type": "empty", "detail": "The translation text is empty."}]}

    target = series.get("targetLanguage", "English")
    source = series.get("sourceLanguage", "Japanese")
    raw = ch.get("rawContent") or ""
    part_raw = _part_raw(raw, plan[part - 1])
    report = check_chapter(part_raw, body, series.get("glossary") or [], target, source, [])
    blocking = _problems(report["findings"], lambda f: f["type"] in _BLOCKING and f["severity"] == "high")
    last = part == len(plan)
    if last and not (summary or "").strip():
        blocking.append({"type": "summary_missing", "paragraph": None,
                         "detail": "This is the last part: send `summary` (3-6 sentences) with it.", "text": ""})
    if blocking and not override_reason.strip():
        return {"accepted": False, "part": part, "problems": blocking,
                "hint": ("Fix these in your translation and call submit_translation again for the same part. "
                         "Paragraph numbers count from 0 in the text you sent. If a problem is a false alarm "
                         "(e.g. a kanji the source itself uses as a symbol), resubmit with override_reason "
                         "explaining why.")}

    draft["parts"][str(part)] = body
    terms = list(draft.get("terms") or []) + list(new_terms or []) + table_terms
    draft["terms"] = terms
    if override_reason.strip():
        draft.setdefault("overrides", []).append({"part": part, "reason": override_reason.strip(),
                                                  "problems": [p["type"] for p in blocking]})
    warnings = _problems(report["findings"], lambda f: f["type"] not in _BLOCKING and f["severity"] in ("high", "medium"))[:12]

    if not last:
        update_chapter_fields(series_id, chapter_id, mcpDraft=draft)
        notify(series_id)
        return {"accepted": True, "part": part, "parts": len(plan), "warnings": warnings,
                "next": "Call next_chapter for the next part of this chapter."}

    return _finish(series, ch, draft, summary.strip(), warnings, log)


def _finish(series: Dict[str, Any], ch: Dict[str, Any], draft: Dict[str, Any], summary: str,
            warnings: List[Dict[str, Any]], log: Log) -> Dict[str, Any]:
    from .illustration_align import place_missing
    from .storage.chapters import (update_chapter_status, update_chapter_summary, update_chapter_translation,
                                   update_glossary_updates)
    from .translator import auto_apply_chapter_terms
    series_id, chapter_id = series["id"], ch["id"]
    plan = draft["plan"]
    text = "\n\n".join(draft["parts"][str(i)].strip() for i in range(1, len(plan) + 1))
    text, n_back = place_missing(text, ch.get("rawContent") or "")  # safety net, normally a no-op

    if (ch.get("translatedContent") or "").strip():
        archive_current_translation(series_id, chapter_id)
    now = datetime.utcnow().isoformat() + "Z"
    update_chapter_translation(series_id, chapter_id, text)
    update_chapter_summary(series_id, chapter_id, summary)

    seen = set()
    entries = []
    for t in draft.get("terms") or []:
        src, tgt = (t.get("source") or "").strip(), (t.get("translation") or "").strip()
        if not src or not tgt or src in seen:
            continue
        seen.add(src)
        entries.append({"id": str(uuid.uuid4()), "sourceTerm": src, "translatedTerm": tgt, "notes": t.get("note", "")})
    update_glossary_updates(series_id, chapter_id, {"extractedAt": now, "entries": entries})
    update_chapter_fields(series_id, chapter_id, mcpDraft=None, agentReview=None,
                          translationLog={"iterations": len(plan), "totalTokens": 0, "translatedAt": now,
                                          "method": "mcp", "overrides": draft.get("overrides") or []})
    update_chapter_status(series_id, chapter_id, "done")
    auto_apply_chapter_terms(series_id, chapter_id, log=log)
    notify(series_id)

    whole = check_chapter(ch.get("rawContent") or "", text, get_series(series_id).get("glossary") or [],
                          series.get("targetLanguage", "English"), series.get("sourceLanguage", "Japanese"), entries)
    remaining = [q for q in _queue(series_id) if q["status"] != "done"]
    return {
        "accepted": True, "saved": True,
        "chapter": f"{ch.get('chapterNumber')} {ch.get('title', '')}".strip(),
        "parts": len(plan), "newTerms": len(entries),
        "illustrationsRestored": n_back,
        "warnings": warnings + _problems(whole["findings"], lambda f: f["severity"] == "high")[:8],
        "remaining": len(remaining),
        "next": "Call next_chapter." if remaining else "All chapters are done. Run the QA pass: call qa_report.",
    }


def glossary_lookup(series_id: str, query: str) -> Dict[str, Any]:
    series = _series_or_raise(series_id)
    q = (query or "").strip().lower()
    hits = []
    for e in series.get("glossary") or []:
        hay = " ".join([e.get("sourceTerm", ""), e.get("translatedTerm", ""), e.get("notes", "")]
                       + list(e.get("aliases") or [])).lower()
        if not q or q in hay:
            hits.append({"source": e.get("sourceTerm", ""), "translation": e.get("translatedTerm", ""),
                         "note": e.get("notes", ""), "aliases": e.get("aliases") or []})
    return {"count": len(hits), "entries": hits[:40]}


def qa_report(series_id: str, chapter_id: str = "", include_low: bool = False) -> Dict[str, Any]:
    from .qa_scan import compact_volume_report, scan_series
    rep = scan_series(series_id, include_low=include_low)
    chapters = []
    for r in rep["chapters"]:
        if chapter_id and r.get("chapterId") != chapter_id:
            continue
        found = [f for f in r.get("findings") or [] if include_low or f.get("severity") in ("high", "medium")]
        if not found:
            continue
        chapters.append({"chapterId": r.get("chapterId"), "chapterNumber": r.get("chapterNumber"),
                         "findings": [{"type": f["type"], "severity": f["severity"], "paragraph": f.get("para"),
                                       "detail": f.get("detail", ""), "text": f.get("text", ""),
                                       "safeFix": f.get("fix", "")} for f in found[:40]]})
    return {
        "totals": rep.get("totals"),
        "chapters": chapters,
        "volume": "" if chapter_id else compact_volume_report(rep, limit=6000),
        "how": ("Findings with safeFix are mechanical: run apply_safe_fixes first. For the rest, read_paragraphs "
                "around the paragraph (it shows the source lines), then edit_paragraph. Re-run qa_report after."),
    }


def read_paragraphs(series_id: str, chapter_id: str, start: int = 0, count: int = 20) -> Dict[str, Any]:
    from .agent_tools import _ChapterState
    from .chapter_check import source_code
    from .qa_chapter import _source_map
    series = _series_or_raise(series_id)
    st = _ChapterState(_chapter_or_raise(series_id, chapter_id))
    smap = _source_map(st, source_code(series.get("sourceLanguage", "Japanese")))
    start = max(0, int(start))
    end = min(len(st.paras), start + max(1, min(int(count), 60)))
    rows = []
    for i in range(start, end):
        a, b = smap[i]
        rows.append({"index": i, "text": st.paras[i],
                     "sourceLines": "\n".join(st.raw_lines[a:b + 1])[:1200]})
    return {"total": len(st.paras), "paragraphs": rows,
            "note": "sourceLines are the source lines this paragraph most likely came from (approximate)."}


_archived_this_session: set = set()


def edit_paragraph(series_id: str, chapter_id: str, index: int, current_text: str, new_text: str) -> Dict[str, Any]:
    from .qa_chapter import update_paragraph
    _series_or_raise(series_id)
    first = chapter_id not in _archived_this_session
    update_paragraph(series_id, chapter_id, int(index), current_text, new_text, archive=first)
    _archived_this_session.add(chapter_id)
    notify(series_id)
    return {"saved": True, "archivedPreviousVersion": first,
            "note": "Blank lines in new_text split it into several paragraphs; empty new_text deletes the paragraph. "
                    "Indices after this one may have shifted: read again before the next edit."}


def apply_safe_fixes(series_id: str, categories: Optional[List[str]] = None) -> Dict[str, Any]:
    from .qa_fix import DEFAULT_CATEGORIES
    from .qa_scan import apply_safe_fixes_to_series
    _series_or_raise(series_id)
    res = apply_safe_fixes_to_series(series_id, list(categories or DEFAULT_CATEGORIES))
    notify(series_id)
    return res


def find_docx_paragraphs(series_id: str, indices: List[int]) -> Dict[str, Any]:
    """Paragraph numbers of the exported .docx (0-based, as a reviewer counts them) → chapter paragraphs."""
    from .corrections import volume_map
    _series_or_raise(series_id)
    vm = volume_map(series_id)
    rows = []
    for n in indices or []:
        n = int(n)
        if not 0 <= n < len(vm["docx"]):
            rows.append({"docxIndex": n, "found": False, "note": f"the export has {len(vm['docx'])} paragraphs"})
            continue
        hit = vm["map"][n]
        row = {"docxIndex": n, "found": bool(hit), "docxText": vm["docx"][n][:300]}
        if hit:
            ch = vm["chapters"][hit[0]]
            row.update(chapterId=hit[0], chapterNumber=str(ch.get("chapterNumber", "")), paragraph=hit[1])
        else:
            row["note"] = "empty, an illustration, or text that no chapter paragraph has"
        rows.append(row)
    return {"paragraphs": rows,
            "how": "Read each with read_paragraphs(series_id, chapterId, paragraph, 1), then edit_paragraph."}


def progress(series_id: str) -> Dict[str, Any]:
    queue = _queue(series_id)
    return {"done": sum(1 for q in queue if q["status"] == "done"),
            "remaining": [q for q in queue if q["status"] != "done"]}
