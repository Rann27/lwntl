"""
Connect LWNTL to Antigravity: the MCP server entry in Antigravity's mcp_config.json
and the `lwntl-translate` skill. Settings → Antigravity (MCP) shows the state and
installs both on request; nothing is written without that click.
"""

import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
SKILL_SRC = ROOT / "mcp" / "antigravity" / "lwntl-translate" / "SKILL.md"
SERVER = ROOT / "mcp_server.py"
GEMINI = Path.home() / ".gemini" / "config"
CONFIG = GEMINI / "mcp_config.json"
SKILL_DST = GEMINI / "skills" / "lwntl-translate" / "SKILL.md"
PERMISSION = "mcp(lwntl/*)"


def _python() -> str:
    """A console Python for the stdio server (pythonw has no usable stdio)."""
    venv = ROOT / "venv" / "Scripts" / "python.exe"
    if venv.exists():
        return str(venv)
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        exe = exe.with_name("python.exe")
    return str(exe)


def server_entry() -> Dict[str, Any]:
    return {"command": _python(), "args": [str(SERVER)], "cwd": str(ROOT)}


def _read_config() -> Dict[str, Any]:
    if not CONFIG.exists():
        return {}
    text = CONFIG.read_text(encoding="utf-8").strip()
    return json.loads(text) if text else {}


def status() -> Dict[str, Any]:
    frozen = bool(getattr(sys, "frozen", False))
    entry = server_entry()
    config_ok = False
    config_error = ""
    try:
        current = (_read_config().get("mcpServers") or {}).get("lwntl")
        config_ok = bool(current) and current.get("command") == entry["command"] and current.get("args") == entry["args"]
    except Exception as e:
        config_error = f"mcp_config.json tidak bisa dibaca: {e}"
    skill_ok = SKILL_DST.exists() and SKILL_SRC.exists() and SKILL_DST.read_bytes() == SKILL_SRC.read_bytes()
    return {
        "supported": not frozen and SERVER.exists(),
        "configPath": str(CONFIG),
        "skillPath": str(SKILL_DST),
        "configInstalled": config_ok,
        "skillInstalled": skill_ok,
        "configError": config_error,
        "snippet": json.dumps({"mcpServers": {"lwntl": entry}}, indent=2, ensure_ascii=False),
        "permission": PERMISSION,
        "skillName": "lwntl-translate",
    }


def install() -> Dict[str, Any]:
    """Add/refresh the `lwntl` server in mcp_config.json (backup first) and copy the skill."""
    if getattr(sys, "frozen", False):
        raise RuntimeError("Mode MCP butuh LWNTL yang dijalankan dari source (run.bat).")
    try:
        config = _read_config()
    except Exception as e:
        raise RuntimeError(f"mcp_config.json berisi JSON yang tidak valid, perbaiki dulu: {e}")
    if CONFIG.exists():
        shutil.copy2(CONFIG, CONFIG.with_suffix(".json.bak"))
    config.setdefault("mcpServers", {})["lwntl"] = server_entry()
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    SKILL_DST.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SKILL_SRC, SKILL_DST)
    return status()
