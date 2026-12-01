"""
Series Management
Handles series.json CRUD operations and cascade delete
"""

import json
import re
import shutil
import unicodedata
import uuid
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional
from .config import get_profile_data_dir
from ..term_match import SAME, find_duplicate, normalize
from .atomic import write_json, read_json, process_lock

# Source languages whose glossary source terms must be written in the original
# CJK script — a Latin-only source term is almost always an extraction mistake
# (the translated term leaked into the source column).
_CJK_SOURCE_LANGS = {"japanese", "chinese", "korean"}
_CJK_CHAR_RE = re.compile(
    r'[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]'
)


def _is_cjk_source(language: Optional[str]) -> bool:
    return (language or "").strip().lower() in _CJK_SOURCE_LANGS


def _has_cjk_char(text: str) -> bool:
    # NFKC first: half-width katakana (ｱﾘｽ) is Japanese too.
    return bool(_CJK_CHAR_RE.search(unicodedata.normalize("NFKC", text or "")))


def _validate_source_term(series: Dict[str, Any], source_term: str) -> None:
    """Reject a Latin-only source term when the series source language is CJK."""
    language = series.get("sourceLanguage")
    if _is_cjk_source(language) and not _has_cjk_char(source_term):
        raise ValueError(
            f"Source term '{source_term}' has no {language} characters. For a "
            f"{language} source, the glossary source term must be in the original "
            "script (kanji/kana/hanzi/hangul), not Latin letters."
        )


def _normalize_series(series: Dict[str, Any]) -> Dict[str, Any]:
    """Backfill fields added in later versions."""
    series.setdefault("groupId", None)
    series.setdefault("workerId", "")
    series.setdefault("autoFixCjk", False)
    series.setdefault("imageFolder", "")
    series.setdefault("revisionPass", False)
    series.setdefault("glossaryExtraction", True)
    series.setdefault("lookupEnabled", False)
    series.setdefault("lookupChapters", 1)
    series.setdefault("systemPromptPreset", "")
    series.setdefault("docTemplate", "")
    series.setdefault("termVariantsAccepted", {})
    return series



def _series_locked(fn):
    """Serialize read-modify-write of series.json across threads and processes (app + MCP server)."""
    import functools
    import threading
    locks = _series_locked.__dict__.setdefault("locks", {})
    guard = _series_locked.__dict__.setdefault("guard", threading.Lock())

    @functools.wraps(fn)
    def wrapper(series_id, *args, **kwargs):
        with guard:
            lock = locks.setdefault(series_id, threading.RLock())
        with lock, process_lock(get_series_path(series_id)):
            return fn(series_id, *args, **kwargs)
    return wrapper


def get_series_dir() -> Path:
    return get_profile_data_dir() / 'series'


def get_series_path(series_id: str) -> Path:
    """Get the path to a series.json file"""
    return get_series_dir() / series_id / 'series.json'


def get_all_series() -> List[Dict[str, Any]]:
    """
    Get all series
    
    Returns:
        list: List of all series dictionaries
        
    Raises:
        json.JSONDecodeError: If any series.json is invalid
        OSError: If unable to read files
    """
    series_dir = get_series_dir()
    
    if not series_dir.exists():
        return []
    
    series_list = []
    
    for series_path in series_dir.iterdir():
        if not series_path.is_dir():
            continue
        
        series_json = series_path / 'series.json'
        
        if series_json.exists():
            try:
                series_list.append(_normalize_series(read_json(series_json)))
            except (json.JSONDecodeError, OSError) as e:
                print(f"Error reading series {series_path.name}: {e}")
                continue
    
    return series_list


