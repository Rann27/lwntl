"""
Apply a reviewer's correction prompt to LWNTL translations.

A reviewer (another agent) reads the exported .docx and writes fixes that point at
docx paragraph numbers: "#3254: remove the em dash after Luka", "insert a space
before the quote in 298, 314, ...". Those numbers are python-docx paragraph indices
(0-based, empty and image paragraphs included) of the merged export.

    volume_map      rebuilds the export in memory (same chapters, order and template
                    as Export All) and aligns every docx paragraph with the chapter
                    paragraph it came from. A reviewed .docx can be given instead:
                    its paragraph texts are then located in the chapters by content.
    prepare         the worker splits the prompt into items, then rewrites each
                    target paragraph with its source lines and the glossary at hand
    apply           writes the accepted rewrites; each changed chapter is archived
                    first, and a paragraph that changed since the preview is skipped
"""

import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from .agent_tools import _ChapterState
from .chapter_check import source_code
from .storage.chapters import (archive_current_translation, chapter_num_float, get_chapter, get_chapters,
                               update_chapter_translation)
from .storage.series import get_series


def _norm(text: str) -> str:
    t = re.sub(r"^#{1,6}\s+", "", (text or "").strip())
    t = t.replace("*", "")
    return re.sub(r"\s+", " ", t).strip()


def _done_chapters(series_id: str) -> List[Dict[str, Any]]:
    done = [c for c in get_chapters(series_id) if c.get("status") == "done" and (c.get("translatedContent") or "").strip()]
    done.sort(key=lambda c: chapter_num_float(c.get("chapterNumber", 0)))  # same order as Export All
    return done


def _docx_paragraphs(data: bytes) -> List[str]:
    from docx import Document
    return [p.text for p in Document(io.BytesIO(data)).paragraphs]


def _export_bytes(series: Dict[str, Any], chapters: List[Dict[str, Any]]) -> bytes:
    from .exporter import export_series_to_docx
    data, _ = export_series_to_docx(series, chapters)
    return data


def _align(docx: List[str], chapters: List[Dict[str, Any]]) -> List[Optional[Tuple[str, int]]]:
    """docx paragraph index → (chapterId, paragraph index) by walking both in order."""
    from .illustration_align import is_placeholder_line
    flat: List[Tuple[str, int, str]] = []
    for ch in chapters:
        st = _ChapterState(ch)
        # Illustrations become image paragraphs without text: nothing to align with.
        flat.extend((ch["id"], i, _norm(p)) for i, p in enumerate(st.paras)
                    if _norm(p) and not is_placeholder_line(p))
    out: List[Optional[Tuple[str, int]]] = [None] * len(docx)
    k = 0
    rest = flat[0][2] if flat else ""
    for d, text in enumerate(docx):
        t = _norm(text)
        if not t or k >= len(flat):
            continue
        # Same paragraph, or the first piece of one the exporter split (heading + text).
        if rest.startswith(t):
            out[d] = flat[k][:2]
            rest = rest[len(t):].strip()
            if not rest:
                k += 1
                rest = flat[k][2] if k < len(flat) else ""
            continue
        # Resync within a short window (an unmatched paragraph, e.g. placeholder text).
        for j in range(k + 1, min(k + 40, len(flat))):
            if flat[j][2].startswith(t):
                k = j
                out[d] = flat[k][:2]
                rest = flat[k][2][len(t):].strip()
                if not rest:
                    k += 1
                    rest = flat[k][2] if k < len(flat) else ""
                break
    return out


def _locate_by_text(text: str, chapters: List[Dict[str, Any]]) -> Optional[Tuple[str, int]]:
    """A paragraph of a reviewed .docx → the chapter paragraph with the same (or containing) text."""
    t = _norm(text)
    if len(t) < 3:
        return None
    hits = []
    for ch in chapters:
        for i, p in enumerate(_ChapterState(ch).paras):
            n = _norm(p)
            if n == t or (len(t) > 25 and (t in n or n in t)):
                hits.append((ch["id"], i))
    return hits[0] if len(hits) == 1 else None


def volume_map(series_id: str, reviewed_docx: Optional[bytes] = None) -> Dict[str, Any]:
    series = get_series(series_id)
    if not series:
        raise ValueError("Series tidak ditemukan")
    chapters = _done_chapters(series_id)
    if reviewed_docx:
        docx = _docx_paragraphs(reviewed_docx)
        mapping = [_locate_by_text(t, chapters) if _norm(t) else None for t in docx]
    else:
        docx = _docx_paragraphs(_export_bytes(series, chapters))
        mapping = _align(docx, chapters)
    return {"docx": docx, "map": mapping, "chapters": {c["id"]: c for c in chapters},
            "source": "reviewed" if reviewed_docx else "export"}


# ── prompt → items ──────────────────────────────────────────────────────────

_PARSE_SYSTEM = """You turn a reviewer's correction list for a translated book into JSON.
Each fix names one or more paragraph numbers (written like #3254, "paragraph 298", or a list).
Return ONLY a JSON array, one object per fix:
[{"paragraphs": [298, 314], "instruction": "the fix, self-contained and specific", "quote": "a short exact snippet of the current text the fix refers to, or empty"}]
Keep each instruction faithful to the reviewer (include the example or the exact wording they asked for).
Ignore lines that are not fixes (greetings, "return only…", "do not change anything else")."""


