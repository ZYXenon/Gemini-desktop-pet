"""Thread-safe multi-session state manager with Codex-style priority resolution."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from gemini_pet.config import (
    COMPLETED_HOLD_SECONDS,
    DEFAULT_SESSION_STALE_SECONDS,
    SLEEP_TIMEOUT_SECONDS,
    STATES,
    USER_CONFIG_PATH,
    WORKING_STALE_SECONDS,
    ensure_runtime_dirs,
    normalize_state,
)


@dataclass
class TaskStatus:
    session_id: str
    state: str
    message: str = ""
    title: str = ""
    source: str = "api"
    updated_at: float = field(default_factory=time.time)
    ttl: Optional[float] = None  # Optional auto-expire in seconds


@dataclass(frozen=True)
class ResolvedState:
    state: str
    message: str
    title: str
    active_session_id: str
    active_tasks: List[TaskStatus]
    bubble_token: int
    source: str


class PetStateStore:
    """Tracks concurrent Gemini sessions and picks the highest-priority visual state."""

    def __init__(self, sleep_timeout: float = SLEEP_TIMEOUT_SECONDS) -> None:
        self._lock = threading.RLock()
        self._tasks: Dict[str, TaskStatus] = {}
        self._sleep_timeout = sleep_timeout
        self._last_activity_at = time.time()
        self._bubble_token = 0
        self._last_signature: tuple[str, str, str, str] = ("", "", "", "")
        self._manual_override: Optional[TaskStatus] = None
        self._force_awake_until = 0.0

    def update(
        self,
        state: str,
        message: str = "",
        session_id: str = "default",
        title: str = "",
        source: str = "api",
        ttl: Optional[float] = None,
        show_bubble: bool = True,
    ) -> ResolvedState:
        canonical = normalize_state(state)
        now = time.time()
        meta = STATES[canonical]
        final_msg = message.strip() if message else ""

        with self._lock:
            self._last_activity_at = now
            if source == "demo":
                self._manual_override = TaskStatus(
                    session_id="__demo__",
                    state=canonical,
                    message=final_msg or meta.default_message,
                    title=title or "状态预览",
                    source=source,
                    updated_at=now,
                    ttl=ttl,
                )
            else:
                self._manual_override = None
                if canonical == "idle" and not final_msg:
                    self._tasks.pop(session_id, None)
                else:
                    effective_ttl = ttl
                    if effective_ttl is None and canonical == "completed":
                        effective_ttl = COMPLETED_HOLD_SECONDS
                    self._tasks[session_id] = TaskStatus(
                        session_id=session_id,
                        state=canonical,
                        message=final_msg or meta.default_message,
                        title=title,
                        source=source,
                        updated_at=now,
                        ttl=effective_ttl,
                    )

            sig = (session_id, canonical, final_msg, title)
            if show_bubble and (final_msg or canonical in ("waiting", "error", "completed", "working", "thinking")):
                if sig != self._last_signature or canonical in ("waiting", "error", "completed"):
                    self._bubble_token += 1
            self._last_signature = sig
            return self._resolve_locked(now)

    def clear_session(self, session_id: str) -> ResolvedState:
        now = time.time()
        with self._lock:
            self._tasks.pop(session_id, None)
            if self._manual_override and self._manual_override.session_id == session_id:
                self._manual_override = None
            self._last_activity_at = now
            return self._resolve_locked(now)

    def clear_all(self) -> ResolvedState:
        now = time.time()
        with self._lock:
            self._tasks.clear()
            self._manual_override = None
            self._last_activity_at = now
            self._bubble_token += 1
            return self._resolve_locked(now)

    def dismiss_current_alert(self) -> ResolvedState:
        """Dismiss sticky waiting/error/completed status when user acknowledges it."""
        now = time.time()
        with self._lock:
            self._last_activity_at = now
            self._force_awake_until = now + self._sleep_timeout
            if self._manual_override:
                self._manual_override = None
                return self._resolve_locked(now)
            resolved = self._resolve_locked(now)
            if resolved.state in ("waiting", "error", "completed") and resolved.active_session_id:
                self._tasks.pop(resolved.active_session_id, None)
            return self._resolve_locked(now)

    def wake_up(self) -> ResolvedState:
        now = time.time()
        with self._lock:
            self._last_activity_at = now
            self._force_awake_until = now + self._sleep_timeout
            return self._resolve_locked(now)

    def set_sleep_timeout(self, seconds: float) -> None:
        with self._lock:
            self._sleep_timeout = max(15.0, float(seconds))

    def resolve(self) -> ResolvedState:
        with self._lock:
            return self._resolve_locked(time.time())

    def _prune_locked(self, now: float) -> None:
        if self._manual_override is not None:
            if self._manual_override.ttl is not None and now - self._manual_override.updated_at >= self._manual_override.ttl:
                self._manual_override = None

        expired: List[str] = []
        for sid, task in self._tasks.items():
            age = now - task.updated_at
            if task.ttl is not None and age >= task.ttl:
                expired.append(sid)
            elif task.state in ("working", "thinking") and age >= WORKING_STALE_SECONDS:
                expired.append(sid)
            elif not STATES[task.state].sticky and age >= DEFAULT_SESSION_STALE_SECONDS:
                expired.append(sid)
        for sid in expired:
            self._tasks.pop(sid, None)

    def _resolve_locked(self, now: float) -> ResolvedState:
        self._prune_locked(now)

        if self._manual_override is not None:
            t = self._manual_override
            return ResolvedState(
                state=t.state,
                message=t.message,
                title=t.title,
                active_session_id=t.session_id,
                active_tasks=[t],
                bubble_token=self._bubble_token,
                source=t.source,
            )

        if self._tasks:
            ordered = sorted(
                self._tasks.values(),
                key=lambda t: (STATES[t.state].priority, t.updated_at),
                reverse=True,
            )
            top = ordered[0]
            return ResolvedState(
                state=top.state,
                message=top.message,
                title=top.title,
                active_session_id=top.session_id,
                active_tasks=ordered,
                bubble_token=self._bubble_token,
                source=top.source,
            )

        idle_age = now - self._last_activity_at
        if idle_age >= self._sleep_timeout and now >= self._force_awake_until:
            return ResolvedState(
                state="sleeping",
                message="",
                title="",
                active_session_id="",
                active_tasks=[],
                bubble_token=self._bubble_token,
                source="system",
            )

        return ResolvedState(
            state="idle",
            message="",
            title="",
            active_session_id="",
            active_tasks=[],
            bubble_token=self._bubble_token,
            source="system",
        )


def load_user_config() -> dict:
    ensure_runtime_dirs()
    defaults = {
        "x": None,
        "y": None,
        "scale": 1.0,
        "always_on_top": True,
        "show_bubbles": True,
        "lock_position": False,
        "sleep_timeout": SLEEP_TIMEOUT_SECONDS,
        "port": 47621,
    }
    if not USER_CONFIG_PATH.exists():
        return defaults
    try:
        loaded = json.loads(USER_CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            defaults.update(loaded)
    except Exception:
        pass
    return defaults


def save_user_config(config: dict) -> None:
    ensure_runtime_dirs()
    try:
        USER_CONFIG_PATH.write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
