"""Antigravity lifecycle hook bridge for Gemini Desktop Pet (Gemi).

- Strictly obeys Antigravity's protojson stdout contract (camelCase input,
  exact per-event JSON output).
- Auto-launches the desktop pet window (detached via pythonw.exe) on
  SessionStart when port 47621 is not already listening, guarded by a cooldown
  lockfile so duplicates are never spawned.
- Uses ultra-short timeouts (0.25s) so it never slows down Antigravity.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
LOCK_FILE = DATA_DIR / ".autostart.lock"
TITLE_CACHE_FILE = DATA_DIR / "session_titles.json"
DEFAULT_PORT = 47621
AUTOSTART_COOLDOWN_SECONDS = 20.0
TITLE_CACHE_TTL_SECONDS = 60.0


def _short(text: Any, limit: int = 38) -> str:
    s = " ".join(str(text or "").split())
    return s[: limit - 1] + "…" if len(s) > limit else s


def _is_port_open(port: int, timeout: float = 0.12) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _find_pythonw() -> str:
    sibling = Path(sys.executable).with_name("pythonw.exe")
    if sibling.exists():
        return str(sibling)
    on_path = shutil.which("pythonw")
    if on_path:
        return on_path
    return sys.executable


def _autostart_pet_if_needed(port: int) -> bool:
    """Launch Gemi detached when Antigravity starts a session and pet isn't running."""
    if _is_port_open(port):
        return False

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now = time.time()
    if LOCK_FILE.exists():
        try:
            last = float(LOCK_FILE.read_text(encoding="utf-8").strip() or "0")
            if now - last < AUTOSTART_COOLDOWN_SECONDS:
                return False
        except Exception:
            pass
    try:
        LOCK_FILE.write_text(str(now), encoding="utf-8")
    except Exception:
        pass

    pyw = _find_pythonw()
    main_py = str(PROJECT_ROOT / "main.py")
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    try:
        subprocess.Popen(
            [pyw, main_py, "--port", str(port)],
            cwd=str(PROJECT_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
        return True
    except Exception:
        return False


def _friendly_tool_label(tool_name: str, args: dict | None) -> str:
    mapping = {
        "run_command": "执行命令",
        "read_file": "读取文件",
        "write_file": "写入文件",
        "edit_file": "修改代码",
        "search_web": "联网搜索",
        "invoke_subagent": "调用子智能体",
        "call_mcp_tool": "调用 MCP 工具",
        "ask_question": "等待你做选择",
        "list_resources": "读取资源列表",
        "read_resource": "读取资源",
    }
    label = mapping.get(tool_name, f"调用 {tool_name}" if tool_name else "执行任务")
    if isinstance(args, dict):
        if tool_name == "run_command" and args.get("toolSummary"):
            return f"{label}：{_short(args['toolSummary'], 22)}"
        for key in ("Path", "query", "ToolName", "Role"):
            val = args.get(key)
            if val:
                txt = Path(str(val)).name if key == "Path" else str(val)
                return f"{label}：{_short(txt, 22)}"
    return label


def _load_title_cache() -> Dict[str, dict]:
    if not TITLE_CACHE_FILE.exists():
        return {}
    try:
        loaded = json.loads(TITLE_CACHE_FILE.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _save_title_cache(cache: Dict[str, dict]) -> None:
    try:
        if len(cache) > 80:
            oldest = sorted(cache.items(), key=lambda kv: float(kv[1].get("ts", 0)))[:30]
            for k, _ in oldest:
                cache.pop(k, None)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TITLE_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _extract_title_from_transcript(transcript_path: str) -> str:
    """Derive a clean readable name from the first USER_INPUT line of transcriptPath."""
    if not transcript_path:
        return ""
    tp = Path(transcript_path)
    if not tp.exists():
        return ""
    try:
        with tp.open("r", encoding="utf-8", errors="ignore") as f:
            for i, line in enumerate(f):
                if i > 12:
                    break
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if obj.get("type") != "USER_INPUT":
                    continue
                raw = str(obj.get("content") or "")
                m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", raw, flags=re.DOTALL)
                text = (m.group(1) if m else raw).strip()
                # Prefer non-URL prose when a link is followed by a question
                no_urls = re.sub(r"https?://\S+", "", text).strip(" ,，。:：-—\n\t")
                candidate = no_urls if len(no_urls) >= 4 else text
                return _short(candidate, 28)
    except Exception:
        return ""
    return ""


def _fetch_conversation_title(session_id: str, transcript_path: str = "") -> str:
    """Resolve the human-readable conversation name via official API, cache, or transcript."""
    if not session_id or session_id == "antigravity":
        return ""

    now = time.time()
    cache = _load_title_cache()
    entry = cache.get(session_id)
    cached_title = str(entry.get("title") or "") if isinstance(entry, dict) else ""
    cached_source = str(entry.get("source") or "api") if isinstance(entry, dict) else ""
    cache_fresh = isinstance(entry, dict) and (now - float(entry.get("ts", 0)) < TITLE_CACHE_TTL_SECONDS)

    # 1. Try the documented ConversationService if injected by Antigravity
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if addr and token and (not cache_fresh or cached_source != "api"):
        try:
            req = urllib.request.Request(
                f"http://{addr}/product.v1.ConversationService/GetConversation",
                data=json.dumps({"conversationId": session_id}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                    "x-antigravity-csrf-token": token,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=0.22) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ann = data.get("annotations") if isinstance(data.get("annotations"), dict) else {}
            st = data.get("state") if isinstance(data.get("state"), dict) else {}
            title = _short(ann.get("title") or st.get("summary") or "", 64)
            if title:
                cache[session_id] = {"title": title, "ts": now, "source": "api"}
                _save_title_cache(cache)
                return title
        except Exception:
            pass

    # 2. Always honor cached real titles even when hooks don't receive LS env vars
    if cached_title:
        return cached_title

    # 3. Fallback to first USER_INPUT inside the hook-provided transcriptPath
    from_tx = _extract_title_from_transcript(transcript_path)
    if from_tx:
        cache[session_id] = {"title": from_tx, "ts": now, "source": "transcript"}
        _save_title_cache(cache)
        return from_tx

    return ""


def _project_title(payload: Dict[str, Any], session_id: str = "") -> str:
    transcript_path = str(payload.get("transcriptPath") or "")
    real_title = _fetch_conversation_title(session_id, transcript_path)
    if real_title:
        return real_title
    ws = payload.get("workspacePaths")
    if isinstance(ws, list) and ws:
        return Path(str(ws[0])).name or "Antigravity"
    cwd = payload.get("cwd")
    if cwd:
        return Path(str(cwd)).name or "Antigravity"
    # Distinguish concurrent workspace-less conversations cleanly by short ID
    short_id = session_id.replace("-", "")[-4:] if session_id and session_id != "antigravity" else ""
    return f"会话 #{short_id}" if short_id else "Antigravity"


def _post(port: int, path: str, body: dict, timeout: float = 0.25) -> None:
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            pass
    except Exception:
        return


def _post_json(port: int, path: str, body: dict, timeout: float = 0.5) -> dict | None:
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _get_json(port: int, path: str, timeout: float = 0.5) -> dict | None:
    url = f"http://127.0.0.1:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _extract_question_text(tool_args: dict | None) -> str:
    """Return ONLY the question body (no options) from ask_question tool args."""
    if not isinstance(tool_args, dict):
        return "有选择等你确认哦～"
    questions = tool_args.get("questions")
    if isinstance(questions, list) and questions:
        texts = []
        for q in questions[:2]:
            if isinstance(q, dict) and q.get("question"):
                texts.append(_short(q["question"], 90))
        if texts:
            return "；".join(texts) + ("（等多题）" if len(questions) > 2 else "")
    return "有选择等你确认哦～"


def _request_command_approval(
    port: int,
    session_id: str,
    title: str,
    tool_call_id: str,
    tool_args: dict | None,
    timeout_s: float = 60.0,
) -> dict:
    """Submit run_command for quick approval in Gemi; hand off to Antigravity after 60s."""
    command = ""
    summary = ""
    if isinstance(tool_args, dict):
        command = str(tool_args.get("CommandLine") or "")
        summary = str(tool_args.get("toolSummary") or "")

    created = _post_json(
        port,
        "/approval",
        {
            "session_id": session_id,
            "title": title,
            "command": command,
            "summary": summary,
            "tool_call_id": tool_call_id,
            "timeout": timeout_s,
        },
        timeout=0.5,
    )
    if not created or not created.get("ok"):
        # Pet not running -> stay completely non-intrusive
        return {"decision": "allow"}
    if created.get("mode") in ("disabled", "trusted"):
        return {"decision": "allow"}

    aid = str(created.get("id") or "")
    if not aid:
        return {"decision": "allow"}

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(0.25)
        st = _get_json(port, f"/approval/{aid}", timeout=0.5)
        if not st or not st.get("ok"):
            # Pet closed mid-wait -> hand back safely to Antigravity native prompt
            return {"decision": "ask"}
        status = str(st.get("status") or "")
        if status == "allow":
            return {"decision": "allow"}
        if status == "deny":
            return {"decision": "deny", "reason": "用户在 Gemi 面板拒绝了该命令执行"}
        if status in ("ask", "handed_off"):
            return {"decision": "ask"}

    # Timed out after 60s -> mark handed off so Gemi panel keeps showing pending approval!
    _post(port, f"/approval/{aid}/handoff", {}, timeout=0.4)
    return {"decision": "ask"}


def _stdout_for_event(event: str) -> dict:
    if event == "PreToolUse":
        return {"decision": "allow"}
    if event == "Stop":
        return {"decision": ""}
    if event in ("SessionStart", "PreInvocation", "PostInvocation"):
        return {"injectSteps": []}
    return {}


def main() -> int:
    event_arg = sys.argv[1] if len(sys.argv) > 1 else ""
    port = int(os.environ.get("GEMINI_PET_PORT", DEFAULT_PORT))

    raw = ""
    try:
        if not sys.stdin.isatty():
            raw = sys.stdin.read()
    except Exception:
        raw = ""

    payload: Dict[str, Any] = {}
    if raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:
            payload = {}

    event = event_arg or str(payload.get("hookEventName") or "")
    session_id = str(payload.get("conversationId") or "antigravity")
    title = _project_title(payload, session_id)
    custom_stdout: dict | None = None

    try:
        if event == "SessionStart":
            _autostart_pet_if_needed(port)
            # If already running, show a soft arrival ping
            if _is_port_open(port):
                _post(
                    port,
                    "/state",
                    {
                        "session_id": session_id,
                        "state": "idle",
                        "title": title,
                        "message": "Gemi 已连线 Antigravity～",
                        "source": "antigravity",
                        "ttl": 3.5,
                    },
                )

        elif event == "PreInvocation":
            inv_num = int(payload.get("invocationNum") or 0)
            prompt = _short(payload.get("lastUserInput") or "", 28)
            msg = f"思考：{prompt}" if (inv_num == 0 and prompt) else "正在思考下一步…"
            _post(
                port,
                "/state",
                {
                    "session_id": session_id,
                    "state": "thinking",
                    "title": title,
                    "message": msg,
                    "source": "antigravity",
                    "show_bubble": inv_num == 0,
                },
            )

        elif event == "PreToolUse":
            tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
            tool_name = str(tool_call.get("name") or "")
            tool_call_id = str(tool_call.get("id") or "")
            tool_args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else None
            if tool_name == "ask_question":
                q_text = _extract_question_text(tool_args)
                _post(
                    port,
                    "/question",
                    {
                        "session_id": session_id,
                        "title": title,
                        "question": q_text,
                        "tool_call_id": tool_call_id,
                    },
                )
            elif tool_name == "run_command":
                custom_stdout = _request_command_approval(
                    port=port,
                    session_id=session_id,
                    title=title,
                    tool_call_id=tool_call_id,
                    tool_args=tool_args,
                    timeout_s=60.0,
                )
                if custom_stdout.get("decision") == "allow":
                    _post(
                        port,
                        "/state",
                        {
                            "session_id": session_id,
                            "state": "working",
                            "title": title,
                            "message": _friendly_tool_label(tool_name, tool_args),
                            "source": "antigravity",
                        },
                    )
            elif tool_name not in ("update_focus", "update_steps"):
                _post(
                    port,
                    "/state",
                    {
                        "session_id": session_id,
                        "state": "working",
                        "title": title,
                        "message": _friendly_tool_label(tool_name, tool_args),
                        "source": "antigravity",
                    },
                )

        elif event == "PostToolUse":
            tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
            tool_name = str(tool_call.get("name") or "")
            tool_call_id = str(tool_call.get("id") or "")
            if tool_name in ("ask_question", "run_command"):
                _post(
                    port,
                    "/tool_done",
                    {
                        "session_id": session_id,
                        "tool_name": tool_name,
                        "tool_call_id": tool_call_id,
                    },
                )
            err = payload.get("error")
            if err:
                _post(
                    port,
                    "/state",
                    {
                        "session_id": session_id,
                        "state": "error",
                        "title": title,
                        "message": f"{tool_name or '工具'} 报错：{_short(err, 26)}",
                        "source": "antigravity",
                        "ttl": 9.0,
                    },
                )

        elif event == "Stop":
            reason = str(payload.get("terminationReason") or "")
            if reason == "ERROR":
                err = _short(payload.get("error") or "执行中断", 30)
                _post(
                    port,
                    "/state",
                    {
                        "session_id": session_id,
                        "state": "error",
                        "title": title,
                        "message": f"出错啦：{err}",
                        "source": "antigravity",
                        "ttl": 10.0,
                    },
                )
            elif reason == "USER_CANCELED":
                _post(port, "/clear", {"session_id": session_id})
            else:
                _post(
                    port,
                    "/state",
                    {
                        "session_id": session_id,
                        "state": "completed",
                        "title": title,
                        "message": "本轮任务完成啦！",
                        "source": "antigravity",
                        "ttl": 6.5,
                    },
                )
    except Exception:
        # Never fail or block Antigravity
        pass

    out_obj = custom_stdout if custom_stdout is not None else _stdout_for_event(event)
    sys.stdout.write(json.dumps(out_obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
