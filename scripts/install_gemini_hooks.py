"""Safely install or uninstall Gemini Desktop Pet hooks in ~/.gemini/settings.json.

Usage:
    python scripts/install_gemini_hooks.py install
    python scripts/install_gemini_hooks.py uninstall
    python scripts/install_gemini_hooks.py status
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = PROJECT_ROOT / "gemini_pet" / "hooks" / "gemini_cli_hook.py"
SETTINGS_PATH = Path.home() / ".gemini" / "settings.json"
HOOK_MARKER = "gemini_cli_hook.py"

EVENTS = (
    "SessionStart",
    "BeforeAgent",
    "BeforeTool",
    "AfterTool",
    "Notification",
    "AfterAgent",
    "SessionEnd",
)


def _load_settings() -> dict:
    if not SETTINGS_PATH.exists():
        return {}
    return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))


def _save_settings(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if SETTINGS_PATH.exists():
        backup = SETTINGS_PATH.with_suffix(".json.bak")
        shutil.copy2(SETTINGS_PATH, backup)
        print(f"[hooks] Backup saved to: {backup}")
    SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _strip_our_entries(entries: list) -> list:
    cleaned = []
    for item in entries:
        if not isinstance(item, dict):
            cleaned.append(item)
            continue
        if HOOK_MARKER in str(item.get("command", "")):
            continue
        sub_hooks = item.get("hooks")
        if isinstance(sub_hooks, list):
            kept = [h for h in sub_hooks if not (isinstance(h, dict) and HOOK_MARKER in str(h.get("command", "")))]
            if kept:
                new_item = dict(item)
                new_item["hooks"] = kept
                cleaned.append(new_item)
            continue
        cleaned.append(item)
    return cleaned


def install() -> int:
    data = _load_settings()
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        print("[hooks] ERROR: 'hooks' in settings.json is not an object.", file=sys.stderr)
        return 1

    py_exe = sys.executable.replace("\\", "/")
    script_path = str(HOOK_SCRIPT).replace("\\", "/")

    for ev in EVENTS:
        existing = hooks.get(ev, [])
        if not isinstance(existing, list):
            existing = []
        cleaned = _strip_our_entries(existing)
        cleaned.append(
            {
                "matcher": "*" if ev in ("BeforeTool", "AfterTool") else "",
                "hooks": [
                    {
                        "name": f"gemini-pet-{ev.lower()}",
                        "type": "command",
                        "command": f'"{py_exe}" "{script_path}" {ev}',
                        "timeout": 5000,
                    }
                ],
            }
        )
        hooks[ev] = cleaned

    _save_settings(data)
    print(f"[hooks] Installed Gemini Desktop Pet hooks into: {SETTINGS_PATH}")
    return 0


def uninstall() -> int:
    if not SETTINGS_PATH.exists():
        print("[hooks] No ~/.gemini/settings.json found; nothing to uninstall.")
        return 0
    data = _load_settings()
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for ev in list(hooks.keys()):
            if isinstance(hooks[ev], list):
                cleaned = _strip_our_entries(hooks[ev])
                if cleaned:
                    hooks[ev] = cleaned
                else:
                    del hooks[ev]
        if not hooks:
            del data["hooks"]
    _save_settings(data)
    print(f"[hooks] Removed Gemini Desktop Pet hooks from: {SETTINGS_PATH}")
    return 0


def status() -> int:
    if not SETTINGS_PATH.exists():
        print(f"[hooks] {SETTINGS_PATH} does not exist yet.")
        return 0
    data = _load_settings()
    hooks = data.get("hooks", {})
    installed = []
    for ev, entries in hooks.items() if isinstance(hooks, dict) else []:
        if HOOK_MARKER in json.dumps(entries):
            installed.append(ev)
    if installed:
        print(f"[hooks] Installed events ({len(installed)}): {', '.join(installed)}")
    else:
        print("[hooks] Gemini Desktop Pet hooks are not installed.")
    return 0


def main() -> int:
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "status").lower()
    if cmd == "install":
        return install()
    if cmd == "uninstall":
        return uninstall()
    if cmd == "status":
        return status()
    print("Usage: python scripts/install_gemini_hooks.py [install|uninstall|status]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