def create_series(title: str, language: str, target_language: str = "Indonesian") -> Dict[str, Any]:
    """
    Create a new series
    
    Args:
        title: Series title
        language: Source language
        target_language: Target language for translation
        
    Returns:
        dict: The created series data
        
    Raises:
        OSError: If unable to create directories or write file
    """
    series_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat() + 'Z'
    
    series = {
        "id": series_id,
        "title": title,
        "sourceLanguage": language,
        "targetLanguage": target_language,
        "groupId": None,
        "workerId": "",
        "autoFixCjk": False,
        "imageFolder": "",
        "revisionPass": False,
        "glossaryExtraction": True,
        "lookupEnabled": False,
        "lookupChapters": 1,
        "systemPrompt": "",
        "instructions": "",
        "glossary": [],
        "memory": [],
        "createdAt": now,
        "updatedAt": now
    }
    
    # Create series directory
    series_path = get_series_dir() / series_id
    series_path.mkdir(parents=True, exist_ok=True)
    
    # Create chapters directory
    chapters_path = series_path / 'chapters'
    chapters_path.mkdir(exist_ok=True)
    
    # Write series.json
    series_json = series_path / 'series.json'
    write_json(series_json, series)
    
    return series


def get_series(series_id: str) -> Optional[Dict[str, Any]]:
    """
    Get a specific series by ID
    
    Args:
        series_id: Series UUID
        
    Returns:
        dict: Series data or None if not found
        
    Raises:
        json.JSONDecodeError: If series.json is invalid
    """
    series_path = get_series_path(series_id)
    
    if not series_path.exists():
        return None
    
    series = read_json(series_path)
    return _normalize_series(series)


