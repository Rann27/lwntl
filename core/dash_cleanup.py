"""
Deterministic clean-up of dash overuse in a translation (no AI, no tokens).

Some models (Tencent HY4 among them) copy the Japanese/Chinese source's ――, ──
or —— straight into English or Indonesian prose and add more of their own:
fifty dashes per thousand words against two to five for other models. Prompts
barely move it, so this rewrites the prose afterwards:

  ――, ──, ——, ─        one em dash first (source punctuation is never kept as is)
  "—Wait"  / —Wait     a dash opening a line or a quote is dropped
  "Wait—"              a dash closing speech stays: that is cut-off speech
  A—B—C                a paired aside becomes commas: A, B, C
  A—B                  any other dash inside a sentence becomes a comma

Hyphens ("Th- that's", "C-Rank") are never touched, and neither is the glossary
table at the end of the translation.
"""

import re
from typing import Tuple

_RUN = re.compile(r"[—―─━]{1,}")            # any run of dash-like marks
_QUOTE_CLOSE = "\"”’'»」』)"
_QUOTE_OPEN = "\"“‘'«「『("


def _clean_line(line: str) -> Tuple[str, int]:
    if "—" not in line and "―" not in line and "─" not in line and "━" not in line:
        return line, 0
    original = line
    line = _RUN.sub("—", line)

    # A dash that opens the line (or opens a quote) carries nothing in English/Indonesian.
    line = re.sub(r"^(\s*[*_]*)—\s*", r"\1", line)
    line = re.sub(r"([" + re.escape(_QUOTE_OPEN) + r"])\s*—\s*", r"\1", line)

    # Protect cut-off speech: a dash right before a closing quote or at the end of a line.
    line = re.sub(r"—(\s*[" + re.escape(_QUOTE_CLOSE) + r"])", "\x00\\1", line)
    line = re.sub(r"—(\s*[*_]*\s*)$", "\x00\\1", line)

    # A paired aside "A—B—C" and any remaining dash inside a sentence become commas.
    line = re.sub(r"\s*—\s*", ", ", line)
    line = re.sub(r",\s*([,.!?;:…])", r"\1", line)      # no comma right before other punctuation
    line = re.sub(r"([,.!?;:…])\s*,\s*", r"\1 ", line)   # nor right after it
    line = re.sub(r" {2,}", " ", line)

    line = line.replace("\x00", "—")
    changed = sum(1 for a, b in zip(_RUN.findall(original), _RUN.findall(line)) if a != b) or \
        (len(_RUN.findall(original)) - len(_RUN.findall(line)))
    return line, max(changed, 0) if line != original else 0


def clean_dashes(text: str) -> Tuple[str, int]:
    """Return (cleaned text, number of dashes removed or rewritten). The glossary table is kept as is."""
    if not text:
        return text, 0
    from .extractor import strip_glossary_table
    body = strip_glossary_table(text)
    tail = text[len(body):] if text.startswith(body) else ""
    if not tail and body != text:
        body, tail = text, ""
    before = len(_RUN.findall(body))
    lines = [_clean_line(ln)[0] for ln in body.split("\n")]
    out = "\n".join(lines)
    after = len(_RUN.findall(out))
    return out + tail, before - after
