"""
Chapter Management
Handles chapter.json CRUD operations and cascade delete
"""

import functools
import threading
import base64
import json
import shutil
import uuid
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional
from .config import get_profile_data_dir
from .atomic import write_json, read_json, process_lock



# One lock per chapter file: the translator checkpoints a chapter while the UI
# may change the same chapter, and each mutator is read-modify-write. The
# process lock extends that to the MCP server, a second process.
_chapter_locks: Dict[str, threading.RLock] = {}
_chapter_locks_guard = threading.Lock()


def _chapter_locked(fn):
    @functools.wraps(fn)
    def wrapper(series_id, chapter_id, *args, **kwargs):
        with _chapter_locks_guard:
            lock = _chapter_locks.setdefault(f"{series_id}/{chapter_id}", threading.RLock())
        with lock, process_lock(get_chapter_path(series_id, chapter_id)):
            return fn(series_id, chapter_id, *args, **kwargs)
    return wrapper


def _normalize_newlines(text: str) -> str:
    """Store text with \n only: a CRLF source hides its blank lines from paragraph splitting."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def get_series_dir() -> Path:
    return get_profile_data_dir() / 'series'


def get_chapters_dir(series_id: str) -> Path:
    """Get the chapters directory for a series"""
    return get_series_dir() / series_id / 'chapters'


def get_chapter_path(series_id: str, chapter_id: str) -> Path:
    """Get the path to a chapter.json file"""
    return get_chapters_dir(series_id) / chapter_id / 'chapter.json'


def get_chapter_assets_dir(series_id: str, chapter_id: str) -> Path:
    """Directory holding a chapter's imported images (illustrations)."""
    return get_chapters_dir(series_id) / chapter_id / 'assets'


# Only allow simple asset filenames — never a path that could escape the folder.
def _safe_asset_name(name: str) -> str:
    return Path(name).name


