"""
Config Management
Handles config.json (global) and per-profile data directories.
"""

import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Dict, Any, List
from .atomic import write_json

DEFAULT_PROFILE = "Default"
_VALID_PROFILE_RE = re.compile(r'^[\w\- ]{1,64}$')


def get_app_data_dir() -> Path:
    """Root lwntl data dir — stores global config.json and profiles/."""
    if os.name == 'nt':
        app_data = os.environ.get('APPDATA', os.path.expanduser('~'))
        return Path(app_data) / 'lwntl'
    elif os.name == 'posix':
        if os.uname().sysname.lower() == 'darwin':
            return Path.home() / 'Library' / 'Application Support' / 'lwntl'
        else:
            return Path.home() / '.config' / 'lwntl'
    return Path.home() / '.lwntl'


def get_config_path() -> Path:
    return get_app_data_dir() / 'config.json'


# ── Profile management ──────────────────────────────────────────────────────

def _profiles_meta_path() -> Path:
    return get_app_data_dir() / 'profiles.json'


def _profiles_root() -> Path:
    return get_app_data_dir() / 'profiles'


def _migrate_legacy_data():
    """
    One-time migration: move root-level series/ + groups.json into
    profiles/Default/ so existing data survives the profile refactor.
    """
    root = get_app_data_dir()
    profiles_root = _profiles_root()
    meta_path = _profiles_meta_path()

    if meta_path.exists():
        return  # Already migrated

    default_dir = profiles_root / DEFAULT_PROFILE
    default_dir.mkdir(parents=True, exist_ok=True)

    legacy_series = root / 'series'
    if legacy_series.exists() and legacy_series.is_dir():
        shutil.move(str(legacy_series), str(default_dir / 'series'))

    legacy_groups = root / 'groups.json'
    if legacy_groups.exists():
        shutil.move(str(legacy_groups), str(default_dir / 'groups.json'))

    write_json(meta_path, {"active": DEFAULT_PROFILE})


def get_active_profile_name() -> str:
    _migrate_legacy_data()
    meta_path = _profiles_meta_path()
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            return json.load(f).get("active", DEFAULT_PROFILE)
    except (OSError, json.JSONDecodeError):
        return DEFAULT_PROFILE


def get_profile_data_dir(profile_name: str = None) -> Path:
    """Return the data dir for the given profile (defaults to active)."""
    name = profile_name or get_active_profile_name()
    path = _profiles_root() / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_all_profiles() -> List[str]:
    _migrate_legacy_data()
    root = _profiles_root()
    root.mkdir(parents=True, exist_ok=True)
    names = sorted(p.name for p in root.iterdir() if p.is_dir())
    if not names:
        names = [DEFAULT_PROFILE]
    return names


def create_profile(name: str) -> Dict[str, Any]:
    name = name.strip()
    if not _VALID_PROFILE_RE.match(name):
        raise ValueError(f"Invalid profile name: '{name}'")
    path = _profiles_root() / name
    if path.exists():
        raise ValueError(f"Profile '{name}' already exists")
    path.mkdir(parents=True, exist_ok=True)
    return {"name": name}


def delete_profile(name: str) -> bool:
    active = get_active_profile_name()
    if name == active:
        raise ValueError("Cannot delete the active profile")
    path = _profiles_root() / name
    if not path.exists():
        raise ValueError(f"Profile '{name}' not found")
    shutil.rmtree(path)
    return True


def rename_profile(old_name: str, new_name: str) -> Dict[str, Any]:
    new_name = new_name.strip()
    if not _VALID_PROFILE_RE.match(new_name):
        raise ValueError(f"Invalid profile name: '{new_name}'")
    old_path = _profiles_root() / old_name
    new_path = _profiles_root() / new_name
    if not old_path.exists():
        raise ValueError(f"Profile '{old_name}' not found")
    if new_path.exists():
        raise ValueError(f"Profile '{new_name}' already exists")
    old_path.rename(new_path)
    # If this was the active profile, update the pointer
    if get_active_profile_name() == old_name:
        _set_active(new_name)
    return {"name": new_name}


def switch_profile(name: str) -> bool:
    if not (_profiles_root() / name).exists():
        raise ValueError(f"Profile '{name}' not found")
    _set_active(name)
    return True


def _set_active(name: str):
    meta_path = _profiles_meta_path()
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(meta_path, {"active": name})


