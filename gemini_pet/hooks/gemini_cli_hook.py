"""Gemini CLI Hook bridge script.

Reads a Gemini CLI hook JSON payload from stdin, maps the lifecycle event to a
Gemini Desktop Pet state update, posts it to the local pet HTTP API (with a
short timeout so Gemini CLI is never blocked), and always prints valid JSON `{}`
to stdout per Gemini CLI's hook contract.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict

DEFAULT_PORT = 47621


def _short(text: Any, limit: int = 44) -> str:
    s = " ".join(str(text or "").split())
    if len(s) > limit:
        return s[: limit - 1] + "…"
    return s


def _friendly_tool_label(tool_name: str, tool_input: dict | None) -> str:
    name = tool_name or "tool"
    mapping = {
        "run_shell_command": "执行命令",
        "shell": "执行命令",
        "read_file": "读取文件",
        "read_many_files": "批量读取",
        "write_file": "写入文件",
        "replace": "修改代码",
        "edit": "修改代码",
        "glob": "搜索文件",
        "search_file_content": "搜索代码",
        "grep": "搜索代码",
        "web_fetch": "抓取网页",
        "google_web_search": "联网搜索",
    }
    label = mapping.get(name, f"调用 {name}")
    detail = ""
    if isinstance(tool_input, dict):
        for key in ("command", "file_path", "path", "pattern", "query", "url"):
            val = tool_input.get(key)
            if val:
                detail = _short(val, 26)
                break
    return f"{label}: {detail}" if detail else label


def _map_event(event: str, payload: Dict[str, Any]) -> Dict[str, Any] | None:
    session_id = str(payload.get("session_id") or os.environ.get("GEMINI_SESSION_ID") or "gemini-cli")
    cwd = str(payload.get("cwd") or os.getcwd())
    project = Path(cwd).name if cwd else "Gemini CLI"
    ev = event.strip()

    if ev in ("SessionStart",):
        return {
            "session_id": session_id,
            "state": "idle",
            "title": project,
            "message": f"已连接到 {project}",
            "source": "gemini-cli",
            "ttl": 4.0,
        }

    if ev in ("BeforeAgent", "UserPromptSubmit"):
        prompt = _short(payload.get("prompt", ""), 32)
        msg = f"思考中：{prompt}" if prompt else "正在分析你的请求…"
        return {
            "session_id": session_id,
            "state": "thinking",
            "title": project,
            "message": msg,
            "source": "gemini-cli",
        }

    if ev in ("BeforeTool",):
        tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
        tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else None
        return {
            "session_id": session_id,
            "state": "working",
            "title": project,
            "message": _friendly_tool_label(tool_name, tool_input),
            "source": "gemini-cli",
        }

    if ev in ("AfterTool",):
        tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
        tool_resp = payload.get("tool_response")
        has_error = False
        if isinstance(tool_resp, dict):
            has_error = bool(tool_resp.get("error") or tool_resp.get("isError"))
        if has_error:
            return {
                "session_id": session_id,
                "state": "error",
                "title": project,
                "message": f"工具执行出错：{tool_name or 'unknown'}",
                "source": "gemini-cli",
                "ttl": 10.0,
            }
        return {
            "session_id": session_id,
            "state": "thinking",
            "title": project,
            "message": "正在消化工具结果…",
            "source": "gemini-cli",
            "show_bubble": False,
        }

    if ev in ("Notification",):
        msg = _short(payload.get("message") or payload.get("notification") or "需要你的确认～", 48)
        return {
            "session_id": session_id,
            "state": "waiting",
            "title": project,
            "message": msg,
            "source": "gemini-cli",
        }

    if ev in ("AfterAgent", "Stop"):
        return {
            "session_id": session_id,
            "state": "completed",
            "title": project,
            "message": "这一轮任务完成啦！",
            "source": "gemini-cli",
            "ttl": 7.0,
        }

    if ev in ("SessionEnd",):
        return {"__clear__": True, "session_id": session_id}

    return None


def _post(port: int, path: str, body: dict) -> None:
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=0.35):
            pass
    except Exception:
        # Silently ignore if the desktop pet is not currently running
        return


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    port = int(os.environ.get("GEMINI_PET_PORT", DEFAULT_PORT))

    raw_stdin = ""
    try:
        if not sys.stdin.isatty():
            raw_stdin = sys.stdin.read()
    except Exception:
        raw_stdin = ""

    payload: Dict[str, Any] = {}
    if raw_stdin.strip():
        try:
            parsed = json.loads(raw_stdin)
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:
            payload = {}

    if not event:
        event = str(payload.get("hook_event_name") or payload.get("event") or "")

    mapped = _map_event(event, payload)
    if mapped:
        if mapped.get("__clear__"):
            _post(port, "/clear", {"session_id": mapped["session_id"]})
        else:
            _post(port, "/state", mapped)

    # Golden rule for Gemini CLI hooks: always emit valid JSON to stdout.
    sys.stdout.write("{}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