def save_chapter_images(series_id: str, chapter_id: str, images: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """
    Persist imported images to the chapter's assets/ folder.

    Args:
        images: list of {filename, mime, data(base64)} as produced by the document parser.

    Returns:
        Manifest list of {filename, mime, file} (file is a chapter-relative path).
    """
    if not images:
        return []
    assets_dir = get_chapter_assets_dir(series_id, chapter_id)
    assets_dir.mkdir(parents=True, exist_ok=True)

    manifest: List[Dict[str, str]] = []
    seen = set()
    for img in images:
        fname = _safe_asset_name(str(img.get('filename') or '').strip())
        data_b64 = img.get('data') or ''
        if not fname or not data_b64 or fname in seen:
            continue
        try:
            blob = base64.b64decode(data_b64)
        except Exception:
            continue
        with open(assets_dir / fname, 'wb') as f:
            f.write(blob)
        manifest.append({
            'filename': fname,
            'mime': str(img.get('mime') or 'image/jpeg'),
            'file': f'assets/{fname}',
        })
        seen.add(fname)
    return manifest


def get_chapter_assets(series_id: str, chapter_id: str) -> Dict[str, str]:
    """
    Return every stored asset for a chapter as {filename: data-URI}.
    Used by the frontend to render Image Placeholder lines inline.
    """
    chapter = get_chapter(series_id, chapter_id)
    if not chapter:
        return {}
    result: Dict[str, str] = {}
    assets_dir = get_chapter_assets_dir(series_id, chapter_id)
    for entry in chapter.get('images', []) or []:
        fname = _safe_asset_name(str(entry.get('filename') or ''))
        if not fname:
            continue
        path = assets_dir / fname
        if not path.exists():
            continue
        try:
            blob = path.read_bytes()
        except Exception:
            continue
        mime = entry.get('mime') or 'image/jpeg'
        result[fname] = f"data:{mime};base64,{base64.b64encode(blob).decode('ascii')}"
    return result


def _chapter_sort_key(num) -> tuple:
    """Sort key for chapter numbers that handles int, float strings, and named chapters."""
    try:
        return (0, float(str(num)), '')
    except (ValueError, TypeError):
        s = str(num).lower().strip()
        if s in ('prolog', 'prologue', 'pendahuluan', 'foreword'):
            return (-1, 0.0, s)
        if s in ('epilog', 'epilogue', 'penutup', 'afterword'):
            return (2, 0.0, s)
        if s in ('interlude', 'intermission', 'interlud', 'intemezzo'):
            return (1, 0.0, s)
        return (1, 0.0, s)  # other non-numeric: after numeric, alphabetical


def chapter_num_float(num, default: float = 0.0) -> float:
    """Convert a chapter number (int/str) to float for numeric comparisons."""
    try:
        return float(str(num))
    except (ValueError, TypeError):
        s = str(num).lower().strip()
        if s in ('prolog', 'prologue', 'pendahuluan', 'foreword'):
            return -1.0
        if s in ('epilog', 'epilogue', 'penutup', 'afterword'):
            return 9999.0
        return default


def get_chapters(series_id: str) -> List[Dict[str, Any]]:
    """
    Get all chapters for a series

    Args:
        series_id: Series UUID

    Returns:
        list: List of all chapter dictionaries sorted by chapter number

    Raises:
        json.JSONDecodeError: If any chapter.json is invalid
        OSError: If unable to read files
    """
    chapters_dir = get_chapters_dir(series_id)

    if not chapters_dir.exists():
        return []

    chapter_list = []

    for chapter_path in chapters_dir.iterdir():
        if not chapter_path.is_dir():
            continue

        chapter_json = chapter_path / 'chapter.json'

        if chapter_json.exists():
            try:
                chapter_list.append(read_json(chapter_json))
            except (json.JSONDecodeError, OSError) as e:
                print(f"Error reading chapter {chapter_path.name}: {e}")
                continue

    chapter_list.sort(key=lambda c: c.get('createdAt', ''))

    return chapter_list


def _normalize_chapter(chapter: Dict[str, Any]) -> Dict[str, Any]:
    """Backfill fields introduced in later versions so old chapter.json files keep working."""
    chapter.setdefault("translationHistory", [])
    chapter.setdefault("images", [])
    # Migrate chapterNumber from int → str (backward compat for old chapter.json files)
    if isinstance(chapter.get("chapterNumber"), int):
        chapter["chapterNumber"] = str(chapter["chapterNumber"])
    return chapter


def create_chapter(series_id: str, number: str, title: str, raw_content: str,
                   images: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """
    Create a new chapter

    Args:
        series_id: Series UUID
        number: Chapter number
        title: Chapter title
        raw_content: Raw text content
        images: Optional list of {filename, mime, data(base64)} extracted from a
                DOCX/PDF import. Saved to the chapter's assets/ folder; the text keeps
                its "Image Placeholder: <filename>" anchors so the LLM never sees bytes.

    Returns:
        dict: The created chapter data

    Raises:
        OSError: If unable to create directories or write file
    """
    chapter_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat() + 'Z'

    chapter = {
        "id": chapter_id,
        "seriesId": series_id,
        "chapterNumber": number,
        "title": title,
        "rawContent": _normalize_newlines(raw_content),
        "translatedContent": "",
        "summary": "",
        "status": "pending",
        "glossaryUpdates": {
            "extractedAt": None,
            "entries": []
        },
        "translationLog": {
            "iterations": 0,
            "totalTokens": 0,
            "translatedAt": None
        },
        "translationHistory": [],
        "images": [],
        "createdAt": now,
        "updatedAt": now
    }

    # Create chapter directory
    chapter_dir = get_chapters_dir(series_id) / chapter_id
    chapter_dir.mkdir(parents=True, exist_ok=True)

    # Persist imported images (if any) and record the manifest.
    if images:
        chapter["images"] = save_chapter_images(series_id, chapter_id, images)

    # Write chapter.json
    chapter_json = chapter_dir / 'chapter.json'
    write_json(chapter_json, chapter)

    return chapter


def get_chapter(series_id: str, chapter_id: str) -> Optional[Dict[str, Any]]:
    """
    Get a specific chapter by ID
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        
    Returns:
        dict: Chapter data or None if not found
        
    Raises:
        json.JSONDecodeError: If chapter.json is invalid
    """
    chapter_path = get_chapter_path(series_id, chapter_id)
    
    if not chapter_path.exists():
        return None
    
    return _normalize_chapter(read_json(chapter_path))


@_chapter_locked
def archive_current_translation(series_id: str, chapter_id: str) -> bool:
    """
    Move the current translatedContent + glossaryUpdates into translationHistory
    before a re-translation begins. No-op if translatedContent is empty.
    Returns True if something was archived, False otherwise.
    """
    chapter = get_chapter(series_id, chapter_id)
    if not chapter:
        return False

    content = chapter.get("translatedContent", "").strip()
    if not content:
        return False

    history = chapter.get("translationHistory", [])
    version_number = len(history) + 1

    entry = {
        "version": version_number,
        "translatedContent": chapter.get("translatedContent", ""),
        "glossaryUpdates": chapter.get("glossaryUpdates"),
        "translatedAt": (chapter.get("translationLog") or {}).get("translatedAt") or chapter.get("updatedAt"),
        "charCount": len(content),
    }
    history.insert(0, entry)  # newest first

    chapter["translationHistory"] = history
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'

    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)

    print(f"[Version] Archived v{version_number} for chapter {chapter_id} ({len(content)} chars)")
    return True


@_chapter_locked
def restore_translation_version(series_id: str, chapter_id: str, version_index: int) -> Dict[str, Any]:
    """
    Restore a version from translationHistory at the given index (0 = most recent previous).
    The current translatedContent is first archived into history, then replaced.
    """
    chapter = get_chapter(series_id, chapter_id)
    if not chapter:
        raise FileNotFoundError(f"Chapter {chapter_id} not found")

    history = chapter.get("translationHistory", [])
    if version_index < 0 or version_index >= len(history):
        raise ValueError(f"Version index {version_index} out of range (history has {len(history)} entries)")

    target = history[version_index]

    # Archive current before replacing (if it has content)
    current = chapter.get("translatedContent", "").strip()
    if current:
        current_version = len(history) + 1
        archive_entry = {
            "version": current_version,
            "translatedContent": chapter.get("translatedContent", ""),
            "glossaryUpdates": chapter.get("glossaryUpdates"),
            "translatedAt": (chapter.get("translationLog") or {}).get("translatedAt") or chapter.get("updatedAt"),
            "charCount": len(current),
        }
        history.insert(0, archive_entry)
        # Re-index so the removed target uses the updated list
        version_index += 1

    # Remove the target from history and promote to current
    history.pop(version_index)

    chapter["translatedContent"] = target["translatedContent"]
    chapter["glossaryUpdates"] = target.get("glossaryUpdates")
    chapter["translationHistory"] = history
    chapter["status"] = "done"
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'

    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)

    print(f"[Version] Restored v{target['version']} for chapter {chapter_id}")
    return chapter


