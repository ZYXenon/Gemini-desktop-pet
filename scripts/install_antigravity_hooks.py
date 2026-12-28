"""Safely install / uninstall / inspect Antigravity global hooks for Gemi pet.

Target file: ~/.gemini/config/hooks.json
Preserves all existing hooks and creates a .json.bak backup before modifying.

Usage:
    python scripts/install_antigravity_hooks.py install
    python scripts/install_antigravity_hooks.py uninstall
    python scripts/install_antigravity_hooks.py status
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = PROJECT_ROOT / "gemini_pet" / "hooks" / "antigravity_hook.py"
HOOKS_PATH = Path.home() / ".gemini" / "config" / "hooks.json"
HOOK_NAME = "gemini-pet-gemi"
LEGACY_HOOK_NAMES = ("gemini-pet-hajimi",)


def _find_python() -> str:
    return sys.executable


def _load() -> dict:
    if not HOOKS_PATH.exists():
        return {}
    return json.loads(HOOKS_PATH.read_text(encoding="utf-8"))


def _save(data: dict) -> None:
    HOOKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if HOOKS_PATH.exists():
        backup = HOOKS_PATH.with_suffix(".json.bak")
        shutil.copy2(HOOKS_PATH, backup)
        print(f"[agy-hooks] Backup saved to: {backup}")
    HOOKS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def install() -> int:
    data = _load()
    if not isinstance(data, dict):
        print("[agy-hooks] ERROR: hooks.json root must be a JSON object.", file=sys.stderr)
        return 1

    py_exe = _find_python().replace("\\", "/")
    script = str(HOOK_SCRIPT).replace("\\", "/")

    def cmd(event: str, timeout_s: int = 5) -> dict:
        return {
            "type": "command",
            "command": f'"{py_exe}" "{script}" {event}',
            "timeout": timeout_s,
        }

    for old in LEGACY_HOOK_NAMES:
        data.pop(old, None)
    data[HOOK_NAME] = {
        "enabled": True,
        "SessionStart": [cmd("SessionStart")],
        "PreInvocation": [cmd("PreInvocation")],
        "PreToolUse": [
            {
                "matcher": "*",
                "hooks": [cmd("PreToolUse", timeout_s=75)],
            }
        ],
        "PostToolUse": [
            {
                "matcher": "*",
                "hooks": [cmd("PostToolUse")],
            }
        ],
        "Stop": [cmd("Stop")],
    }
    _save(data)
    print(f"[agy-hooks] Installed '{HOOK_NAME}' into: {HOOKS_PATH}")
    return 0


def uninstall() -> int:
    if not HOOKS_PATH.exists():
        print("[agy-hooks] No hooks.json found; nothing to remove.")
        return 0
    data = _load()
    removed = []
    for name in (HOOK_NAME, *LEGACY_HOOK_NAMES):
        if name in data:
            del data[name]
            removed.append(name)
    if removed:
        _save(data)
        print(f"[agy-hooks] Removed {', '.join(removed)} from: {HOOKS_PATH}")
    else:
        print(f"[agy-hooks] '{HOOK_NAME}' not present.")
    return 0


def status() -> int:
    if not HOOKS_PATH.exists():
        print(f"[agy-hooks] {HOOKS_PATH} does not exist yet.")
        return 0
    data = _load()
    if HOOK_NAME in data:
        enabled = data[HOOK_NAME].get("enabled", True)
        events = [k for k in data[HOOK_NAME].keys() if k != "enabled"]
        print(f"[agy-hooks] Installed '{HOOK_NAME}' (enabled={enabled}): {', '.join(events)}")
    else:
        print(f"[agy-hooks] '{HOOK_NAME}' is not installed. Existing keys: {list(data.keys())}")
    return 0


def main() -> int:
    action = (sys.argv[1] if len(sys.argv) > 1 else "status").lower()
    if action == "install":
        return install()
    if action == "uninstall":
        return uninstall()
    if action == "status":
        return status()
    print("Usage: python scripts/install_antigravity_hooks.py [install|uninstall|status]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
