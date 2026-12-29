"""Embedded localhost HTTP API + status file watcher for driving the pet."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional
from urllib.parse import urlparse

from gemini_pet.config import DEFAULT_HOST, DEFAULT_PORT, STATUS_FILE_PATH, ensure_runtime_dirs
from gemini_pet.state import PetStateStore


class _PetRequestHandler(BaseHTTPRequestHandler):
    store: PetStateStore
    quota_monitor = None
    approval_store = None
    on_state_change: Optional[Callable[[], None]] = None
    on_approval_change: Optional[Callable[[], None]] = None

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # Silence console spam in background desktop mode
        return

    def _send_json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        body = self.rfile.read(min(length, 65536))
        return json.loads(body.decode("utf-8"))

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path in ("/", "/health"):
            resolved = self.store.resolve()
            self._send_json(
                200,
                {
                    "ok": True,
                    "state": resolved.state,
                    "message": resolved.message,
                    "tasks": len(resolved.active_tasks),
                },
            )
            return

        if path == "/state":
            resolved = self.store.resolve()
            self._send_json(
                200,
                {
                    "ok": True,
                    "state": resolved.state,
                    "message": resolved.message,
                    "title": resolved.title,
                    "active_session_id": resolved.active_session_id,
                    "tasks": [
                        {
                            "session_id": t.session_id,
                            "state": t.state,
                            "message": t.message,
                            "title": t.title,
                            "source": t.source,
                            "updated_at": t.updated_at,
                        }
                        for t in resolved.active_tasks
                    ],
                },
            )
            return

        if path == "/quota":
            if self.quota_monitor is None:
                self._send_json(200, {"ok": False, "error": "quota_monitor_disabled"})
                return
            self._send_json(200, {"ok": True, **self.quota_monitor.get_view()})
            return

        if path.startswith("/approval/"):
            aid = path.split("/approval/", 1)[1].strip("/")
            if self.approval_store is None:
                self._send_json(200, {"ok": True, "status": "allow"})
                return
            item = self.approval_store.get_approval(aid)
            if item is None:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            self._send_json(200, {"ok": True, **item.to_dict()})
            return

        if path == "/approvals":
            if self.approval_store is None:
                self._send_json(200, {"ok": True, "enabled": False, "approvals": [], "questions": []})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "enabled": self.approval_store.is_enabled(),
                    "trusted_sessions": self.approval_store.get_trusted_sessions(),
                    "approvals": [a.to_dict() for a in self.approval_store.get_sticky_approvals()],
                    "questions": [q.to_dict() for q in self.approval_store.get_questions()],
                },
            )
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/")
        try:
            data = self._read_json()
        except Exception as exc:
            self._send_json(400, {"ok": False, "error": f"invalid_json: {exc}"})
            return

        if path in ("/state", "/event"):
            state = str(data.get("state", "idle"))
            message = str(data.get("message", "") or "")
            session_id = str(data.get("session_id") or data.get("task_id") or "default")
            title = str(data.get("title", "") or "")
            source = str(data.get("source", "api") or "api")
            ttl = data.get("ttl")
            ttl_val = float(ttl) if ttl is not None else None
            show_bubble = bool(data.get("show_bubble", True))

            resolved = self.store.update(
                state=state,
                message=message,
                session_id=session_id,
                title=title,
                source=source,
                ttl=ttl_val,
                show_bubble=show_bubble,
            )
            if self.on_state_change:
                self.on_state_change()
            self._send_json(
                200,
                {
                    "ok": True,
                    "state": resolved.state,
                    "message": resolved.message,
                    "tasks": len(resolved.active_tasks),
                },
            )
            return

        if path == "/clear":
            session_id = data.get("session_id") or data.get("task_id")
            if session_id:
                resolved = self.store.clear_session(str(session_id))
                if self.approval_store is not None:
                    self.approval_store.clear_session(str(session_id))
            else:
                resolved = self.store.clear_all()
                if self.approval_store is not None:
                    self.approval_store.clear_all_resolved()
            if self.on_state_change:
                self.on_state_change()
            if self.on_approval_change:
                self.on_approval_change()
            self._send_json(200, {"ok": True, "state": resolved.state})
            return

        if path == "/wake":
            resolved = self.store.wake_up()
            if self.on_state_change:
                self.on_state_change()
            self._send_json(200, {"ok": True, "state": resolved.state})
            return

        if path == "/quota/refresh":
            if self.quota_monitor is not None:
                self.quota_monitor.refresh_now()
            self._send_json(200, {"ok": self.quota_monitor is not None})
            return

        if path == "/quota/account":
            if self.quota_monitor is None:
                self._send_json(404, {"ok": False, "error": "quota_monitor_disabled"})
                return
            label = data.get("label")
            new_lbl = self.quota_monitor.switch_active_account(str(label) if label else None)
            self._send_json(200, {"ok": True, "active_label": new_lbl})
            return

        if path == "/approval":
            if self.approval_store is None or not self.approval_store.is_enabled():
                self._send_json(200, {"ok": True, "mode": "disabled"})
                return
            sid = str(data.get("session_id") or "antigravity")
            if self.approval_store.is_session_trusted(sid):
                self._send_json(200, {"ok": True, "mode": "trusted"})
                return
            item = self.approval_store.create_approval(
                session_id=sid,
                title=str(data.get("title") or "Antigravity"),
                command=str(data.get("command") or ""),
                summary=str(data.get("summary") or ""),
                tool_call_id=str(data.get("tool_call_id") or ""),
                timeout_seconds=float(data.get("timeout", 60.0) or 60.0),
            )
            self.store.update(
                state="waiting",
                title=item.title,
                message="有命令等你审批",
                session_id=item.session_id,
                source="antigravity",
                show_bubble=False,
            )
            if self.on_state_change:
                self.on_state_change()
            if self.on_approval_change:
                self.on_approval_change()
            self._send_json(200, {"ok": True, "mode": "wait", **item.to_dict()})
            return

        if path.startswith("/approval/") and path.endswith("/handoff"):
            aid = path[len("/approval/"):-len("/handoff")].strip("/")
            if self.approval_store is not None:
                item = self.approval_store.mark_handed_off(aid)
                if item is not None:
                    self.store.update(
                        state="waiting",
                        title=item.title,
                        message="有命令待审批（已转交窗口）",
                        session_id=item.session_id,
                        source="antigravity",
                        show_bubble=False,
                    )
                    if self.on_state_change:
                        self.on_state_change()
                    if self.on_approval_change:
                        self.on_approval_change()
            self._send_json(200, {"ok": True})
            return

        if path == "/question":
            if self.approval_store is not None:
                sid = str(data.get("session_id") or "antigravity")
                title = str(data.get("title") or "Antigravity")
                question = str(data.get("question") or "")
                self.approval_store.set_question(
                    session_id=sid,
                    title=title,
                    question=question,
                    tool_call_id=str(data.get("tool_call_id") or ""),
                )
                self.store.update(
                    state="waiting",
                    title=title,
                    message=question or "有选择等你确认哦～",
                    session_id=sid,
                    source="antigravity",
                    show_bubble=True,
                )
                if self.on_state_change:
                    self.on_state_change()
                if self.on_approval_change:
                    self.on_approval_change()
            self._send_json(200, {"ok": True})
            return

        if path == "/tool_done":
            if self.approval_store is not None:
                self.approval_store.clear_for_tool_done(
                    session_id=str(data.get("session_id") or "antigravity"),
                    tool_name=str(data.get("tool_name") or ""),
                    tool_call_id=str(data.get("tool_call_id") or ""),
                )
                if self.on_approval_change:
                    self.on_approval_change()
            self._send_json(200, {"ok": True})
            return

        # Extension point for future Gemini API chat integration:
        # POST /chat can be added here later without restructuring the app.
        if path == "/quota":
            if self.quota_monitor is None:
                self._send_json(200, {"ok": False, "error": "quota_monitor_disabled"})
                return
            self._send_json(200, {"ok": True, **self.quota_monitor.get_view()})
            return

        if path.startswith("/approval/"):
            aid = path.split("/approval/", 1)[1].strip("/")
            if self.approval_store is None:
                self._send_json(200, {"ok": True, "status": "allow"})
                return
            item = self.approval_store.get_approval(aid)
            if item is None:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            self._send_json(200, {"ok": True, **item.to_dict()})
            return

        if path == "/approvals":
            if self.approval_store is None:
                self._send_json(200, {"ok": True, "enabled": False, "approvals": [], "questions": []})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "enabled": self.approval_store.is_enabled(),
                    "trusted_sessions": self.approval_store.get_trusted_sessions(),
                    "approvals": [a.to_dict() for a in self.approval_store.get_sticky_approvals()],
                    "questions": [q.to_dict() for q in self.approval_store.get_questions()],
                },
            )
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_DELETE(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/")
        if path.startswith("/session/"):
            sid = path.split("/session/", 1)[1]
            resolved = self.store.clear_session(sid)
            if self.on_state_change:
                self.on_state_change()
            self._send_json(200, {"ok": True, "state": resolved.state})
            return
        if path == "/quota":
            if self.quota_monitor is None:
                self._send_json(200, {"ok": False, "error": "quota_monitor_disabled"})
                return
            self._send_json(200, {"ok": True, **self.quota_monitor.get_view()})
            return

        if path.startswith("/approval/"):
            aid = path.split("/approval/", 1)[1].strip("/")
            if self.approval_store is None:
                self._send_json(200, {"ok": True, "status": "allow"})
                return
            item = self.approval_store.get_approval(aid)
            if item is None:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            self._send_json(200, {"ok": True, **item.to_dict()})
            return

        if path == "/approvals":
            if self.approval_store is None:
                self._send_json(200, {"ok": True, "enabled": False, "approvals": [], "questions": []})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "enabled": self.approval_store.is_enabled(),
                    "trusted_sessions": self.approval_store.get_trusted_sessions(),
                    "approvals": [a.to_dict() for a in self.approval_store.get_sticky_approvals()],
                    "questions": [q.to_dict() for q in self.approval_store.get_questions()],
                },
            )
            return

        self._send_json(404, {"ok": False, "error": "not_found"})


class PetControlServer:
    """Runs both an HTTP server and a lightweight status.json file watcher."""

    def __init__(
        self,
        store: PetStateStore,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        on_state_change: Optional[Callable[[], None]] = None,
        quota_monitor=None,
        approval_store=None,
        on_approval_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self.store = store
        self.host = host
        self.port = port
        self.on_state_change = on_state_change
        self.quota_monitor = quota_monitor
        self.approval_store = approval_store
        self.on_approval_change = on_approval_change
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._server_thread: Optional[threading.Thread] = None
        self._watcher_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._last_mtime = 0.0
        self.started_ok = False
        self.bind_error: Optional[str] = None

    def start(self) -> None:
        ensure_runtime_dirs()
        handler_cls = type(
            "BoundPetRequestHandler",
            (_PetRequestHandler,),
            {
                "store": self.store,
                "quota_monitor": self.quota_monitor,
                "approval_store": self.approval_store,
                "on_state_change": self.on_state_change,
                "on_approval_change": self.on_approval_change,
            },
        )
        try:
            self._httpd = ThreadingHTTPServer((self.host, self.port), handler_cls)
            self._httpd.daemon_threads = True
            self.started_ok = True
            self._server_thread = threading.Thread(
                target=self._httpd.serve_forever,
                name="gemini-pet-http",
                daemon=True,
            )
            self._server_thread.start()
        except OSError as exc:
            self.started_ok = False
            self.bind_error = str(exc)

        if STATUS_FILE_PATH.exists():
            try:
                self._last_mtime = STATUS_FILE_PATH.stat().st_mtime
            except OSError:
                self._last_mtime = 0.0

        self._watcher_thread = threading.Thread(
            target=self._watch_status_file,
            name="gemini-pet-filewatch",
            daemon=True,
        )
        self._watcher_thread.start()

    def _watch_status_file(self) -> None:
        while not self._stop_event.is_set():
            try:
                if STATUS_FILE_PATH.exists():
                    mtime = STATUS_FILE_PATH.stat().st_mtime
                    if mtime > self._last_mtime:
                        self._last_mtime = mtime
                        raw = STATUS_FILE_PATH.read_text(encoding="utf-8")
                        data = json.loads(raw)
                        if isinstance(data, dict):
                            self.store.update(
                                state=str(data.get("state", "idle")),
                                message=str(data.get("message", "") or ""),
                                session_id=str(data.get("session_id", "status-file") or "status-file"),
                                title=str(data.get("title", "") or ""),
                                source="file",
                                ttl=float(data["ttl"]) if data.get("ttl") is not None else None,
                            )
                            if self.on_state_change:
                                self.on_state_change()
            except Exception:
                pass
            time.sleep(0.4)

    def stop(self) -> None:
        self._stop_event.set()
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
