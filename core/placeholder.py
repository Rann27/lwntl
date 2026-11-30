"""
Image/Illustration Placeholder Preservation

Option A: wrap_placeholders() — tag every placeholder line before sending to AI
          so the model is strongly signalled to keep them verbatim.
Option B: reinsert_missing_placeholders() — after translation, detect any that
          were dropped and reinsert them where the source has them.
          SAFETY: only ever inserts; never removes or modifies existing content.
"""

import re
from typing import List, Dict, Optional, Tuple

# Handles all four user-facing variants plus DOCX/PDF parser output:
#   Image PlaceHolder                  (manual, capital H)
#   Image PlaceHolder: filename.jpg
#   Illustration PlaceHolder
#   Illustration PlaceHolder: filename.jpg
#   Image Placeholder: filename.jpg    (DOCX / PDF parser, lowercase h)
_PH_RE = re.compile(
    r'^(?:Image|Illustration)\s+Place[Hh]older(?:\s*:\s*(?P<file>.+?))?\s*$',
    re.IGNORECASE,
)

# XML-style tags: models are trained to respect unknown XML and keep its content intact.
# LWNTL_ prefix makes them unique — won't appear in any normal source text.
_OPEN  = '<LWNTL_PRESERVE>'
_CLOSE = '</LWNTL_PRESERVE>'

# Flexible unwrap regex: handles AI lower-casing or mangling the tag
# The tag name may come back misspelled (GLM uncensored wrote <KWNTL_PRESERVE>),
# so any short prefix before "_PRESERVE" counts.
_TAG_NAME = r'[a-z]{2,8}_preserve'
_FULL_TAG_RE = re.compile(
    rf'<{_TAG_NAME}>(.*?)</{_TAG_NAME}>',
    re.IGNORECASE | re.DOTALL,
)
_STRAY_TAG_RE = re.compile(rf'</?{_TAG_NAME}>', re.IGNORECASE)


def is_placeholder_line(line: str) -> bool:
    return bool(_PH_RE.match(line.strip()))


def placeholder_filename(line: str) -> Optional[str]:
    """Return the filename a placeholder line points at, or None.

    None means either "not a placeholder" or "a placeholder with no filename"
    (e.g. a bare `Image PlaceHolder`), both of which have nothing to resolve.
    """
    m = _PH_RE.match(line.strip())
    if not m:
        return None
    name = (m.group('file') or '').strip()
    return name or None


def collect_placeholder_filenames(content: str) -> List[str]:
    """Every filename referenced by a placeholder line, in order, deduplicated."""
    seen = set()
    out: List[str] = []
    for line in (content or '').split('\n'):
        name = placeholder_filename(line)
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def wrap_placeholders(content: str) -> str:
    """
    Wrap each image/illustration placeholder line with LWNTL_PRESERVE tags.
    Called before sending content to the AI so it treats the lines as
    must-preserve structural markers rather than translatable text.
    """
    lines = content.split('\n')
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped and is_placeholder_line(stripped):
            out.append(f'{_OPEN}{stripped}{_CLOSE}')
        else:
            out.append(line)
    return '\n'.join(out)


def unwrap_placeholders(content: str) -> str:
    """
    Strip LWNTL_PRESERVE tags from translated content, restoring original
    placeholder text.  Handles three cases:
      1. Full intact pair  → extract inner text
      2. AI lower-cased    → same regex (case-insensitive)
      3. Orphaned tag half → strip the remnant
    """
    result = _FULL_TAG_RE.sub(lambda m: m.group(1).strip(), content)
    result = _STRAY_TAG_RE.sub('', result)
    return result


def extract_placeholder_positions(content: str) -> List[Dict]:
    """
    Return {text, para_index, total_paras, ratio} for every placeholder line in
    content. `ratio` is the share of source text before the placeholder (0.0 at
    the start, 1.0 at the end). Line endings are normalised first: a CRLF source
    has no blank line and used to look like a single paragraph.
    """
    from .illustration_align import raw_layout
    lines, phs = raw_layout(content)
    return [{'text': p['text'], 'para_index': p['line'], 'total_paras': len(lines), 'ratio': p['ratio']}
            for p in phs]


def _placeholder_present(translated: str, ph_text: str) -> bool:
    """Return True if ph_text (or a wrapped/cased variant) appears in translated."""
    lc = translated.lower()
    if ph_text.lower() in lc:
        return True
    if f'{_OPEN}{ph_text}{_CLOSE}'.lower() in lc:
        return True
    return False


def reinsert_missing_placeholders(translated: str, raw_content: str, client=None,
                                  log=None) -> Tuple[str, int]:
    """
    Reinsert placeholders present in raw_content but absent from translated, each as
    its own paragraph where the source has it (see core.illustration_align: an
    estimate by text share, checked by the model when `client` is given).

    Safety: only inserts; existing content is never touched.
    Returns (fixed_translation, n_reinserted).
    """
    from .illustration_align import place_missing
    return place_missing(translated, raw_content, client=client, log=log)