def _text(response: Any) -> str:
    try:
        c = response.choices[0].message.content
    except Exception:
        return ""
    if isinstance(c, list):
        return "".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in c)
    return c or ""


def parse_items(client, prompt: str) -> List[Dict[str, Any]]:
    resp = client.complete([{"role": "system", "content": _PARSE_SYSTEM}, {"role": "user", "content": prompt}],
                           stream=False, max_tokens=8000)
    raw = _text(resp)
    m = re.search(r"\[.*\]", raw, re.DOTALL)
    if not m:
        raise ValueError("Model tidak mengembalikan daftar koreksi yang bisa dibaca")
    items = json.loads(m.group(0))
    out = []
    for it in items:
        nums = [int(n) for n in (it.get("paragraphs") or []) if str(n).lstrip("#").isdigit() or isinstance(n, int)]
        instr = (it.get("instruction") or "").strip()
        if nums and instr:
            out.append({"paragraphs": nums, "instruction": instr, "quote": (it.get("quote") or "").strip()})
    return out


# ── per-paragraph rewrite ───────────────────────────────────────────────────

_FIX_SYSTEM = """You apply one reviewer fix to one paragraph of a {target} light-novel translation of a {source} source.
Make exactly the change the fix asks for, even when it is only punctuation (removing quote marks, a dash,
a space); keep every other word, punctuation mark and formatting as it is.
Use the source lines to restore or check meaning when the fix asks for it. Keep the glossary renderings.
Write only {target} punctuation: never 【】「」『』 or any other source-script character, even if the source uses them.
Italics with *asterisks*, never bold. When the fix asks for consistency with similar lines, follow the
SIMILAR LINES shown. If the fix splits the paragraph, separate the parts with a blank line.
Return only the corrected paragraph: no quotes around it, no number, no commentary.
If the fix does not apply to this paragraph, return it unchanged."""


def _similar_lines(st: _ChapterState, para: int, instruction: str, limit: int = 4) -> List[str]:
    """Other paragraphs of the chapter sharing a distinctive word of the fix (e.g. "Telepathy"), as style references."""
    words = {w.lower() for w in re.findall(r"\b[A-Z][a-z]{4,}\b", instruction)} - {"render", "remove", "restore", "present"}
    if not words:
        return []
    out = []
    for i, p in enumerate(st.paras):
        if i != para and any(w in p.lower() for w in words):
            out.append(p)
            if len(out) >= limit:
                break
    return out


def _rewrite(client, series: Dict[str, Any], st: _ChapterState, smap, para: int, instruction: str) -> str:
    from .prompt_builder import build_glossary_table, filter_glossary_by_content
    a, b = smap[para]
    source = "\n".join(st.raw_lines[a:b + 1])
    glossary = filter_glossary_by_content(series.get("glossary") or [], source)
    ctx = []
    if para > 0:
        ctx.append(f"(previous paragraph) {st.paras[para - 1]}")
    if para + 1 < len(st.paras):
        ctx.append(f"(next paragraph) {st.paras[para + 1]}")
    similar = _similar_lines(st, para, instruction)
    user = (f"FIX:\n{instruction}\n\nSOURCE LINES:\n{source}\n\n"
            + ("GLOSSARY:\n" + build_glossary_table(glossary) + "\n\n" if glossary else "")
            + ("SIMILAR LINES (style reference):\n" + "\n".join(similar) + "\n\n" if similar else "")
            + ("CONTEXT:\n" + "\n".join(ctx) + "\n\n" if ctx else "")
            + f"PARAGRAPH:\n{st.paras[para]}")
    system = _FIX_SYSTEM.format(target=series.get("targetLanguage", "English"),
                                source=series.get("sourceLanguage", "Japanese"))
    resp = client.complete([{"role": "system", "content": system}, {"role": "user", "content": user}],
                           stream=False, max_tokens=4000)
    return _text(resp).strip().strip("`").strip()


