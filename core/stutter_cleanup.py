"""
Deterministic stutter fix (no AI, no tokens).

Japanese, Chinese and Korean mark a stammer with a comma inside the word
(「は、はい」, 「フェ、フェント」). Some models copy that comma into English or
Indonesian ("I, iya", "Fe, Fento", "Fen, to") where the target uses a hyphen.
Only dialogue is touched, and only two shapes that are stammers by construction:

  repeated start   "Ti, Tiana" / "M, maaf"   a 1-2 letter fragment, then a longer
                                             word that begins with it
  single letter    "I, I don't"             one letter said twice
  split word       "Fen, to"                 two short fragments that join into a
                                             capitalised word used elsewhere in the
                                             chapter (a name)

Interjections that stand on their own ("No, nothing", "Ha, hahaha", "Ya, yah")
keep their comma. Indonesian joins with a plain hyphen ("I-iya"); English keeps
the space the presets use ("I- yes").
"""

import re
from typing import Set, Tuple

# Fragments that are words in their own right: a comma after them is ordinary speech.
_INTERJECTIONS = {
    "no", "oh", "ah", "ha", "ya", "yo", "um", "uh", "eh", "hm", "mm", "oi", "ok", "so", "hi", "he", "we", "me",
    "is", "it", "in", "on", "an", "at", "to", "be", "do", "go", "my", "by", "or", "of", "up", "us", "as", "if",
    "di", "ke", "ku", "mu", "nah", "wah", "duh", "lho", "kan", "sih",
}
_QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”|「[^」\n]*」')
_REPEAT = re.compile(r"(?<![\w-])([A-Za-z]{1,2}), ((?i:\1)[A-Za-z’']+)")
_SPLIT = re.compile(r"(?<![\w-])([A-Z][a-z]{1,3}), ([a-z]{1,3})\b")
# "I, I don't know": a single letter said twice (whole-word repeats like "No, no" are emphasis)
_SINGLE = re.compile(r"(?<![\w-])([A-Za-z]), ((?i:\1))(?![\w’'])")
_CAP_WORD = re.compile(r"\b[A-Z][a-z]{3,}\b")


def _joiner(target_language: str) -> str:
    return "- " if (target_language or "").strip().lower().startswith("engl") else "-"


def _fix_quote(q: str, names: Set[str], join: str) -> Tuple[str, int]:
    count = 0

    def repeat(m):
        nonlocal count
        frag, word = m.group(1), m.group(2)
        if len(word) <= len(frag) or frag.lower() in _INTERJECTIONS:
            return m.group(0)
        count += 1
        return f"{frag}{join}{word}"

    def split(m):
        nonlocal count
        a, b = m.group(1), m.group(2)
        if (a + b).lower() not in names or a.lower() in _INTERJECTIONS:
            return m.group(0)
        count += 1
        return f"{a}{join}{b}"

    def single(m):
        nonlocal count
        count += 1
        return f"{m.group(1)}{join}{m.group(2)}"

    q = _REPEAT.sub(repeat, q)
    q = _SINGLE.sub(single, q)
    q = _SPLIT.sub(split, q)
    return q, count


def fix_stutter_paragraph(p: str, names: Set[str], target_language: str) -> Tuple[str, int]:
    """Fix one paragraph; `names` are lower-cased capitalised words of the chapter."""
    join = _joiner(target_language)
    total = 0

    def quoted(m):
        nonlocal total
        new, n = _fix_quote(m.group(0), names, join)
        total += n
        return new

    return _QUOTED.sub(quoted, p), total


def chapter_names(body: str) -> Set[str]:
    return {w.lower() for w in _CAP_WORD.findall(body)}


def clean_stutter(text: str, target_language: str) -> Tuple[str, int]:
    """Return (text, fixes). The glossary table at the end is left as is."""
    if not text:
        return text, 0
    from .extractor import strip_glossary_table
    body = strip_glossary_table(text)
    tail = text[len(body):] if text.startswith(body) else ""
    if not tail and body != text:
        body, tail = text, ""
    names = chapter_names(body)
    out, total = [], 0
    for line in body.split("\n"):
        new, n = fix_stutter_paragraph(line, names, target_language)
        out.append(new)
        total += n
    return "\n".join(out) + tail, total