DEFAULT_CONFIG = {
    "provider": "zhipuai",
    "model": "glm-5.3",
    "workers": [
        {
            "id": "default",
            "label": "worker 1",
            "provider": "zhipuai",
            "model": "glm-5.3",
            "maxConcurrent": 1,
        }
    ],
    "customModels": {},
    "zhipuaiApiKey": "",
    "zhipuaiThinking": True,
    "zhipuaiReasoningEffort": "default",
    "qwenApiKey": "",
    "qwenThinking": True,
    "openaiApiKey": "",
    # "default" = send nothing and let the model use its own default.
    "openaiReasoningEffort": "default",
    "geminiApiKey": "",
    "geminiSafetyFilter": True,
    "geminiReasoningEffort": "default",
    "anthropicApiKey": "",
    "anthropicEffort": "default",
    "xaiApiKey": "",
    "xaiReasoningEffort": "high",
    "moonshotApiKey": "",
    "moonshotRegion": "international",
    "moonshotReasoningEffort": "default",
    "moonshotThinking": True,
    "openrouterApiKey": "",
    "openrouterReasoning": "default",
    "openrouterSort": "",
    "openrouterDenyDataCollection": False,
    "deepseekApiKey": "",
    "deepseekApiKeys": [],
    "deepseekThinking": False,
    "deepseekReasoningEffort": "high",
    "mimoApiKey": "",
    "mimoThinking": True,
    "mimoReasoningEffort": "medium",
    # Email of the account signed in with ChatGPT (tokens live in chatgpt_auth.json).
    "chatgptAccount": "",
    "chatgptReasoningEffort": "default",
    # OpenAI-compatible gateways (Experiential Labs, UncensoredLLM, OpenAI Compatible)
    "gatewayReasoningEffort": "default",
    "experientialApiKey": "",
    "uncensoredllmApiKey": "",
    "openaicompatApiKey": "",
    "openaicompatBaseUrl": "",
    "openaicompatUserAgent": "lwntl/1.0 (+openai-compatible)",
    "openaicompatClientName": "lwntl",
    "openaicompatExtraHeaders": {},
    "temperature": 0.3,
    "maxTokensPerIteration": 16000,
    "maxContextTokens": 128000,
    "glossaryPreFilter": True,
    "theme": "light",
    "docTemplateDefault": "",  # "" = builtin:classic (see core/doc_templates.py)
    "uiLanguage": "id",
    "sourceLanguages": ["Japanese", "Chinese", "Korean", "English", "Indonesian"],
    "targetLanguages": ["Indonesian", "English"],
}


# DeepSeek retired these IDs on 2026-09-10; requests are only temporarily routed
# to V4.1 Flash, so saved workers are moved to the current name.
_DEEPSEEK_MODEL_ALIASES = {
    "deepseek-v4-flash": "deepseek-flash",
    "deepseek-v4-flash-vision-exp": "deepseek-flash",
}


# Preview IDs shut down after the same model went GA under a new name.
_SHUTDOWN_ALIASES = {
    "gemini": {"gemini-3.1-flash-lite-preview": "gemini-3.1-flash-lite"},
}


# Thinking / reasoning settings, per provider. Each worker keeps its own copy in
# worker["reasoning"]; the provider-wide values above are only the starting point
# for workers created before thinking moved to the worker (and for new workers).
REASONING_KEYS: Dict[str, tuple] = {
    "zhipuai": ("zhipuaiThinking", "zhipuaiReasoningEffort"),
    "qwen": ("qwenThinking",),
    "openai": ("openaiReasoningEffort",),
    "gemini": ("geminiReasoningEffort",),
    "anthropic": ("anthropicEffort",),
    "xai": ("xaiReasoningEffort",),
    "moonshot": ("moonshotReasoningEffort", "moonshotThinking"),
    "deepseek": ("deepseekThinking", "deepseekReasoningEffort"),
    "mimo": ("mimoThinking", "mimoReasoningEffort"),
    "chatgpt": ("chatgptReasoningEffort",),
    "openrouter": ("openrouterReasoning",),
    "experiential": ("gatewayReasoningEffort",),
    "uncensoredllm": ("gatewayReasoningEffort",),
    "openaicompat": ("gatewayReasoningEffort",),
}


def worker_reasoning(config: Dict[str, Any], worker: Dict[str, Any], provider: str) -> Dict[str, Any]:
    """The worker's thinking settings for its provider, filled from the provider-wide values."""
    own = worker.get("reasoning") if isinstance(worker.get("reasoning"), dict) else {}
    out = {}
    for key in REASONING_KEYS.get(provider, ()):
        out[key] = own[key] if key in own else config.get(key, DEFAULT_CONFIG.get(key))
    return out


def worker_config(config: Dict[str, Any], worker: Dict[str, Any]) -> Dict[str, Any]:
    """Config for one request on this worker: its provider, model, key and thinking settings."""
    result = {**config}
    result["provider"] = worker.get("provider") or config.get("provider")
    result["model"] = worker.get("model") or config.get("model")
    result["workerLabel"] = worker.get("label", "")
    if worker.get("deepseekApiKeyId"):
        result["deepseekApiKeyId"] = worker["deepseekApiKeyId"]
    result.update(worker_reasoning(config, worker, result["provider"]))
    return result