@_chapter_locked
def update_chapter(series_id: str, chapter_id: str, number: str, title: str, raw_content: str) -> Dict[str, Any]:
    """
    Update a chapter
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        number: New chapter number
        title: New title
        raw_content: New raw content
        
    Returns:
        dict: Updated chapter data
        
    Raises:
        FileNotFoundError: If chapter doesn't exist
        json.JSONDecodeError: If chapter.json is invalid
    """
    chapter = get_chapter(series_id, chapter_id)
    
    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    
    chapter["chapterNumber"] = number
    chapter["title"] = title
    chapter["rawContent"] = _normalize_newlines(raw_content)
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    
    # Write updated chapter.json
    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)
    
    return chapter


def get_chapter_delete_info(series_id: str, chapter_id: str) -> Dict[str, Any]:
    """
    Get information about what will be deleted
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        
    Returns:
        dict: Information about the chapter to be deleted
    """
    chapter = get_chapter(series_id, chapter_id)
    
    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    
    return {
        "chapterNumber": chapter.get("chapterNumber"),
        "title": chapter.get("title", ""),
        "status": chapter.get("status")
    }


def delete_chapter(series_id: str, chapter_id: str) -> bool:
    """
    Delete a chapter (cascade delete: removes chapter folder)
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        
    Returns:
        bool: True if successful
        
    Raises:
        FileNotFoundError: If chapter doesn't exist
        OSError: If unable to delete directory
    """
    chapter_dir = get_chapters_dir(series_id) / chapter_id
    
    if not chapter_dir.exists():
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    
    # Delete entire chapter directory
    shutil.rmtree(chapter_dir)
    
    return True


@_chapter_locked
def update_chapter_status(series_id: str, chapter_id: str, status: str) -> Dict[str, Any]:
    """
    Update chapter status (pending/processing/done/error)
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        status: New status (pending/processing/done/error)
        
    Returns:
        dict: Updated chapter data
        
    Raises:
        FileNotFoundError: If chapter doesn't exist
    """
    chapter = get_chapter(series_id, chapter_id)
    
    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    
    chapter["status"] = status
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    
    # If status is done, update translation log
    if status == "done":
        chapter["translationLog"]["translatedAt"] = chapter["updatedAt"]
    
    # Write updated chapter.json
    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)
    
    return chapter


