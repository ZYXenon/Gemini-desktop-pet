"""Thread-safe store for pending command approvals and ask_question reminders."""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional


@dataclass
class ApprovalItem:
    id: str
    session_id: str
    title: str
    command: str
    summary: str = ""
    tool_call_id: str = ""
    created_at: float = field(default_factory=time.time)
    timeout_seconds: float = 60.0
    # "pending" | "allow" | "deny" | "ask" | "handed_off"
    status: str = "pending"
    resolved_at: Optional[float] = None

    @property
    def expires_at(self) -> float:
        return self.created_at + self.timeout_seconds

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "title": self.title,
            "command": self.command,
            "summary": self.summary,
            "tool_call_id": self.tool_call_id,
            "created_at": self.created_at,
            "timeout_seconds": self.timeout_seconds,
            "expires_at": self.expires_at,
            "status": self.status,
        }


@dataclass
class QuestionItem:
    session_id: str
    title: str
    question: str
    tool_call_id: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "title": self.title,
            "question": self.question,
            "tool_call_id": self.tool_call_id,
            "created_at": self.created_at,
        }


class ApprovalStore:
    """Manages interactive command approvals and ask_question prompt reminders."""

    def __init__(self, enabled: bool = True, trusted_sessions: Optional[Iterable[str]] = None) -> None:
        self._lock = threading.RLock()
        self._enabled = bool(enabled)
        self._approvals: Dict[str, ApprovalItem] = {}
        self._questions: Dict[str, QuestionItem] = {}
        self._trusted_sessions: List[str] = []
        if trusted_sessions:
            for sid in trusted_sessions:
                s = str(sid or "").strip()
                if s and s not in self._trusted_sessions:
                    self._trusted_sessions.append(s)
            self._trusted_sessions = self._trusted_sessions[-50:]

    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)

    def is_session_trusted(self, session_id: str) -> bool:
        s = str(session_id or "").strip()
        if not s:
            return False
        with self._lock:
            return s in self._trusted_sessions

    def trust_session(self, session_id: str) -> List[str]:
        """Mark a session as auto-allowed (Turbo) and allow any pending items for it."""
        s = str(session_id or "").strip()
        with self._lock:
            if s:
                if s in self._trusted_sessions:
                    self._trusted_sessions.remove(s)
                self._trusted_sessions.append(s)
                if len(self._trusted_sessions) > 50:
                    self._trusted_sessions = self._trusted_sessions[-50:]
                now = time.time()
                for it in self._approvals.values():
                    if it.session_id == s and it.status == "pending":
                        it.status = "allow"
                        it.resolved_at = now
            return list(self._trusted_sessions)

    def get_trusted_sessions(self) -> List[str]:
        with self._lock:
            return list(self._trusted_sessions)

    def clear_trusted_sessions(self) -> None:
        with self._lock:
            self._trusted_sessions.clear()

    def create_approval(
        self,
        session_id: str,
        title: str,
        command: str,
        summary: str = "",
        tool_call_id: str = "",
        timeout_seconds: float = 60.0,
    ) -> ApprovalItem:
        aid = uuid.uuid4().hex[:12]
        item = ApprovalItem(
            id=aid,
            session_id=session_id,
            title=title,
            command=command,
            summary=summary,
            tool_call_id=tool_call_id,
            timeout_seconds=max(5.0, float(timeout_seconds)),
        )
        with self._lock:
            self._prune_locked()
            self._approvals[aid] = item
        return item

    def get_approval(self, approval_id: str) -> Optional[ApprovalItem]:
        with self._lock:
            return self._approvals.get(approval_id)

    def resolve_approval(self, approval_id: str, decision: str) -> Optional[ApprovalItem]:
        """Set decision to 'allow', 'deny', 'ask', or 'trust_session'."""
        with self._lock:
            item = self._approvals.get(approval_id)
            if item is None:
                return None
            if decision == "trust_session":
                self.trust_session(item.session_id)
                item.status = "allow"
                item.resolved_at = time.time()
            elif decision == "ask":
                item.status = "handed_off"
                item.resolved_at = time.time()
            elif decision in ("allow", "deny"):
                item.status = decision
                item.resolved_at = time.time()
                # Remove shortly once hook reads it; keep minimal trace
            return item

    def mark_handed_off(self, approval_id: str) -> Optional[ApprovalItem]:
        """Called when the 60s wait times out so the card stays visible in the panel."""
        with self._lock:
            item = self._approvals.get(approval_id)
            if item is None:
                return None
            if item.status == "pending":
                item.status = "handed_off"
                item.resolved_at = time.time()
            return item

    def dismiss_approval(self, approval_id: str) -> None:
        with self._lock:
            self._approvals.pop(approval_id, None)

    def set_question(self, session_id: str, title: str, question: str, tool_call_id: str = "") -> QuestionItem:
        item = QuestionItem(
            session_id=session_id,
            title=title,
            question=question.strip(),
            tool_call_id=tool_call_id,
        )
        with self._lock:
            self._prune_locked()
            self._questions[session_id] = item
        return item

    def clear_question(self, session_id: str) -> None:
        with self._lock:
            self._questions.pop(session_id, None)

    def clear_for_tool_done(self, session_id: str, tool_name: str, tool_call_id: str = "") -> None:
        with self._lock:
            if tool_name == "ask_question":
                self._questions.pop(session_id, None)
            elif tool_name == "run_command":
                to_drop = [
                    aid
                    for aid, it in self._approvals.items()
                    if (tool_call_id and it.tool_call_id == tool_call_id)
                    or (not tool_call_id and it.session_id == session_id and it.status in ("handed_off", "allow", "deny"))
                ]
                for aid in to_drop:
                    self._approvals.pop(aid, None)

    def clear_session(self, session_id: str) -> None:
        with self._lock:
            self._questions.pop(session_id, None)
            for aid in [k for k, v in self._approvals.items() if v.session_id == session_id]:
                self._approvals.pop(aid, None)

    def get_active_pending_approval(self) -> Optional[ApprovalItem]:
        """Return the oldest approval currently awaiting an interactive click."""
        with self._lock:
            self._prune_locked()
            pend = [it for it in self._approvals.values() if it.status == "pending"]
            if not pend:
                return None
            pend.sort(key=lambda x: x.created_at)
            return pend[0]

    def get_sticky_approvals(self) -> List[ApprovalItem]:
        """Return approvals handed off to the Antigravity window (still waiting on user)."""
        with self._lock:
            self._prune_locked()
            items = [it for it in self._approvals.values() if it.status in ("pending", "handed_off")]
            items.sort(key=lambda x: x.created_at, reverse=True)
            return items

    def get_questions(self) -> List[QuestionItem]:
        with self._lock:
            self._prune_locked()
            items = list(self._questions.values())
            items.sort(key=lambda x: x.created_at, reverse=True)
            return items

    def clear_all_resolved(self) -> None:
        with self._lock:
            self._questions.clear()
            for aid in [k for k, v in self._approvals.items() if v.status != "pending"]:
                self._approvals.pop(aid, None)

    def _prune_locked(self) -> None:
        now = time.time()
        drop_a = []
        for aid, it in self._approvals.items():
            age = now - it.created_at
            if it.status in ("allow", "deny") and it.resolved_at and (now - it.resolved_at) > 15.0:
                drop_a.append(aid)
            elif it.status == "handed_off" and age > 900.0:
                drop_a.append(aid)
            elif it.status == "pending" and age > it.timeout_seconds + 15.0:
                it.status = "handed_off"
                it.resolved_at = now
        for aid in drop_a:
            self._approvals.pop(aid, None)

        for sid in [k for k, q in self._questions.items() if now - q.created_at > 900.0]:
            self._questions.pop(sid, None)