def prepare(series_id: str, prompt: str, client_factory, reviewed_docx: Optional[bytes] = None,
            parallel: int = 3) -> Dict[str, Any]:
    from .qa_chapter import _source_map
    series = get_series(series_id) or {}
    vm = volume_map(series_id, reviewed_docx)
    items = parse_items(client_factory(), prompt)
    states: Dict[str, _ChapterState] = {}
    smaps: Dict[str, Any] = {}
    src = source_code(series.get("sourceLanguage", "Japanese"))

    jobs = []
    for n_item, it in enumerate(items):
        for n in it["paragraphs"]:
            row = {"item": n_item, "docxIndex": n, "instruction": it["instruction"], "quote": it["quote"]}
            if n >= len(vm["docx"]):
                row.update(status="unresolved", note=f"Dokumen hanya punya {len(vm['docx'])} paragraf")
            elif vm["map"][n] is None:
                row.update(status="unresolved", docxText=vm["docx"][n],
                           note="Paragraf ini tidak ditemukan di bab mana pun (kosong, ilustrasi, atau teksnya sudah berubah)")
            else:
                cid, para = vm["map"][n]
                if cid not in states:
                    states[cid] = _ChapterState(vm["chapters"][cid])
                    smaps[cid] = _source_map(states[cid], src)
                st = states[cid]
                quote_ok = not it["quote"] or _norm(it["quote"]).lower() in _norm(st.paras[para]).lower()
                row.update(status="ready", chapterId=cid, chapterNumber=str(vm["chapters"][cid].get("chapterNumber", "")),
                           para=para, docxText=vm["docx"][n], before=st.paras[para], quoteMatches=quote_ok)
            jobs.append(row)

    def run(row):
        if row["status"] != "ready":
            return row
        try:
            client = client_factory()
            after = _rewrite(client, series, states[row["chapterId"]], smaps[row["chapterId"]], row["para"], row["instruction"])
            row["after"] = after
            row["changed"] = bool(after) and after.strip() != row["before"].strip()
            if re.search(r"[　-ヿ一-鿿＀-￯【】「」『』]", after):
                row["note"] = "Hasilnya masih memuat karakter atau tanda baca bahasa sumber"
        except Exception as e:
            row.update(status="error", note=str(e))
        return row

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        rows = list(pool.map(run, jobs))
    return {"items": items, "rows": rows, "mapSource": vm["source"]}


def apply(series_id: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Write accepted rewrites. Rows: {chapterId, para, before, after}."""
    by_ch: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        if r.get("chapterId") and r.get("para") is not None and (r.get("after") or "").strip():
            by_ch.setdefault(r["chapterId"], []).append(r)
    applied, chapters, skipped = 0, 0, []
    for cid, items in by_ch.items():
        ch = get_chapter(series_id, cid)
        if not ch:
            continue
        st = _ChapterState(ch)
        changed = False
        # Highest index first, so a split paragraph does not move the ones still to do.
        for r in sorted(items, key=lambda r: -int(r["para"])):
            i = int(r["para"])
            if i >= len(st.paras) or st.paras[i].strip() != (r.get("before") or "").strip():
                skipped.append(f"Bab {ch.get('chapterNumber')} ¶{i}: teksnya berubah sejak pratinjau")
                continue
            st.paras[i:i + 1] = [p.strip() for p in r["after"].split("\n\n") if p.strip()]
            applied += 1
            changed = True
        if changed:
            archive_current_translation(series_id, cid)
            update_chapter_translation(series_id, cid, st.text())
            chapters += 1
    return {"applied": applied, "chapters": chapters, "skipped": skipped}


# ── write the same fixes into the reviewed .docx ────────────────────────────

def _rewrite_docx_paragraph(p, text: str, font_name, size) -> None:
    """Replace a paragraph's runs, keeping its paragraph formatting (style, alignment, breaks)."""
    from docx.oxml.ns import qn
    from .exporter import _add_inline_content
    for child in list(p._p):
        if child.tag in (qn("w:r"), qn("w:hyperlink")):
            p._p.remove(child)
    _add_inline_content(p, text, base_font=font_name)
    if size is not None:
        for run in p.runs:
            run.font.size = size


def apply_to_docx(path: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Apply accepted rows to the reviewed .docx in place (a .bak.docx copy is made first).
    Rows: {docxIndex, docxText, after}. A paragraph whose text differs from the preview is skipped.
    """
    import shutil
    from copy import deepcopy
    from pathlib import Path
    from docx import Document
    from docx.text.paragraph import Paragraph
    src = Path(path)
    doc = Document(str(src))
    paras = doc.paragraphs
    written, skipped = 0, []
    for r in sorted(rows, key=lambda r: -int(r.get("docxIndex", -1))):
        i = int(r.get("docxIndex", -1))
        after = (r.get("after") or "").strip()
        if not after or not 0 <= i < len(paras) or _norm(paras[i].text) != _norm(r.get("docxText") or ""):
            skipped.append(f"#{i}: paragraf di docx berbeda dari saat pratinjau")
            continue
        p = paras[i]
        first = p.runs[0] if p.runs else None
        font_name = first.font.name if first is not None else None
        size = first.font.size if first is not None else None
        parts = [x.strip() for x in after.split("\n\n") if x.strip()]
        _rewrite_docx_paragraph(p, parts[0], font_name, size)
        anchor = p
        for extra in parts[1:]:
            el = deepcopy(p._p)
            anchor._p.addnext(el)
            np = Paragraph(el, p._parent)
            np.paragraph_format.page_break_before = False
            _rewrite_docx_paragraph(np, extra, font_name, size)
            anchor = np
        written += 1
    backup = ""
    if written:
        backup = str(src.with_name(src.stem + ".bak.docx"))
        shutil.copy2(src, backup)
        try:
            doc.save(str(src))
        except PermissionError:
            raise RuntimeError(f"{src.name} sedang dibuka di aplikasi lain (Word?). Tutup dulu, lalu terapkan lagi.")
    return {"written": written, "skipped": skipped, "backup": backup, "path": str(src)}