@_chapter_locked
def update_chapter_translation(series_id: str, chapter_id: str, translated_content: str) -> Dict[str, Any]:
    """
    Update chapter translation result
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        translated_content: Translated Markdown content
        
    Returns:
        dict: Updated chapter data
        
    Raises:
        FileNotFoundError: If chapter doesn't exist
    """
    chapter = get_chapter(series_id, chapter_id)
    
    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    
    chapter["translatedContent"] = translated_content
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    
    # Write updated chapter.json
    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)
    
    return chapter


@_chapter_locked
def update_chapter_summary(series_id: str, chapter_id: str, summary: str) -> Dict[str, Any]:
    """
    Update chapter summary
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        summary: Chapter summary text
        
    Returns:
        dict: Updated chapter data
        
    Raises:
        FileNotFoundError: If chapter doesn't exist
    """
    chapter = get_chapter(series_id, chapter_id)
    
    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    
    chapter["summary"] = summary
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    
    # Write updated chapter.json
    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)
    
    return chapter


@_chapter_locked
def update_glossary_updates(series_id: str, chapter_id: str, glossary_updates: Dict[str, Any]) -> Dict[str, Any]:
    """
    Update glossary updates for a chapter
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        glossary_updates: Glossary updates dictionary
        
    Returns:
        dict: Updated chapter data
        
    Raises:
        FileNotFoundError: If chapter doesn't exist
    """
    chapter = get_chapter(series_id, chapter_id)
    
    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    
    chapter["glossaryUpdates"] = glossary_updates
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    
    # Write updated chapter.json
    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)
    
    return chapter


@_chapter_locked
def update_translation_log(series_id: str, chapter_id: str, iterations: int, total_tokens: int) -> Dict[str, Any]:
    """
    Update translation log for a chapter
    
    Args:
        series_id: Series UUID
        chapter_id: Chapter UUID
        iterations: Number of translation iterations
        total_tokens: Total tokens used
        
    Returns:
        dict: Updated chapter data
        
    Raises:
        FileNotFoundError: If chapter doesn't exist
    """
    chapter = get_chapter(series_id, chapter_id)
    
    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    
    chapter["translationLog"]["iterations"] = iterations
    chapter["translationLog"]["totalTokens"] = total_tokens
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'
    
    # Write updated chapter.json
    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)
    
    return chapter

@_chapter_locked
def mark_done_with_raw(series_id: str, chapter_id: str) -> Dict[str, Any]:
    """
    Finish a chapter without AI: its raw text becomes the translation as-is.

    Meant for chapters that need no translating (covers, illustration-only
    pages, placeholders). An existing different translation is archived to
    translationHistory first, so it can be restored.
    """
    chapter = get_chapter(series_id, chapter_id)
    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")
    if chapter.get("status") == "processing":
        raise ValueError("Bab ini sedang diterjemahkan. Tunggu sampai selesai atau batalkan dulu.")
    raw = _normalize_newlines(chapter.get("rawContent", ""))
    if not raw.strip():
        raise ValueError("Raw bab ini kosong.")

    if chapter.get("translatedContent", "").strip() and chapter.get("translatedContent") != raw:
        archive_current_translation(series_id, chapter_id)
        chapter = get_chapter(series_id, chapter_id)

    now = datetime.utcnow().isoformat() + 'Z'
    chapter["translatedContent"] = raw
    chapter["status"] = "done"
    chapter["summary"] = ""
    chapter["glossaryUpdates"] = {"extractedAt": None, "entries": []}
    chapter["translationLog"] = {"iterations": 0, "totalTokens": 0, "translatedAt": now, "method": "raw"}
    chapter.pop("agentReview", None)
    chapter["updatedAt"] = now

    write_json(get_chapter_path(series_id, chapter_id), chapter)
    return chapter


@_chapter_locked
def update_chapter_fields(series_id: str, chapter_id: str, **fields: Any) -> Dict[str, Any]:
    """Set arbitrary top-level fields on a chapter (e.g. agentReview)."""
    chapter = get_chapter(series_id, chapter_id)

    if chapter is None:
        raise FileNotFoundError(f"Chapter {chapter_id} not found in series {series_id}")

    chapter.update(fields)
    chapter["updatedAt"] = datetime.utcnow().isoformat() + 'Z'

    chapter_path = get_chapter_path(series_id, chapter_id)
    write_json(chapter_path, chapter)

    return chapter