def _normalize_workers(config: Dict[str, Any]) -> Dict[str, Any]:
    """Backfill and sanitize worker profiles for old config files."""
    workers = config.get("workers")
    if not isinstance(workers, list) or not workers:
        workers = [
            {
                "id": "default",
                "label": "worker 1",
                "provider": config.get("provider", DEFAULT_CONFIG["provider"]),
                "model": config.get("model", DEFAULT_CONFIG["model"]),
            }
        ]

    normalized = []
    seen_ids = set()
    for i, worker in enumerate(workers, start=1):
        if not isinstance(worker, dict):
            continue
        worker_id = str(worker.get("id") or "").strip() or str(uuid.uuid4())
        if worker_id in seen_ids:
            worker_id = str(uuid.uuid4())
        seen_ids.add(worker_id)
        provider = str(worker.get("provider") or config.get("provider", DEFAULT_CONFIG["provider"]))
        model = str(worker.get("model") or config.get("model", DEFAULT_CONFIG["model"]))
        if provider == "deepseek":
            model = _DEEPSEEK_MODEL_ALIASES.get(model, model)
        model = _SHUTDOWN_ALIASES.get(provider, {}).get(model, model)
        normalized_worker = {
            "id": worker_id,
            "label": str(worker.get("label") or f"worker {i}").strip() or f"worker {i}",
            "provider": provider,
            "model": model,
            "maxConcurrent": max(1, int(worker.get("maxConcurrent") or 1)),
        }
        reasoning = worker_reasoning(config, worker, provider)
        if reasoning:
            normalized_worker["reasoning"] = reasoning
        # Extra instructions for this worker's model only (appended to the system prompt).
        addendum = str(worker.get("promptAddendum") or "").strip()[:6000]
        if addendum:
            normalized_worker["promptAddendum"] = addendum
        if worker.get("dashCleanup"):
            normalized_worker["dashCleanup"] = True
        if worker.get("stutterCleanup"):
            normalized_worker["stutterCleanup"] = True
        # Preserve the worker-specific DeepSeek key selection. Without this, the
        # field is stripped on every get_config()/save_config() and the worker
        # silently falls back to the default (first) key.
        deepseek_key_id = str(worker.get("deepseekApiKeyId") or "").strip()
        if deepseek_key_id:
            normalized_worker["deepseekApiKeyId"] = deepseek_key_id
        normalized.append(normalized_worker)

    if not normalized:
        normalized = DEFAULT_CONFIG["workers"].copy()

    config["workers"] = normalized
    if config.get("provider") == "deepseek":
        config["model"] = _DEEPSEEK_MODEL_ALIASES.get(config.get("model"), config.get("model"))
    if config.get("deepseekReasoningEffort") not in ("low", "high", "max"):
        config["deepseekReasoningEffort"] = "high"
    return config


def get_config() -> Dict[str, Any]:
    """
    Read config.json, merged with DEFAULT_CONFIG so new fields added in later
    versions always have a value even on old installs.

    Raises:
        FileNotFoundError: If config file doesn't exist
        json.JSONDecodeError: If config file is invalid JSON
    """
    config_path = get_config_path()

    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found at {config_path}")

    with open(config_path, 'r', encoding='utf-8') as f:
        stored = json.load(f)

    merged = {**DEFAULT_CONFIG, **stored}
    # Moonshot used the China endpoint before the region setting existed; a key
    # saved then belongs to that platform, so keep it there.
    if "moonshotRegion" not in stored and (stored.get("moonshotApiKey") or "").strip():
        merged["moonshotRegion"] = "china"
    merged = _migrate_deepseek_keys(merged)
    return _normalize_workers(merged)


def _migrate_deepseek_keys(config: Dict[str, Any]) -> Dict[str, Any]:
    """Migrate single deepseekApiKey → deepseekApiKeys list (one-time, non-destructive)."""
    import uuid as _uuid
    existing_keys = config.get("deepseekApiKeys")
    if not isinstance(existing_keys, list):
        existing_keys = []
    legacy_key = config.get("deepseekApiKey", "").strip()
    if legacy_key and not existing_keys:
        existing_keys = [{"id": str(_uuid.uuid4()), "label": "Default", "key": legacy_key}]
    config["deepseekApiKeys"] = existing_keys
    return config


def save_config(config: Dict[str, Any]) -> bool:
    """
    Save config to config.json
    
    Args:
        config: Configuration dictionary to save
        
    Returns:
        bool: True if successful
        
    Raises:
        OSError: If unable to write file
    """
    config_path = get_config_path()
    
    # Create directory if it doesn't exist
    config_path.parent.mkdir(parents=True, exist_ok=True)
    
    write_json(config_path, _normalize_workers(config))
    
    return True


def init_config() -> Dict[str, Any]:
    """
    Initialize config.json with default values if it doesn't exist
    
    Returns:
        dict: The configuration (existing or newly created)
    """
    config_path = get_config_path()
    
    if not config_path.exists():
        # Create directory if needed
        config_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Write default config
        write_json(config_path, DEFAULT_CONFIG)
        
        return _normalize_workers(DEFAULT_CONFIG.copy())
    
    # Config exists, read it
    return get_config()


def update_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    """
    Update specific fields in config
    
    Args:
        updates: Dictionary of fields to update
        
    Returns:
        dict: Updated configuration
    """
    config = get_config()
    config.update(updates)
    save_config(config)
    return config