@_series_locked
def update_series(series_id: str, title: str, language: str,
                  target_language: str = None, system_prompt: str = None,
                  worker_id: str = None, iteration_lock: bool = None,
                  auto_fix_cjk: bool = None, image_folder: str = None,
                  revision_pass: bool = None, lookup_enabled: bool = None,
                  lookup_chapters: int = None, system_prompt_preset: str = None, glossary_extraction: bool = None) -> Dict[str, Any]:
    """
    Update a series
    
    Args:
        series_id: Series UUID
        title: New title
        language: New source language
        target_language: Target language (optional)
        system_prompt: System prompt override (optional)
        
    Returns:
        dict: Updated series data
    """
    series = get_series(series_id)
    
    if series is None:
        raise FileNotFoundError(f"Series {series_id} not found")
    
    series["title"] = title
    series["sourceLanguage"] = language
    if target_language is not None:
        series["targetLanguage"] = target_language
    if system_prompt is not None:
        series["systemPrompt"] = system_prompt
    if worker_id is not None:
        series["workerId"] = worker_id
    if iteration_lock is not None:
        series["iterationLock"] = iteration_lock
    if auto_fix_cjk is not None:
        series["autoFixCjk"] = auto_fix_cjk
    if image_folder is not None:
        series["imageFolder"] = image_folder
    if revision_pass is not None:
        series["revisionPass"] = revision_pass
    if lookup_enabled is not None:
        series["lookupEnabled"] = lookup_enabled
    if lookup_chapters is not None:
        series["lookupChapters"] = max(0, min(int(lookup_chapters), 10))
    if system_prompt_preset is not None:
        series["systemPromptPreset"] = system_prompt_preset
    if glossary_extraction is not None:
        series["glossaryExtraction"] = glossary_extraction
    series["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    
    # Write updated series.json
    series_path = get_series_path(series_id)
    write_json(series_path, series)
    
    return series


def get_series_delete_info(series_id: str) -> Dict[str, Any]:
    """
    Get information about what will be deleted
    
    Args:
        series_id: Series UUID
        
    Returns:
        dict: { "chapterCount": int }
        
    Raises:
        FileNotFoundError: If series doesn't exist
    """
    from .chapters import get_chapters
    
    chapters = get_chapters(series_id)
    return {
        "chapterCount": len(chapters)
    }


def delete_series(series_id: str) -> bool:
    """
    Delete a series (cascade delete: removes all chapters and series data)
    
    Args:
        series_id: Series UUID
        
    Returns:
        bool: True if successful
        
    Raises:
        FileNotFoundError: If series doesn't exist
        OSError: If unable to delete files/directories
    """
    series_path = get_series_dir() / series_id
    
    if not series_path.exists():
        raise FileNotFoundError(f"Series {series_id} not found")
    
    # Delete entire series directory (cascade delete)
    shutil.rmtree(series_path)
    
    return True


@_series_locked
def save_instructions(series_id: str, instructions: str) -> bool:
    """
    Update series instructions
    
    Args:
        series_id: Series UUID
        instructions: New instructions text
        
    Returns:
        bool: True if successful
        
    Raises:
        FileNotFoundError: If series doesn't exist
    """
    series = get_series(series_id)
    
    if series is None:
        raise FileNotFoundError(f"Series {series_id} not found")
    
    series["instructions"] = instructions
    series["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    
    # Write updated series.json
    series_path = get_series_path(series_id)
    write_json(series_path, series)
    
    return True


def _duplicate_error(source_term: str, hit: Dict[str, Any]) -> ValueError:
    existing = hit.get("sourceTerm", "")
    if existing.strip() == source_term.strip():
        return ValueError(f"Source term '{source_term}' already exists in glossary")
    return ValueError(f"Source term '{source_term}' already exists in glossary as '{existing}'")


def _clean_aliases(series: Dict[str, Any], source_term: str, aliases: Optional[List[str]]) -> List[str]:
    """Distinct, valid alias spellings that differ from the source term."""
    out: List[str] = []
    seen = {normalize(source_term)}
    for a in aliases or []:
        a = (a or "").strip() if isinstance(a, str) else ""
        if not a or normalize(a) in seen:
            continue
        try:
            _validate_source_term(series, a)
        except ValueError:
            continue
        seen.add(normalize(a))
        out.append(a)
    return out


@_series_locked
def add_glossary_entry(series_id: str, source_term: str, translated_term: str, notes: str,
                       aliases: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Add a glossary entry to a series
    
    Args:
        series_id: Series UUID
        source_term: Original term (kanji/hanzi/hangul)
        translated_term: Translated term
        notes: Optional notes
        aliases: Other source spellings of the same term (kana form, variant kanji)
        
    Returns:
        dict: The created glossary entry
        
    Raises:
        FileNotFoundError: If series doesn't exist
    """
    series = get_series(series_id)

    if series is None:
        raise FileNotFoundError(f"Series {series_id} not found")

    _validate_source_term(series, source_term)

    # Same term under another spelling (width, variant kanji, separators, furigana,
    # an existing alias). Honorifics stay distinct here: someone adding 魔王様 next
    # to 魔王 by hand may want both.
    dup = find_duplicate(source_term, translated_term, series.get("glossary", []), honorifics=False)
    if dup and dup[0] == SAME:
        raise _duplicate_error(source_term, dup[1])

    entry_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat() + 'Z'

    entry = {
        "id": entry_id,
        "sourceTerm": source_term,
        "translatedTerm": translated_term,
        "notes": notes,
        "updatedAt": now
    }
    clean = _clean_aliases(series, source_term, aliases)
    if clean:
        entry["aliases"] = clean

    series["glossary"].append(entry)
    series["updatedAt"] = now
    
    # Write updated series.json
    series_path = get_series_path(series_id)
    write_json(series_path, series)
    
    return entry


@_series_locked
def update_glossary_entry(series_id: str, entry_id: str, source_term: str, translated_term: str, notes: str) -> Dict[str, Any]:
    """
    Update a glossary entry
    
    Args:
        series_id: Series UUID
        entry_id: Glossary entry UUID
        source_term: Updated source term
        translated_term: Updated translated term
        notes: Updated notes
        
    Returns:
        dict: The updated glossary entry
        
    Raises:
        FileNotFoundError: If series or entry doesn't exist
    """
    series = get_series(series_id)

    if series is None:
        raise FileNotFoundError(f"Series {series_id} not found")

    _validate_source_term(series, source_term)

    dup = find_duplicate(source_term, translated_term, series.get("glossary", []),
                         exclude_id=entry_id, honorifics=False)
    if dup and dup[0] == SAME:
        raise _duplicate_error(source_term, dup[1])

    entry_found = False
    now = datetime.utcnow().isoformat() + 'Z'

    for entry in series["glossary"]:
        if entry["id"] == entry_id:
            entry["sourceTerm"] = source_term
            entry["translatedTerm"] = translated_term
            entry["notes"] = notes
            entry["updatedAt"] = now
            entry_found = True
            break
    
    if not entry_found:
        raise FileNotFoundError(f"Glossary entry {entry_id} not found in series {series_id}")
    
    series["updatedAt"] = now
    
    # Write updated series.json
    series_path = get_series_path(series_id)
    write_json(series_path, series)
    
    return entry


@_series_locked
def add_glossary_alias(series_id: str, entry_id: str, alias: str) -> Dict[str, Any]:
    """
    Record another source spelling of an entry (まおう for 魔王, a variant kanji).
    The pre-filter then finds the entry under that spelling too, and auto-apply
    never adds it as a separate term.
    """
    series = get_series(series_id)
    if series is None:
        raise FileNotFoundError(f"Series {series_id} not found")
    alias = (alias or "").strip()
    if not alias:
        raise ValueError("Alias is empty")
    _validate_source_term(series, alias)

    entry = next((e for e in series.get("glossary", []) if e.get("id") == entry_id), None)
    if entry is None:
        raise FileNotFoundError(f"Glossary entry {entry_id} not found in series {series_id}")
    own = {normalize(s) for s in [entry.get("sourceTerm", "")] + list(entry.get("aliases") or [])}
    if normalize(alias) in own:
        return entry
    dup = find_duplicate(alias, "", series.get("glossary", []), exclude_id=entry_id, honorifics=False)
    if dup and dup[0] == SAME:
        raise ValueError(f"'{alias}' already belongs to '{dup[1].get('sourceTerm')}'")

    now = datetime.utcnow().isoformat() + 'Z'
    entry.setdefault("aliases", []).append(alias)
    entry["updatedAt"] = now
    series["updatedAt"] = now
    series_path = get_series_path(series_id)
    write_json(series_path, series)
    return entry


@_series_locked
def remove_glossary_alias(series_id: str, entry_id: str, alias: str) -> Dict[str, Any]:
    """Drop one alias spelling from an entry."""
    series = get_series(series_id)
    if series is None:
        raise FileNotFoundError(f"Series {series_id} not found")
    entry = next((e for e in series.get("glossary", []) if e.get("id") == entry_id), None)
    if entry is None:
        raise FileNotFoundError(f"Glossary entry {entry_id} not found in series {series_id}")
    remaining = [a for a in entry.get("aliases") or [] if a != alias]
    if remaining:
        entry["aliases"] = remaining
    else:
        entry.pop("aliases", None)

    now = datetime.utcnow().isoformat() + 'Z'
    entry["updatedAt"] = now
    series["updatedAt"] = now
    series_path = get_series_path(series_id)
    write_json(series_path, series)
    return entry


@_series_locked
def delete_glossary_entry(series_id: str, entry_id: str) -> bool:
    """
    Delete a glossary entry from a series
    
    Args:
        series_id: Series UUID
        entry_id: Glossary entry UUID
        
    Returns:
        bool: True if successful
        
    Raises:
        FileNotFoundError: If series doesn't exist
    """
    series = get_series(series_id)
    
    if series is None:
        raise FileNotFoundError(f"Series {series_id} not found")
    
    # Remove the entry
    series["glossary"] = [e for e in series["glossary"] if e["id"] != entry_id]
    series["updatedAt"] = datetime.utcnow().isoformat() + 'Z'

    # Write updated series.json
    series_path = get_series_path(series_id)
    write_json(series_path, series)

    return True


@_series_locked
def move_series_to_group(series_id: str, group_id: Optional[str]) -> Dict[str, Any]:
    """Move a series into a group (or to root when group_id is None)."""
    series = get_series(series_id)
    if series is None:
        raise FileNotFoundError(f"Series {series_id} not found")
    series["groupId"] = group_id
    series["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    series_path = get_series_path(series_id)
    write_json(series_path, series)
    return series
