"""Built-in optional plugin: Running (active tasks) & Todo (daily checklist + HH:MM reminders).

All user data is stored purely locally under `data/extensions/daily_focus/state.json`
(gitignored), so this plugin contains zero personal data.
Toggle on/off via right-click -> 「插件管理」 (default: enabled).
"""

from __future__ import annotations

PLUGIN_NAME = "Running & Todo"
PLUGIN_DESC = "记录多个正在做的事 (Running) 与每日待办 / 定时提醒 (Todo)"
DEFAULT_ENABLED = True

import importlib.util
import json
import random
import re
import sys
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QMimeData, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

TAB_ID = "daily_focus:main"
_TIME_RE = re.compile(r"^\s*([01]?\d|2[0-3])[:：]([0-5]\d)\s+(.+)$")
_MIME_TYPE = "application/x-gemi-rt-item"
_RUN_SCROLL_FIXED_H = 140   # Fixed viewport (~2.5 cards) so long items never stretch or shrink the panel
_TODO_SCROLL_FIXED_H = 82   # Fixed viewport (~1.5 cards) so long items never stretch or shrink the panel


def _load_history_ui_module():
    """Load sibling history_ui.py reliably even when plugin is imported via spec_from_file_location."""
    mod_name = "gemi_daily_focus_history_ui"
    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing
    target = Path(__file__).resolve().parent / "history_ui.py"
    spec = importlib.util.spec_from_file_location(mod_name, str(target))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {target}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


class _FocusState:
    def __init__(self, path: Path, history_path: Optional[Path] = None) -> None:
        self.path = path
        self.history_path = history_path or (path.parent / "history.json")
        self.running: List[dict] = []
        self.todos: List[dict] = []
        self.done: List[dict] = []
        self.ideas: List[dict] = []
        self.history: Dict[str, List[dict]] = {}
        self.last_date: str = date.today().isoformat()
        self.load()

    def load(self) -> None:
        if self.history_path.exists():
            try:
                hraw = json.loads(self.history_path.read_text(encoding="utf-8"))
                if isinstance(hraw, dict):
                    self.history = {
                        str(k): [it for it in v if isinstance(it, dict)]
                        for k, v in hraw.items()
                        if isinstance(v, list)
                    }
            except Exception:
                self.history = {}

        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            running = raw.get("running")
            if isinstance(running, list):
                self.running = [r for r in running if isinstance(r, dict)]
            else:
                # Migrate legacy single focus_text field cleanly
                old_focus = str(raw.get("focus_text") or "").strip()
                if old_focus:
                    self.running = [
                        {
                            "id": uuid.uuid4().hex[:8],
                            "text": old_focus[:80],
                            "created_at": float(raw.get("focus_updated_at") or time.time()),
                        }
                    ]
            self.last_date = str(raw.get("last_date") or date.today().isoformat())
            done = raw.get("done")
            self.done = [d for d in done if isinstance(d, dict)] if isinstance(done, list) else []
            todos = raw.get("todos")
            loaded_todos = [t for t in todos if isinstance(t, dict)] if isinstance(todos, list) else []
            active_todos: List[dict] = []
            migrated = False
            for t in loaded_todos:
                if t.get("done"):
                    self.done.append(
                        {
                            "id": str(t.get("id") or uuid.uuid4().hex[:8]),
                            "text": str(t.get("text") or "")[:80],
                            "origin": "todo",
                            "done_date": self.last_date,
                            "due_hhmm": str(t.get("due_hhmm") or ""),
                        }
                    )
                    migrated = True
                else:
                    active_todos.append(t)
            self.todos = active_todos
            ideas = raw.get("ideas")
            self.ideas = [i for i in ideas if isinstance(i, dict)] if isinstance(ideas, list) else []
            if migrated:
                self.save()
        except Exception:
            pass
        self._auto_advance_if_empty_day()

    def _auto_advance_if_empty_day(self) -> bool:
        """Advance last_date silently only when Done is empty and it's past late-night hours (>= 05:00)."""
        today = date.today().isoformat()
        if self.last_date >= today:
            return False
        if not self.done and datetime.now().hour >= 5:
            self.todos = [t for t in self.todos if not t.get("done")]
            self.last_date = today
            self.save()
            return True
        return False

    def pending_new_day(self) -> bool:
        return date.today().isoformat() > self.last_date

    def save_history(self) -> None:
        try:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            self.history_path.write_text(
                json.dumps(self.history, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def archive_and_start_new_day(self, new_day: Optional[str] = None) -> tuple[str, int]:
        """Archive current Done list under `self.last_date` and advance active working day to `new_day`."""
        old_day = self.last_date
        target_new = str(new_day or date.today().isoformat())
        archived = 0
        if self.done:
            bucket = list(self.history.get(old_day) or [])
            seen_ids = {str(it.get("id") or "") for it in bucket if it.get("id")}
            for item in self.done:
                entry = dict(item)
                entry["done_date"] = old_day
                eid = str(entry.get("id") or "")
                if eid and eid in seen_ids:
                    continue
                if eid:
                    seen_ids.add(eid)
                bucket.append(entry)
                archived += 1
            self.history[old_day] = bucket
            self.save_history()
        self.done = []
        self.todos = [t for t in self.todos if not t.get("done")]
        self.last_date = target_new
        self.save()
        return old_day, archived

    def day_record_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {k: len(v) for k, v in self.history.items() if v}
        active_items = self.get_day_items(self.last_date)
        if active_items:
            counts[self.last_date] = len(active_items)
        return counts

    def get_day_items(self, iso: str) -> List[dict]:
        hist_items = list(self.history.get(iso) or [])
        if iso != self.last_date:
            return hist_items
        merged = list(self.done)
        seen = {str(it.get("id") or "") for it in merged if it.get("id")}
        for it in hist_items:
            iid = str(it.get("id") or "")
            if iid and iid in seen:
                continue
            merged.append(it)
        return merged

    def delete_day_item(self, iso: str, item_id: str) -> None:
        changed_state = False
        changed_hist = False
        if iso == self.last_date:
            new_done = [d for d in self.done if d.get("id") != item_id]
            if len(new_done) != len(self.done):
                self.done = new_done
                changed_state = True
        if iso in self.history:
            new_bucket = [d for d in self.history[iso] if d.get("id") != item_id]
            if len(new_bucket) != len(self.history[iso]):
                if new_bucket:
                    self.history[iso] = new_bucket
                else:
                    del self.history[iso]
                changed_hist = True
        if changed_state:
            self.save()
        if changed_hist:
            self.save_history()

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "running": self.running,
                "todos": self.todos,
                "done": self.done,
                "ideas": self.ideas,
                "last_date": self.last_date,
            }
            self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def add_running(self, raw_text: str) -> Optional[dict]:
        s = " ".join(str(raw_text or "").split())
        if not s:
            return None
        item = {
            "id": uuid.uuid4().hex[:8],
            "text": s[:80],
            "created_at": time.time(),
        }
        self.running.insert(0, item)
        self.save()
        return item

    def remove_running(self, item_id: str) -> None:
        self.running = [r for r in self.running if r.get("id") != item_id]
        self.save()

    def update_running(self, item_id: str, raw_text: str) -> bool:
        s = " ".join(str(raw_text or "").split())[:80]
        if not s:
            return False
        for r in self.running:
            if r.get("id") == item_id:
                if r.get("text") == s:
                    return False
                r["text"] = s
                self.save()
                return True
        return False

    def add_todo(self, raw_text: str, due_hhmm: str = "") -> Optional[dict]:
        s = " ".join(str(raw_text or "").split())
        if not s:
            return None
        resolved_due = self._normalize_hhmm(due_hhmm)
        m = _TIME_RE.match(s)
        if m:
            resolved_due = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
            s = m.group(3).strip()
        if not s:
            return None
        item = {
            "id": uuid.uuid4().hex[:8],
            "text": s[:80],
            "done": False,
            "due_hhmm": resolved_due,
            "reminded_date": "",
            "created_date": date.today().isoformat(),
        }
        self.todos.insert(0, item)
        self.save()
        return item

    @staticmethod
    def _normalize_hhmm(raw: str) -> str:
        s = str(raw or "").strip().replace("：", ":")
        m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", s)
        if not m:
            return ""
        return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"

    @staticmethod
    def _normalize_subtasks(raw) -> List[dict]:
        if not isinstance(raw, list):
            return []
        result: List[dict] = []
        for it in raw:
            if not isinstance(it, dict):
                continue
            txt = " ".join(str(it.get("text") or "").split())[:60]
            if not txt:
                continue
            result.append(
                {
                    "id": str(it.get("id") or uuid.uuid4().hex[:8]),
                    "text": txt,
                    "done": bool(it.get("done")),
                }
            )
        return result

    def add_subtask(self, todo_id: str, raw_text: str) -> Optional[dict]:
        s = " ".join(str(raw_text or "").split())[:60]
        if not s:
            return None
        for t in self.todos:
            if t.get("id") == todo_id:
                subs = self._normalize_subtasks(t.get("subtasks"))
                sub = {"id": uuid.uuid4().hex[:8], "text": s, "done": False}
                subs.append(sub)
                t["subtasks"] = subs
                self.save()
                return sub
        return None

    def toggle_subtask(self, todo_id: str, sub_id: str) -> Optional[bool]:
        for t in self.todos:
            if t.get("id") == todo_id:
                subs = self._normalize_subtasks(t.get("subtasks"))
                for sub in subs:
                    if sub["id"] == sub_id:
                        sub["done"] = not sub["done"]
                        t["subtasks"] = subs
                        self.save()
                        return sub["done"]
        return None

    def update_subtask(self, todo_id: str, sub_id: str, raw_text: str) -> bool:
        s = " ".join(str(raw_text or "").split())[:60]
        if not s:
            return False
        for t in self.todos:
            if t.get("id") == todo_id:
                subs = self._normalize_subtasks(t.get("subtasks"))
                for sub in subs:
                    if sub["id"] == sub_id:
                        if sub["text"] == s:
                            return False
                        sub["text"] = s
                        t["subtasks"] = subs
                        self.save()
                        return True
        return False

    def delete_subtask(self, todo_id: str, sub_id: str) -> bool:
        for t in self.todos:
            if t.get("id") == todo_id:
                subs = self._normalize_subtasks(t.get("subtasks"))
                kept = [sub for sub in subs if sub["id"] != sub_id]
                if len(kept) == len(subs):
                    return False
                if kept:
                    t["subtasks"] = kept
                else:
                    t.pop("subtasks", None)
                self.save()
                return True
        return False

    def set_todo_reminder(self, todo_id: str, due_hhmm: str) -> bool:
        normalized = self._normalize_hhmm(due_hhmm)
        for t in self.todos:
            if t.get("id") == todo_id:
                old_due = str(t.get("due_hhmm") or "")
                if old_due == normalized:
                    return False
                t["due_hhmm"] = normalized
                t["reminded_date"] = ""
                self.save()
                return True
        return False

    def toggle_todo(self, todo_id: str, done: bool) -> None:
        if done:
            self.complete_todo(todo_id)
        else:
            self.restore_done(todo_id)

    def complete_running(self, item_id: str) -> Optional[dict]:
        idx = next((i for i, r in enumerate(self.running) if r.get("id") == item_id), -1)
        if idx < 0:
            return None
        src = self.running.pop(idx)
        entry = {
            "id": str(src.get("id") or uuid.uuid4().hex[:8]),
            "text": str(src.get("text") or "")[:80],
            "origin": "running",
            "done_date": self.last_date,
            "due_hhmm": str(src.get("due_hhmm") or ""),
        }
        subs = self._normalize_subtasks(src.get("subtasks"))
        if subs:
            entry["subtasks"] = subs
        self.done.insert(0, entry)
        self.save()
        return entry

    def complete_todo(self, todo_id: str) -> Optional[dict]:
        idx = next((i for i, t in enumerate(self.todos) if t.get("id") == todo_id), -1)
        if idx < 0:
            return None
        src = self.todos.pop(idx)
        entry = {
            "id": str(src.get("id") or uuid.uuid4().hex[:8]),
            "text": str(src.get("text") or "")[:80],
            "origin": "todo",
            "done_date": self.last_date,
            "due_hhmm": str(src.get("due_hhmm") or ""),
        }
        subs = self._normalize_subtasks(src.get("subtasks"))
        if subs:
            entry["subtasks"] = subs
        self.done.insert(0, entry)
        self.save()
        return entry

    def restore_done(self, item_id: str) -> Optional[str]:
        idx = next((i for i, d in enumerate(self.done) if d.get("id") == item_id), -1)
        if idx < 0:
            return None
        src = self.done.pop(idx)
        origin = str(src.get("origin") or "todo")
        subs = self._normalize_subtasks(src.get("subtasks"))
        if origin == "running":
            item = {
                "id": str(src.get("id") or uuid.uuid4().hex[:8]),
                "text": str(src.get("text") or "")[:80],
                "created_at": time.time(),
            }
            if src.get("due_hhmm"):
                item["due_hhmm"] = str(src.get("due_hhmm"))
            if subs:
                item["subtasks"] = subs
            self.running.insert(0, item)
            self.save()
            return "running"
        item = {
            "id": str(src.get("id") or uuid.uuid4().hex[:8]),
            "text": str(src.get("text") or "")[:80],
            "done": False,
            "due_hhmm": str(src.get("due_hhmm") or ""),
            "reminded_date": "",
            "created_date": date.today().isoformat(),
        }
        if subs:
            item["subtasks"] = subs
        self.todos.insert(0, item)
        self.save()
        return "todo"

    def delete_done(self, item_id: str) -> None:
        self.done = [d for d in self.done if d.get("id") != item_id]
        self.save()

    def clear_done(self) -> None:
        if not self.done:
            return
        self.done = []
        self.save()

    def delete_todo(self, todo_id: str) -> None:
        self.todos = [t for t in self.todos if t.get("id") != todo_id]
        self.save()

    def update_todo(self, todo_id: str, raw_text: str) -> bool:
        s = " ".join(str(raw_text or "").split())
        if not s:
            return False
        due_hhmm = ""
        m = _TIME_RE.match(s)
        if m:
            due_hhmm = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
            s = m.group(3).strip()
        if not s:
            return False
        s = s[:80]
        for t in self.todos:
            if t.get("id") == todo_id:
                old_due = str(t.get("due_hhmm") or "")
                if t.get("text") == s and old_due == due_hhmm:
                    return False
                t["text"] = s
                t["due_hhmm"] = due_hhmm
                if old_due != due_hhmm:
                    t["reminded_date"] = ""
                self.save()
                return True
        return False

    def ordered_todos(self) -> List[dict]:
        return [t for t in self.todos if not t.get("done")] + [t for t in self.todos if t.get("done")]

    def add_idea(self, raw_text: str) -> Optional[dict]:
        s = " ".join(str(raw_text or "").split())
        if not s:
            return None
        item = {
            "id": uuid.uuid4().hex[:8],
            "text": s[:100],
            "created_date": date.today().isoformat(),
        }
        self.ideas.insert(0, item)
        self.save()
        return item

    def remove_idea(self, idea_id: str) -> None:
        self.ideas = [i for i in self.ideas if i.get("id") != idea_id]
        self.save()

    def update_idea(self, idea_id: str, raw_text: str) -> bool:
        s = " ".join(str(raw_text or "").split())[:100]
        if not s:
            return False
        for it in self.ideas:
            if it.get("id") == idea_id:
                if it.get("text") == s:
                    return False
                it["text"] = s
                self.save()
                return True
        return False

    def pick_random_idea(self, exclude_id: str = "") -> Optional[dict]:
        if not self.ideas:
            return None
        pool = [i for i in self.ideas if i.get("id") != exclude_id] or self.ideas
        return random.choice(pool)

    def move_item(self, src_kind: str, item_id: str, dst_kind: str, dst_index: int) -> bool:
        """Reorder within Running/Todo or convert seamlessly across Running, Todo, and Ideas."""
        valid = ("running", "todo", "ideas")
        if src_kind not in valid or dst_kind not in valid:
            return False

        if src_kind == "running":
            src_idx = next((i for i, it in enumerate(self.running) if it.get("id") == item_id), -1)
            if src_idx < 0:
                return False
            src_item = self.running.pop(src_idx)
        elif src_kind == "todo":
            ordered = self.ordered_todos()
            src_idx = next((i for i, it in enumerate(ordered) if it.get("id") == item_id), -1)
            if src_idx < 0:
                return False
            src_item = ordered.pop(src_idx)
            self.todos = ordered
        else:
            src_idx = next((i for i, it in enumerate(self.ideas) if it.get("id") == item_id), -1)
            if src_idx < 0:
                return False
            src_item = self.ideas.pop(src_idx)

        if dst_kind == "running":
            if src_kind == "running":
                new_item = src_item
                if dst_index > src_idx:
                    dst_index -= 1
            else:
                new_item = {
                    "id": str(src_item.get("id") or uuid.uuid4().hex[:8]),
                    "text": str(src_item.get("text") or "")[:80],
                    "created_at": time.time(),
                }
                if src_item.get("due_hhmm"):
                    new_item["due_hhmm"] = str(src_item.get("due_hhmm"))
                subs = self._normalize_subtasks(src_item.get("subtasks"))
                if subs:
                    new_item["subtasks"] = subs
            dst_index = max(0, min(int(dst_index), len(self.running)))
            self.running.insert(dst_index, new_item)
        elif dst_kind == "ideas":
            if src_kind == "ideas":
                new_item = src_item
                if dst_index > src_idx:
                    dst_index -= 1
            else:
                new_item = {
                    "id": str(src_item.get("id") or uuid.uuid4().hex[:8]),
                    "text": str(src_item.get("text") or "")[:100],
                    "created_date": date.today().isoformat(),
                }
                if src_item.get("due_hhmm"):
                    new_item["due_hhmm"] = str(src_item.get("due_hhmm"))
                subs = self._normalize_subtasks(src_item.get("subtasks"))
                if subs:
                    new_item["subtasks"] = subs
            dst_index = max(0, min(int(dst_index), len(self.ideas)))
            self.ideas.insert(dst_index, new_item)
        else:
            ordered = self.ordered_todos()
            if src_kind == "todo":
                new_item = src_item
                if dst_index > src_idx:
                    dst_index -= 1
                unchecked_cnt = sum(1 for t in ordered if not t.get("done"))
                if new_item.get("done"):
                    if dst_index < unchecked_cnt:
                        new_item["done"] = False
                else:
                    dst_index = min(dst_index, unchecked_cnt)
            else:
                new_item = {
                    "id": str(src_item.get("id") or uuid.uuid4().hex[:8]),
                    "text": str(src_item.get("text") or "")[:80],
                    "done": False,
                    "due_hhmm": str(src_item.get("due_hhmm") or ""),
                    "reminded_date": "",
                    "created_date": date.today().isoformat(),
                }
                subs = self._normalize_subtasks(src_item.get("subtasks"))
                if subs:
                    new_item["subtasks"] = subs
                unchecked_cnt = sum(1 for t in ordered if not t.get("done"))
                dst_index = min(dst_index, unchecked_cnt)
            dst_index = max(0, min(int(dst_index), len(ordered)))
            ordered.insert(dst_index, new_item)
            self.todos = [t for t in ordered if not t.get("done")] + [t for t in ordered if t.get("done")]

        self.save()
        return True

    def due_reminders(self) -> List[dict]:
        self._auto_advance_if_empty_day()
        now = datetime.now()
        today = now.date().isoformat()
        now_hm = now.strftime("%H:%M")
        due: List[dict] = []
        changed = False
        for t in self.todos:
            if t.get("done"):
                continue
            hhmm = str(t.get("due_hhmm") or "")
            if not hhmm or t.get("reminded_date") == today:
                continue
            if hhmm <= now_hm:
                t["reminded_date"] = today
                due.append(t)
                changed = True
        if changed:
            self.save()
        return due


class _RunningBadge(QFrame):
    """Compact 1-line Running summary on Gemi's Overview tab (hidden when empty)."""

    clicked = Signal()

    def __init__(self) -> None:
        super().__init__(None)
        self.setObjectName("runningBadge")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击切换到「Running & Todo」查看或管理")
        self.setStyleSheet(
            "QFrame#runningBadge { background: rgba(49, 46, 129, 135);"
            "border: 1px solid rgba(129, 140, 248, 135); border-radius: 8px; }"
            "QFrame#runningBadge:hover { background: rgba(67, 56, 202, 190); }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)
        self._lbl = QLabel("")
        self._lbl.setWordWrap(True)
        self._lbl.setStyleSheet("color: #E0E7FF; font-size: 11px; background: transparent; border: none;")
        self._lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._lbl)
        self.hide()

    def set_running_items(self, items: List[dict]) -> None:
        if not items:
            self.hide()
            return
        first = str(items[0].get("text") or "").strip()
        if len(items) == 1:
            self._lbl.setText(f"▶ Running：{first}")
        else:
            short = first if len(first) <= 16 else first[:15] + "…"
            self._lbl.setText(f"▶ Running ({len(items)})：{short} 等")
        self.show()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _make_scroll_area(max_h: int) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setMaximumHeight(max_h)
    sa.setStyleSheet(
        "QScrollArea { background: transparent; border: none; }"
        "QScrollBar:vertical { width: 6px; background: rgba(15, 23, 42, 220); margin: 0px; border: none; border-radius: 3px; }"
        "QScrollBar::handle:vertical { background: rgba(203, 213, 225, 165); min-height: 22px; border-radius: 3px; }"
        "QScrollBar::handle:vertical:hover { background: rgba(226, 232, 240, 225); }"
        "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; border: none; background: none; }"
        "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
    )
    sa.viewport().setStyleSheet("background: transparent;")
    return sa


class _DragGrip(QWidget):
    """Subtle vector 6-dot drag handle (never shows missing-glyph boxes)."""

    def __init__(self, color_hex: str = "#64748B", parent=None) -> None:
        super().__init__(parent)
        self._color = QColor(color_hex)
        self.setFixedSize(10, 14)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        for cx in (2.5, 7.5):
            for cy in (2.5, 7.0, 11.5):
                p.drawEllipse(QRectF(cx - 1.1, cy - 1.1, 2.2, 2.2))


class _Chevron(QWidget):
    """Crisp vector chevron for collapsible section headers."""

    def __init__(self, expanded: bool = False, color_hex: str = "#94A3B8", parent=None) -> None:
        super().__init__(parent)
        self._expanded = expanded
        self._color = QColor(color_hex)
        self.setFixedSize(10, 10)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_expanded(self, expanded: bool) -> None:
        if self._expanded != expanded:
            self._expanded = expanded
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtGui import QPen, QPolygonF
        from PySide6.QtCore import QPointF

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(self._color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        if self._expanded:
            p.drawPolyline(QPolygonF([QPointF(2.0, 3.5), QPointF(5.0, 6.8), QPointF(8.0, 3.5)]))
        else:
            p.drawPolyline(QPolygonF([QPointF(3.5, 2.0), QPointF(6.8, 5.0), QPointF(3.5, 8.0)]))


class _RoundCheck(QWidget):
    """Crisp vector rounded checkbox with a real white checkmark when checked."""

    clicked = Signal()

    def __init__(
        self,
        checked: bool = False,
        accent_hex: str = "#10B981",
        border_hex: str = "#94A3B8",
        size: int = 15,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._checked = checked
        self._accent = QColor(accent_hex)
        self._border = QColor(border_hex)
        self._hover = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPen, QPolygonF

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        if self._checked:
            p.setBrush(self._accent)
            p.setPen(QPen(QColor("#E2E8F0") if self._hover else self._accent, 1.2))
            p.drawRoundedRect(rect, 3.8, 3.8)
            p.setPen(QPen(QColor("#FFFFFF"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            w, h = float(self.width()), float(self.height())
            p.drawPolyline(QPolygonF([QPointF(w * 0.25, h * 0.52), QPointF(w * 0.44, h * 0.71), QPointF(w * 0.76, h * 0.30)]))
        else:
            fill = QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 42) if self._hover else QColor(15, 23, 42, 230)
            p.setBrush(fill)
            p.setPen(QPen(self._accent if self._hover else self._border, 1.4))
            p.drawRoundedRect(rect, 3.8, 3.8)


class _InlineEditLine(QLineEdit):
    """Single-line inline editor that commits on Enter/blur and cancels cleanly on Esc."""

    committed = Signal(str)
    canceled = Signal()

    def __init__(self, text: str, border_hex: str = "#818CF8", parent=None) -> None:
        super().__init__(text, parent)
        self._done = False
        self.setFixedHeight(24)
        self.setStyleSheet(
            "QLineEdit { color: #FFFFFF; background: rgba(15, 23, 42, 245);"
            f"border: 1px solid {border_hex}; border-radius: 5px; padding: 1px 6px; font-size: 12px; }}"
        )
        self.returnPressed.connect(self._commit)
        QTimer.singleShot(0, self._focus_select)

    def _focus_select(self) -> None:
        self.setFocus()
        self.selectAll()

    def _commit(self) -> None:
        if self._done:
            return
        self._done = True
        self.committed.emit(self.text())

    def _cancel(self) -> None:
        if self._done:
            return
        self._done = True
        self.canceled.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self._commit()


class _DraggableRow(QFrame):
    """Draggable Running or Todo row that emits a MIME drag payload and supports double-click edit."""

    edit_requested = Signal()

    def __init__(self, kind: str, item_id: str, style_css: str, drag_enabled: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.item_id = item_id
        self._drag_enabled = drag_enabled
        self._press_pos: Optional[QPoint] = None
        self.setStyleSheet(style_css)
        self.setCursor(Qt.CursorShape.OpenHandCursor if drag_enabled else Qt.CursorShape.IBeamCursor)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_enabled:
            self._press_pos = None
            self.edit_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._drag_enabled and event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if (
            self._drag_enabled
            and self._press_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._press_pos).manhattanLength()
            >= QApplication.startDragDistance()
        ):
            self._press_pos = None
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData(_MIME_TYPE, json.dumps({"kind": self.kind, "id": self.item_id}).encode("utf-8"))
            drag.setMimeData(mime)
            pm = self.grab()
            if not pm.isNull():
                drag.setPixmap(pm)
                drag.setHotSpot(QPoint(min(24, pm.width() // 2), pm.height() // 2))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            drag.exec(Qt.DropAction.MoveAction)
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._press_pos = None
        super().mouseReleaseEvent(event)


class _DropZoneBox(QFrame):
    """Card container accepting drops anywhere for reordering or cross-list conversion."""

    dropped = Signal(str, str, str, int)  # (src_kind, item_id, dst_kind, dst_index)

    def __init__(self, obj_name: str, dst_kind: str, accent_hex: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName(obj_name)
        self.dst_kind = dst_kind
        self._obj_name = obj_name
        self._accent_hex = accent_hex
        self._list_widget: Optional[QWidget] = None
        self._list_layout: Optional[QVBoxLayout] = None
        self._indicator: Optional[QFrame] = None
        self.setAcceptDrops(True)
        self._set_highlight(False)

    def bind_list(self, list_widget: QWidget, list_layout: QVBoxLayout) -> None:
        self._list_widget = list_widget
        self._list_layout = list_layout

    def _set_highlight(self, active: bool) -> None:
        if active:
            self.setStyleSheet(
                f"QFrame#{self._obj_name} {{ background: rgba(30, 41, 59, 215); "
                f"border: 1.5px dashed {self._accent_hex}; border-radius: 9px; }}"
            )
        else:
            self.setStyleSheet(
                f"QFrame#{self._obj_name} {{ background: rgba(30, 41, 59, 185); "
                f"border: 1px solid transparent; border-radius: 9px; }}"
            )

    def _clear_indicator(self) -> None:
        if self._indicator is not None:
            self._indicator.setParent(None)
            self._indicator.deleteLater()
            self._indicator = None

    def _compute_drop_index(self, pos_in_box: QPoint) -> tuple[int, int]:
        if self._list_widget is None or self._list_layout is None:
            return 0, 0
        rows: List[_DraggableRow] = []
        for i in range(self._list_layout.count()):
            w = self._list_layout.itemAt(i).widget()
            if isinstance(w, _DraggableRow):
                rows.append(w)
        if not rows:
            return 0, 0
        pos_in_list = self._list_widget.mapFrom(self, pos_in_box)
        y = pos_in_list.y()
        for idx, row in enumerate(rows):
            mid = row.y() + row.height() // 2
            if y < mid:
                return idx, idx
        return len(rows), len(rows)

    def _show_indicator(self, layout_idx: int) -> None:
        if self._list_layout is None:
            return
        self._clear_indicator()
        bar = QFrame(self._list_widget)
        bar.setFixedHeight(2)
        bar.setStyleSheet(f"background: {self._accent_hex}; border: none; border-radius: 1px;")
        # Insert relative to DraggableRow positions (skipping non-row widgets carefully)
        insert_pos = 0
        seen_rows = 0
        for i in range(self._list_layout.count()):
            w = self._list_layout.itemAt(i).widget()
            if isinstance(w, _DraggableRow):
                if seen_rows == layout_idx:
                    insert_pos = i
                    break
                seen_rows += 1
            insert_pos = i + 1
        # Keep above trailing stretch item
        if insert_pos >= self._list_layout.count():
            insert_pos = max(0, self._list_layout.count() - 1)
        self._list_layout.insertWidget(insert_pos, bar)
        self._indicator = bar

    @staticmethod
    def _parse_mime(mime) -> Optional[tuple[str, str]]:
        if not mime.hasFormat(_MIME_TYPE):
            return None
        try:
            data = json.loads(bytes(mime.data(_MIME_TYPE)).decode("utf-8"))
            kind = str(data.get("kind") or "")
            iid = str(data.get("id") or "")
            if kind in ("running", "todo") and iid:
                return kind, iid
        except Exception:
            return None
        return None

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._parse_mime(event.mimeData()) is not None:
            event.acceptProposedAction()
            self._set_highlight(True)
            _, lay_idx = self._compute_drop_index(event.position().toPoint())
            self._show_indicator(lay_idx)
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._parse_mime(event.mimeData()) is not None:
            event.acceptProposedAction()
            _, lay_idx = self._compute_drop_index(event.position().toPoint())
            self._show_indicator(lay_idx)
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_highlight(False)
        self._clear_indicator()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._set_highlight(False)
        self._clear_indicator()
        parsed = self._parse_mime(event.mimeData())
        if parsed is None:
            event.ignore()
            return
        src_kind, item_id = parsed
        dst_idx, _ = self._compute_drop_index(event.position().toPoint())
        event.acceptProposedAction()
        self.dropped.emit(src_kind, item_id, self.dst_kind, dst_idx)


class _IdeaJarBar(QFrame):
    """Subtle low-key corner piggy-bank bar at bottom of Running & Todo (accepts drops!)."""

    open_clicked = Signal()
    roll_clicked = Signal()
    dropped = Signal(str, str)  # (src_kind, item_id)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ideaJarBar")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(32)
        self.setToolTip("点击打开 Ideas 存钱罐；也可以把 Running / Todo 卡片直接拖进来暂存")
        self._count = 0

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 6, 0)
        lay.setSpacing(6)

        self._label = QLabel("✦ Ideas 存钱罐")
        self._label.setStyleSheet("color: #FCD34D; font-size: 11px; font-weight: 600; background: transparent; border: none;")
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._label)

        self._count_lbl = QLabel("0")
        self._count_lbl.setFixedHeight(18)
        self._count_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._count_lbl.setStyleSheet(
            "color: #FDE68A; background: rgba(180, 83, 9, 115);"
            "border-radius: 6px; padding: 0px 6px; font-size: 10px; font-weight: 600;"
        )
        self._count_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._count_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch()

        roll_btn = QPushButton("抽一条")
        roll_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        roll_btn.setFixedHeight(20)
        roll_btn.setToolTip("随机捞一个存着的想法")
        roll_btn.setStyleSheet(
            "QPushButton { color: #FDE68A; background: rgba(180, 83, 9, 105);"
            "border: 1px solid rgba(251, 191, 36, 95); border-radius: 5px;"
            "padding: 0 7px; font-size: 10px; }"
            "QPushButton:hover { color: #FFFBEB; background: rgba(217, 119, 6, 180); }"
        )
        roll_btn.clicked.connect(self.roll_clicked.emit)
        lay.addWidget(roll_btn)

        self._set_drag_hover(False)

    def set_count(self, n: int) -> None:
        self._count = int(n)
        self._count_lbl.setText(str(self._count))

    def _set_drag_hover(self, active: bool) -> None:
        if active:
            self._label.setText("✦ 松手存入 Ideas 存钱罐")
            self.setStyleSheet(
                "QFrame#ideaJarBar { background: rgba(120, 53, 15, 165);"
                "border: 1.5px dashed #FBBF24; border-radius: 8px; }"
            )
        else:
            self._label.setText("✦ Ideas 存钱罐")
            self.setStyleSheet(
                "QFrame#ideaJarBar { background: rgba(30, 41, 59, 150);"
                "border: 1px solid rgba(251, 191, 36, 65); border-radius: 8px; }"
                "QFrame#ideaJarBar:hover { background: rgba(45, 38, 28, 210); border-color: rgba(251, 191, 36, 130); }"
            )

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        parsed = _DropZoneBox._parse_mime(event.mimeData())
        if parsed is not None and parsed[0] in ("running", "todo"):
            event.acceptProposedAction()
            self._set_drag_hover(True)
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drag_hover(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._set_drag_hover(False)
        parsed = _DropZoneBox._parse_mime(event.mimeData())
        if parsed is None or parsed[0] not in ("running", "todo"):
            event.ignore()
            return
        event.acceptProposedAction()
        self.dropped.emit(parsed[0], parsed[1])


class _IdeasWindow(QWidget):
    """Compact frameless floating piggy-bank popup for zero-pressure someday ideas."""

    promoted = Signal()  # emitted when an idea moves to Running or Todo or count changes

    def __init__(self, store: _FocusState, on_notify=None) -> None:
        super().__init__(None)
        self._store = store
        self._on_notify = on_notify
        self._picked_id = ""
        self._editing_idea_id = ""
        self._drag_offset: Optional[QPoint] = None
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(316)
        self.setStyleSheet(
            "QToolTip { color: #F8FAFC; background-color: #181C2E; "
            "border: 1px solid #D97706; border-radius: 6px; padding: 4px 8px; font-size: 11px; }"
        )
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel("✦ Ideas 存钱罐")
        title.setStyleSheet("color: #FCD34D; font-weight: 700; font-size: 13px; background: transparent;")
        head.addWidget(title)
        self._count_lbl = QLabel("0")
        self._count_lbl.setFixedHeight(18)
        self._count_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._count_lbl.setStyleSheet(
            "color: #FDE68A; background: rgba(180, 83, 9, 125);"
            "border-radius: 6px; padding: 0 6px; font-size: 10px; font-weight: 600;"
        )
        head.addWidget(self._count_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch()
        close_btn = QPushButton("×")
        close_btn.setFixedSize(22, 22)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 15px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        close_btn.clicked.connect(self.hide)
        head.addWidget(close_btn)
        root.addLayout(head)

        sub = QLabel("不着急、不提醒，闲着没事的时候来翻一翻～")
        sub.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        root.addWidget(sub)

        in_row = QHBoxLayout()
        in_row.setSpacing(6)
        self.idea_input = QLineEdit()
        self.idea_input.setPlaceholderText("丢进一个以后再说的想法…")
        self.idea_input.setFixedHeight(28)
        self.idea_input.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: rgba(15, 23, 42, 225);"
            "border: 1px solid rgba(251, 191, 36, 95); border-radius: 6px;"
            "padding: 2px 9px; font-size: 11px; }"
            "QLineEdit:focus { border-color: #FBBF24; }"
        )
        self.idea_input.returnPressed.connect(self._add_idea)
        in_row.addWidget(self.idea_input, 1)

        add_btn = QPushButton("+")
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setFixedSize(28, 28)
        add_btn.setStyleSheet(
            "QPushButton { color: #1E1B4B; background: #FBBF24; border: none;"
            "border-radius: 6px; font-size: 14px; font-weight: 700; }"
            "QPushButton:hover { background: #FCD34D; }"
        )
        add_btn.clicked.connect(self._add_idea)
        in_row.addWidget(add_btn)
        root.addLayout(in_row)

        # Random pick highlight box
        self._pick_box = QFrame()
        self._pick_box.setObjectName("pickBox")
        self._pick_box.setStyleSheet(
            "QFrame#pickBox { background: rgba(120, 53, 15, 130);"
            "border: 1px solid rgba(251, 191, 36, 175); border-radius: 8px; }"
        )
        p_lay = QVBoxLayout(self._pick_box)
        p_lay.setContentsMargins(10, 8, 10, 8)
        p_lay.setSpacing(6)
        self._pick_lbl = QLabel("")
        self._pick_lbl.setWordWrap(True)
        self._pick_lbl.setStyleSheet("color: #FEF3C7; font-size: 12px; font-weight: 600; background: transparent; border: none;")
        p_lay.addWidget(self._pick_lbl)
        p_btns = QHBoxLayout()
        p_btns.setSpacing(5)
        for text, bg, hover, fn in (
            ("→ Running", "#4F46E5", "#6366F1", lambda: self._promote(self._picked_id, "running")),
            ("→ Todo", "#059669", "#10B981", lambda: self._promote(self._picked_id, "todo")),
            ("换一个", "rgba(51,65,85,220)", "rgba(71,85,105,240)", self.pick_random),
        ):
            b = QPushButton(text)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(22)
            b.setStyleSheet(
                f"QPushButton {{ color: #FFFFFF; background: {bg}; border: none;"
                f"border-radius: 5px; padding: 0 8px; font-size: 10px; }}"
                f"QPushButton:hover {{ background: {hover}; }}"
            )
            b.clicked.connect(fn)
            p_btns.addWidget(b)
        p_btns.addStretch()
        p_lay.addLayout(p_btns)
        self._pick_box.hide()
        root.addWidget(self._pick_box)

        roll_row = QHBoxLayout()
        self._roll_btn = QPushButton("随机抽一条看看有啥可做")
        self._roll_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._roll_btn.setFixedHeight(26)
        self._roll_btn.setStyleSheet(
            "QPushButton { color: #FDE68A; background: rgba(180, 83, 9, 95);"
            "border: 1px solid rgba(251, 191, 36, 110); border-radius: 6px; font-size: 11px; }"
            "QPushButton:hover { color: #FFFBEB; background: rgba(217, 119, 6, 165); }"
        )
        self._roll_btn.clicked.connect(self.pick_random)
        roll_row.addWidget(self._roll_btn)
        root.addLayout(roll_row)

        self._scroll = _make_scroll_area(220)
        self._list_widget = QWidget()
        self._list_widget.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 2, 0)
        self._list_layout.setSpacing(5)
        self._scroll.setWidget(self._list_widget)
        root.addWidget(self._scroll)

    def _add_idea(self) -> None:
        txt = self.idea_input.text()
        if not txt.strip():
            return
        self._store.add_idea(txt)
        self.idea_input.clear()
        self.refresh()
        self.promoted.emit()

    def _promote(self, idea_id: str, dst_kind: str) -> None:
        if not idea_id:
            return
        if self._store.move_item("ideas", idea_id, dst_kind, 0):
            if idea_id == self._picked_id:
                self._picked_id = ""
                self._pick_box.hide()
            self.refresh()
            self.promoted.emit()

    def _delete_idea(self, idea_id: str) -> None:
        self._store.remove_idea(idea_id)
        if idea_id == self._picked_id:
            self._picked_id = ""
            self._pick_box.hide()
        self.refresh()
        self.promoted.emit()

    def pick_random(self, notify_bubble: bool = False) -> None:
        item = self._store.pick_random_idea(exclude_id=self._picked_id)
        if item is None:
            self._pick_box.hide()
            if notify_bubble and self._on_notify is not None:
                self._on_notify("idle", "Ideas 存钱罐", "罐子还是空的呢，先丢个想法进来吧～", 3.5)
            return
        self._picked_id = str(item.get("id") or "")
        text = str(item.get("text") or "")
        self._pick_lbl.setText(f"闲着没事？要不要试试：\n{text}")
        self._pick_box.show()
        self._relayout()
        if notify_bubble and self._on_notify is not None:
            self._on_notify("idle", "Ideas 存钱罐", f"捞到一个想法：{text}", 5.0)

    def refresh(self) -> None:
        while self._list_layout.count():
            ch = self._list_layout.takeAt(0)
            if ch.widget() is not None:
                ch.widget().deleteLater()

        ideas = self._store.ideas
        self._count_lbl.setText(str(len(ideas)))
        self._roll_btn.setEnabled(bool(ideas))

        if not ideas:
            empty = QLabel("存钱罐还是空的，有好点子随时丢进来～")
            empty.setWordWrap(True)
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 8px 2px; background: transparent;")
            self._list_layout.addWidget(empty)
            self._scroll.setFixedHeight(40)
            self._relayout()
            return

        for item in ideas:
            iid = str(item.get("id") or "")
            text = str(item.get("text") or "")
            created = str(item.get("created_date") or "")
            short_date = created[5:] if len(created) >= 10 else created
            is_editing = (iid == self._editing_idea_id)

            row = QFrame()
            row.setStyleSheet("QFrame { background: rgba(15, 23, 42, 185); border-radius: 7px; }")
            row.setToolTip("双击文字编辑")
            r_lay = QVBoxLayout(row)
            r_lay.setContentsMargins(9, 6, 7, 6)
            r_lay.setSpacing(4)

            if is_editing:
                ed = _InlineEditLine(text, border_hex="#FBBF24")

                def _save_idea(new_txt: str, _id: str = iid) -> None:
                    self._editing_idea_id = ""
                    if self._store.update_idea(_id, new_txt):
                        if self._picked_id == _id:
                            updated = next((x for x in self._store.ideas if x.get("id") == _id), None)
                            if updated is not None:
                                self._pick_lbl.setText(f"闲着没事？要不要试试：\n{updated.get('text', '')}")
                        self.promoted.emit()
                    QTimer.singleShot(0, self.refresh)

                def _cancel_idea() -> None:
                    self._editing_idea_id = ""
                    QTimer.singleShot(0, self.refresh)

                ed.committed.connect(_save_idea)
                ed.canceled.connect(_cancel_idea)
                r_lay.addWidget(ed)
            else:
                top = QLabel(text)
                top.setWordWrap(True)
                top.setCursor(Qt.CursorShape.IBeamCursor)
                top.setStyleSheet("color: #F1F5F9; font-size: 12px; background: transparent;")

                def _start_edit_idea(ev, _id: str = iid) -> None:
                    if ev.button() == Qt.MouseButton.LeftButton:
                        self._editing_idea_id = _id
                        self.refresh()

                top.mouseDoubleClickEvent = _start_edit_idea
                r_lay.addWidget(top)

            bot = QHBoxLayout()
            bot.setSpacing(5)
            d_lbl = QLabel(short_date)
            d_lbl.setStyleSheet("color: #64748B; font-size: 9px; background: transparent;")
            bot.addWidget(d_lbl)
            bot.addStretch()

            for label, tip, hover, fn in (
                ("→R", "移到 Running 开始做", "#6366F1", lambda _=False, _id=iid: self._promote(_id, "running")),
                ("→T", "移到 Todo 待办", "#10B981", lambda _=False, _id=iid: self._promote(_id, "todo")),
                ("×", "删除这个想法", "#F87171", lambda _=False, _id=iid: self._delete_idea(_id)),
            ):
                b = QPushButton(label)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setToolTip(tip)
                b.setFixedHeight(18)
                b.setStyleSheet(
                    "QPushButton { color: #94A3B8; background: rgba(30, 41, 59, 190);"
                    "border: none; border-radius: 4px; padding: 0 6px; font-size: 10px; }"
                    f"QPushButton:hover {{ color: #FFFFFF; background: {hover}; }}"
                )
                b.clicked.connect(fn)
                bot.addWidget(b)
            r_lay.addLayout(bot)
            self._list_layout.addWidget(row)

        self._list_layout.addStretch()
        est_h = min(220, max(54, len(ideas) * 58 + 6))
        self._scroll.setFixedHeight(est_h)
        self._relayout()

    def _relayout(self) -> None:
        self.layout().activate()
        self.resize(self.width(), self.sizeHint().height())

    def show_centered_on_cursor_screen(self) -> None:
        from PySide6.QtGui import QCursor

        self.refresh()
        cur = QCursor.pos()
        screen = QApplication.screenAt(cur) or QApplication.primaryScreen()
        wh = self.windowHandle()
        if wh is not None and screen is not None and wh.screen() is not screen:
            wh.setScreen(screen)
        x = cur.x() - self.width() // 2
        y = cur.y() - self.height() // 2
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 12, min(x, geo.right() - self.width() - 12))
            y = max(geo.top() + 12, min(y, geo.bottom() - self.height() - 12))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.idea_input.setFocus()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        p.setBrush(QColor(15, 20, 36, 244))
        p.setPen(QColor(245, 158, 11, 145))
        p.drawRoundedRect(rect, 14, 14)


class _AlarmIconBtn(QPushButton):
    """Crisp vector alarm-clock button (no emoji boxes); optionally shows HH:MM when armed."""

    def __init__(self, compact: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._compact = compact
        self._hhmm = ""
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_time("")

    def set_time(self, hhmm: str) -> None:
        self._hhmm = str(hhmm or "").strip()
        if self._compact:
            self.setFixedSize(20, 20)
            self.setToolTip(f"提醒时间 {self._hhmm} · 点击修改或关闭" if self._hhmm else "设置定时提醒")
        else:
            if self._hhmm:
                self.setFixedSize(58, 28)
                self.setToolTip(f"将在 {self._hhmm} 提醒 · 点击修改或关闭")
            else:
                self.setFixedSize(28, 28)
                self.setToolTip("可选：为新 Todo 设置定时提醒")
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPen

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        active = bool(self._hhmm)

        if not self._compact:
            rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            if active:
                bg = QColor(180, 83, 9, 200 if self._hover else 155)
                bd = QColor("#FBBF24")
            else:
                bg = QColor(30, 41, 59, 235 if self._hover else 200)
                bd = QColor("#FBBF24") if self._hover else QColor(148, 163, 184, 85)
            p.setBrush(bg)
            p.setPen(QPen(bd, 1.0))
            p.drawRoundedRect(rect, 6.0, 6.0)
        elif self._hover:
            p.setBrush(QColor(251, 191, 36, 36))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0, 0, w, h), 4.0, 4.0)

        stroke = QColor("#FDE68A" if active else ("#FCD34D" if self._hover else ("#64748B" if self._compact else "#94A3B8")))
        cx = 11.5 if (not self._compact and active) else w / 2.0
        cy = h / 2.0 + 0.5
        r = 4.6 if self._compact else 5.2

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(stroke, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        # Clock face
        p.drawEllipse(QPointF(cx, cy), r, r)
        # Top bell ears
        p.drawLine(QPointF(cx - r * 0.9, cy - r * 0.72), QPointF(cx - r * 0.35, cy - r * 1.15))
        p.drawLine(QPointF(cx + r * 0.9, cy - r * 0.72), QPointF(cx + r * 0.35, cy - r * 1.15))
        # Hands
        p.drawLine(QPointF(cx, cy), QPointF(cx, cy - r * 0.52))
        p.drawLine(QPointF(cx, cy), QPointF(cx + r * 0.42, cy + r * 0.16))

        if not self._compact and active:
            font = p.font()
            font.setPointSize(8)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor("#FEF3C7"))
            p.drawText(QRectF(20.0, 0.0, w - 23.0, h), Qt.AlignmentFlag.AlignCenter, self._hhmm)


class _ReminderPopover(QWidget):
    """Lightweight dark-glass HH:MM reminder picker popup (optional on/off)."""

    picked = Signal(str)  # "" to clear/disable, or "HH:MM"

    def __init__(self, initial_hhmm: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(214)

        now = datetime.now()
        if initial_hhmm and _FocusState._normalize_hhmm(initial_hhmm):
            parts = _FocusState._normalize_hhmm(initial_hhmm).split(":")
            self._hour, self._minute = int(parts[0]), int(parts[1])
            self._has_existing = True
        else:
            # Default suggestion: now + 30 min rounded up to nearest 5 min
            seed = now + timedelta(minutes=30)
            rounded_min = ((seed.minute + 4) // 5) * 5
            if rounded_min >= 60:
                seed = seed + timedelta(hours=1)
                rounded_min = 0
            self._hour, self._minute = seed.hour, rounded_min
            self._has_existing = False

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(7)

        title = QLabel("定时提醒（可选）")
        title.setStyleSheet("color: #FCD34D; font-size: 11px; font-weight: 700; background: transparent;")
        root.addWidget(title)

        # Manual HH : MM stepper row (no QTimeEdit quirks)
        t_row = QHBoxLayout()
        t_row.setSpacing(5)
        t_row.addStretch()

        edit_css = (
            "QLineEdit { color: #FFFFFF; background: rgba(15, 23, 42, 235);"
            "border: 1px solid rgba(251, 191, 36, 110); border-radius: 6px;"
            "font-size: 13px; font-weight: 700; padding: 2px 4px; }"
            "QLineEdit:focus { border-color: #FBBF24; }"
        )
        step_css = (
            "QPushButton { color: #CBD5E1; background: rgba(30, 41, 59, 210);"
            "border: 1px solid rgba(148, 163, 184, 65); border-radius: 4px; font-size: 9px; padding: 0; }"
            "QPushButton:hover { color: #FFFFFF; background: rgba(180, 83, 9, 180); border-color: #FBBF24; }"
        )

        self._hh_edit = QLineEdit(f"{self._hour:02d}")
        self._hh_edit.setFixedSize(40, 28)
        self._hh_edit.setMaxLength(2)
        self._hh_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hh_edit.setStyleSheet(edit_css)
        self._hh_edit.textChanged.connect(lambda: self._sync_from_text())
        hh_col = QVBoxLayout()
        hh_col.setSpacing(2)
        h_up = QPushButton("▲")
        h_up.setFixedSize(40, 14)
        h_up.setCursor(Qt.CursorShape.PointingHandCursor)
        h_up.setStyleSheet(step_css)
        h_up.clicked.connect(lambda: self._bump_hour(-1))
        h_dn = QPushButton("▼")
        h_dn.setFixedSize(40, 14)
        h_dn.setCursor(Qt.CursorShape.PointingHandCursor)
        h_dn.setStyleSheet(step_css)
        h_dn.clicked.connect(lambda: self._bump_hour(1))
        hh_col.addWidget(h_up)
        hh_col.addWidget(self._hh_edit)
        hh_col.addWidget(h_dn)
        t_row.addLayout(hh_col)

        colon = QLabel(":")
        colon.setStyleSheet("color: #FDE68A; font-size: 16px; font-weight: 700; background: transparent;")
        t_row.addWidget(colon, 0, Qt.AlignmentFlag.AlignVCenter)

        self._mm_edit = QLineEdit(f"{self._minute:02d}")
        self._mm_edit.setFixedSize(40, 28)
        self._mm_edit.setMaxLength(2)
        self._mm_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._mm_edit.setStyleSheet(edit_css)
        self._mm_edit.textChanged.connect(lambda: self._sync_from_text())
        mm_col = QVBoxLayout()
        mm_col.setSpacing(2)
        m_up = QPushButton("▲")
        m_up.setFixedSize(40, 14)
        m_up.setCursor(Qt.CursorShape.PointingHandCursor)
        m_up.setStyleSheet(step_css)
        m_up.clicked.connect(lambda: self._bump_minute(-5))
        m_dn = QPushButton("▼")
        m_dn.setFixedSize(40, 14)
        m_dn.setCursor(Qt.CursorShape.PointingHandCursor)
        m_dn.setStyleSheet(step_css)
        m_dn.clicked.connect(lambda: self._bump_minute(5))
        mm_col.addWidget(m_up)
        mm_col.addWidget(self._mm_edit)
        mm_col.addWidget(m_dn)
        t_row.addLayout(mm_col)
        t_row.addStretch()
        root.addLayout(t_row)

        # Quick offset presets
        p_row = QHBoxLayout()
        p_row.setSpacing(4)
        preset_css = (
            "QPushButton { color: #CBD5E1; background: rgba(30, 41, 59, 195);"
            "border: 1px solid rgba(148, 163, 184, 55); border-radius: 5px;"
            "font-size: 10px; padding: 2px 4px; }"
            "QPushButton:hover { color: #FEF3C7; background: rgba(180, 83, 9, 175); border-color: #FBBF24; }"
        )
        for lbl, mins in (("+15m", 15), ("+30m", 30), ("+1h", 60), ("+2h", 120)):
            b = QPushButton(lbl)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(22)
            b.setStyleSheet(preset_css)
            b.clicked.connect(lambda _=False, dm=mins: self._apply_offset(dm))
            p_row.addWidget(b, 1)
        root.addLayout(p_row)

        # Action row
        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        clear_btn = QPushButton("清除提醒" if self._has_existing else "不提醒")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.setFixedHeight(24)
        clear_btn.setStyleSheet(
            "QPushButton { color: #CBD5E1; background: rgba(51, 65, 85, 195);"
            "border: none; border-radius: 5px; font-size: 10px; padding: 0 8px; }"
            "QPushButton:hover { color: #FFFFFF; background: rgba(71, 85, 105, 235); }"
        )
        clear_btn.clicked.connect(self._clear)
        act_row.addWidget(clear_btn, 1)

        ok_btn = QPushButton("确定")
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ok_btn.setFixedHeight(24)
        ok_btn.setStyleSheet(
            "QPushButton { color: #1E1B4B; background: #FBBF24;"
            "border: none; border-radius: 5px; font-size: 10px; font-weight: 700; padding: 0 10px; }"
            "QPushButton:hover { background: #FCD34D; }"
        )
        ok_btn.clicked.connect(self._confirm)
        act_row.addWidget(ok_btn, 1)
        root.addLayout(act_row)

    def _sync_from_text(self) -> None:
        ht = self._hh_edit.text().strip()
        mt = self._mm_edit.text().strip()
        if ht.isdigit():
            self._hour = max(0, min(23, int(ht)))
        if mt.isdigit():
            self._minute = max(0, min(59, int(mt)))

    def _refresh_fields(self) -> None:
        self._hh_edit.blockSignals(True)
        self._mm_edit.blockSignals(True)
        self._hh_edit.setText(f"{self._hour:02d}")
        self._mm_edit.setText(f"{self._minute:02d}")
        self._hh_edit.blockSignals(False)
        self._mm_edit.blockSignals(False)

    def _bump_hour(self, delta: int) -> None:
        self._hour = (self._hour + delta) % 24
        self._refresh_fields()

    def _bump_minute(self, delta: int) -> None:
        total = (self._hour * 60 + self._minute + delta) % (24 * 60)
        self._hour, self._minute = divmod(total, 60)
        self._refresh_fields()

    def _apply_offset(self, minutes: int) -> None:
        dt = datetime.now() + timedelta(minutes=minutes)
        self._hour, self._minute = dt.hour, dt.minute
        self._refresh_fields()

    def _clear(self) -> None:
        self.picked.emit("")
        self.close()

    def _confirm(self) -> None:
        self._sync_from_text()
        self.picked.emit(f"{self._hour:02d}:{self._minute:02d}")
        self.close()

    def show_near(self, anchor: QWidget) -> None:
        self.adjustSize()
        pos = anchor.mapToGlobal(QPoint(anchor.width() - self.width(), anchor.height() + 4))
        screen = QApplication.screenAt(anchor.mapToGlobal(QPoint(0, 0))) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 6, min(pos.x(), geo.right() - self.width() - 6))
            y = pos.y()
            if y + self.height() > geo.bottom() - 6:
                y = anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 4
            y = max(geo.top() + 6, y)
            pos = QPoint(x, y)
        self.move(pos)
        self.show()
        self.raise_()
        self._hh_edit.setFocus()
        self._hh_edit.selectAll()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        p.setBrush(QColor(24, 28, 46, 248))
        p.setPen(QColor(251, 191, 36, 150))
        p.drawRoundedRect(rect, 10, 10)


class _SubtaskIconBtn(QPushButton):
    """Compact vector icon button for adding/expanding Todo subtasks (no missing glyphs)."""

    def __init__(self, has_items: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._has_items = has_items
        self._hover = False
        self.setFixedSize(18, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("添加子步骤" if not has_items else "展开并添加子步骤")

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPen

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._hover:
            p.setBrush(QColor(52, 211, 153, 38))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 4.0, 4.0)
        col = QColor("#6EE7B7" if self._hover else ("#34D399" if self._has_items else "#64748B"))
        p.setPen(QPen(col, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        # Subtle indented list lines + plus sign
        p.drawLine(QPointF(3.5, 6.5), QPointF(11.5, 6.5))
        p.drawLine(QPointF(5.5, 10.5), QPointF(10.0, 10.5))
        p.drawLine(QPointF(5.5, 14.5), QPointF(9.0, 14.5))
        p.drawLine(QPointF(12.8, 12.8), QPointF(12.8, 16.4))
        p.drawLine(QPointF(11.0, 14.6), QPointF(14.6, 14.6))


class _SubtaskAddLine(QLineEdit):
    """Inline subtask entry: Enter submits and stays open; Esc/empty blur closes."""

    submitted = Signal(str)
    closed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._closed = False
        self.setPlaceholderText("输入子步骤，回车添加（Esc 收起）")
        self.setFixedHeight(22)
        self.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: rgba(15, 23, 42, 235);"
            "border: 1px solid rgba(52, 211, 153, 125); border-radius: 5px;"
            "padding: 1px 6px; font-size: 11px; }"
            "QLineEdit:focus { border-color: #34D399; }"
        )
        self.returnPressed.connect(self._on_return)
        QTimer.singleShot(0, self.setFocus)

    def _on_return(self) -> None:
        txt = self.text().strip()
        if not txt:
            self._close_once()
            return
        self._closed = True
        self.submitted.emit(txt)

    def _close_once(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.closed.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._close_once()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        super().mousePressEvent(event)
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        super().mouseDoubleClickEvent(event)
        event.accept()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        if not self._closed:
            txt = self.text().strip()
            if txt:
                self._closed = True
                self.submitted.emit(txt)
            else:
                self._close_once()


class _SubtaskRow(QFrame):
    """Sub-step row that isolates double-click editing and presses from its parent Todo card."""

    edit_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setStyleSheet("QFrame { background: rgba(30, 41, 59, 130); border: none; border-radius: 5px; }")
        self.setToolTip("双击编辑子步骤")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_requested.emit()
            event.accept()
            return
        event.accept()


class _RunningTodoPanel(QWidget):
    """Running (multiple active items) + Todo (daily checklist) panel inside ControlPopover."""

    def __init__(
        self,
        ctx,
        store: _FocusState,
        badge: _RunningBadge,
        on_open_ideas=None,
        on_roll_ideas=None,
        on_done_changed=None,
    ) -> None:
        super().__init__(None)
        self._ctx = ctx
        self._store = store
        self._badge = badge
        self._on_open_ideas = on_open_ideas
        self._on_roll_ideas = on_roll_ideas
        self._on_done_changed = on_done_changed
        self._editing_running_id = ""
        self._editing_todo_id = ""
        self._expanded_todo_ids: set[str] = set()
        self._adding_subtask_todo_id = ""
        self._editing_subtask: tuple[str, str] = ("", "")
        self._scroll_to_todo_id = ""
        self._pending_todo_due = ""
        self._reminder_popup: Optional[_ReminderPopover] = None
        self._done_expanded = False
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 0)
        root.setSpacing(8)

        # --- Card 1: Running ---
        run_box = _DropZoneBox("runBox", "running", "#818CF8")
        run_box.dropped.connect(self._on_item_dropped)
        r_lay = QVBoxLayout(run_box)
        r_lay.setContentsMargins(10, 9, 10, 9)
        r_lay.setSpacing(6)
        r_lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        r_head = QHBoxLayout()
        r_title = QLabel("▶ Running")
        r_title.setStyleSheet("color: #A5B4FC; font-size: 12px; font-weight: 700; background: transparent; border: none;")
        r_head.addWidget(r_title)
        r_head.addStretch()
        self._run_count_lbl = QLabel("0")
        self._run_count_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent; border: none;")
        r_head.addWidget(self._run_count_lbl)
        r_lay.addLayout(r_head)

        r_input_row = QHBoxLayout()
        r_input_row.setSpacing(6)
        self.running_input = QLineEdit()
        self.running_input.setPlaceholderText("输入正在做的事，回车新建…")
        self.running_input.setFixedHeight(28)
        self.running_input.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: rgba(15, 23, 42, 225);"
            "border: 1px solid rgba(148, 163, 184, 75); border-radius: 6px;"
            "padding: 2px 9px; font-size: 11px; }"
            "QLineEdit:focus { border-color: #818CF8; }"
        )
        self.running_input.returnPressed.connect(self._add_running)
        r_input_row.addWidget(self.running_input, 1)

        add_run_btn = QPushButton("+")
        add_run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_run_btn.setFixedSize(28, 28)
        add_run_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #4F46E5; border: none;"
            "border-radius: 6px; font-size: 14px; font-weight: 700; }"
            "QPushButton:hover { background: #6366F1; }"
        )
        add_run_btn.clicked.connect(self._add_running)
        r_input_row.addWidget(add_run_btn)
        r_lay.addLayout(r_input_row)

        self._run_scroll = _make_scroll_area(_RUN_SCROLL_FIXED_H)
        self._run_scroll.setFixedHeight(_RUN_SCROLL_FIXED_H)
        self._run_list_widget = QWidget()
        self._run_list_widget.setStyleSheet("background: transparent;")
        self._run_list_layout = QVBoxLayout(self._run_list_widget)
        self._run_list_layout.setContentsMargins(0, 0, 2, 0)
        self._run_list_layout.setSpacing(5)
        self._run_scroll.setWidget(self._run_list_widget)
        run_box.bind_list(self._run_list_widget, self._run_list_layout)
        r_lay.addWidget(self._run_scroll)

        self._ai_status_lbl = QLabel("")
        self._ai_status_lbl.setWordWrap(True)
        self._ai_status_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent; border: none;")
        r_lay.addWidget(self._ai_status_lbl)
        root.addWidget(run_box)

        # --- Card 2: Todo ---
        todo_box = _DropZoneBox("todoBox", "todo", "#34D399")
        todo_box.dropped.connect(self._on_item_dropped)
        t_lay = QVBoxLayout(todo_box)
        t_lay.setContentsMargins(10, 9, 10, 9)
        t_lay.setSpacing(6)
        t_lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        t_head = QHBoxLayout()
        t_title = QLabel("✓ Todo")
        t_title.setStyleSheet("color: #6EE7B7; font-size: 12px; font-weight: 700; background: transparent; border: none;")
        t_head.addWidget(t_title)
        t_head.addStretch()
        self._todo_count_lbl = QLabel("0")
        self._todo_count_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent; border: none;")
        t_head.addWidget(self._todo_count_lbl)
        t_lay.addLayout(t_head)

        t_input_row = QHBoxLayout()
        t_input_row.setSpacing(6)
        self.todo_input = QLineEdit()
        self.todo_input.setPlaceholderText("添加 Todo，回车新建")
        self.todo_input.setFixedHeight(28)
        self.todo_input.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: rgba(15, 23, 42, 225);"
            "border: 1px solid rgba(148, 163, 184, 75); border-radius: 6px;"
            "padding: 2px 9px; font-size: 11px; }"
            "QLineEdit:focus { border-color: #34D399; }"
        )
        self.todo_input.returnPressed.connect(self._add_todo)
        t_input_row.addWidget(self.todo_input, 1)

        self._todo_alarm_btn = _AlarmIconBtn(compact=False)
        self._todo_alarm_btn.clicked.connect(self._open_new_todo_reminder_picker)
        t_input_row.addWidget(self._todo_alarm_btn)

        add_todo_btn = QPushButton("+")
        add_todo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_todo_btn.setFixedSize(28, 28)
        add_todo_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #059669; border: none;"
            "border-radius: 6px; font-size: 14px; font-weight: 700; }"
            "QPushButton:hover { background: #10B981; }"
        )
        add_todo_btn.clicked.connect(self._add_todo)
        t_input_row.addWidget(add_todo_btn)
        t_lay.addLayout(t_input_row)

        self._todo_scroll = _make_scroll_area(_TODO_SCROLL_FIXED_H)
        self._todo_scroll.setFixedHeight(_TODO_SCROLL_FIXED_H)
        self._todo_list_widget = QWidget()
        self._todo_list_widget.setStyleSheet("background: transparent;")
        self._todo_list_layout = QVBoxLayout(self._todo_list_widget)
        self._todo_list_layout.setContentsMargins(0, 0, 2, 0)
        self._todo_list_layout.setSpacing(5)
        self._todo_scroll.setWidget(self._todo_list_widget)
        todo_box.bind_list(self._todo_list_widget, self._todo_list_layout)
        t_lay.addWidget(self._todo_scroll)

        root.addWidget(todo_box)

        # --- Card 3: Collapsible Done group ---
        done_box = QFrame()
        done_box.setObjectName("doneBox")
        done_box.setStyleSheet(
            "QFrame#doneBox { background: rgba(15, 23, 42, 140);"
            "border: 1px solid rgba(148, 163, 184, 55); border-radius: 9px; }"
        )
        d_lay = QVBoxLayout(done_box)
        d_lay.setContentsMargins(10, 5, 8, 5)
        d_lay.setSpacing(5)

        d_head = QFrame()
        d_head.setCursor(Qt.CursorShape.PointingHandCursor)
        d_head.setFixedHeight(22)
        d_head.setToolTip("点击展开 / 收起今日已完成任务")
        d_head.setStyleSheet("background: transparent; border: none;")
        dh_lay = QHBoxLayout(d_head)
        dh_lay.setContentsMargins(0, 0, 0, 0)
        dh_lay.setSpacing(6)

        self._done_chevron = _Chevron(expanded=self._done_expanded, color_hex="#94A3B8")
        dh_lay.addWidget(self._done_chevron, 0, Qt.AlignmentFlag.AlignVCenter)

        d_title = QLabel("Done")
        d_title.setStyleSheet("color: #CBD5E1; font-size: 11px; font-weight: 700; background: transparent; border: none;")
        d_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        dh_lay.addWidget(d_title, 0, Qt.AlignmentFlag.AlignVCenter)

        self._done_count_lbl = QLabel("0")
        self._done_count_lbl.setFixedHeight(16)
        self._done_count_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._done_count_lbl.setStyleSheet(
            "color: #94A3B8; background: rgba(51, 65, 85, 165);"
            "border-radius: 5px; padding: 0px 5px; font-size: 10px; font-weight: 600;"
        )
        self._done_count_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        dh_lay.addWidget(self._done_count_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        dh_lay.addStretch()

        self._done_clear_btn = QPushButton("清空")
        self._done_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._done_clear_btn.setFixedHeight(18)
        self._done_clear_btn.setToolTip("清空 Done 分组中的所有已完成任务")
        self._done_clear_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none;"
            "border-radius: 4px; padding: 0 5px; font-size: 10px; }"
            "QPushButton:hover { color: #F87171; background: rgba(248, 113, 113, 28); }"
        )
        self._done_clear_btn.clicked.connect(
            lambda: (
                self._store.clear_done(),
                self.refresh_done(),
                self._on_done_changed() if self._on_done_changed else None,
            )
        )
        self._done_clear_btn.hide()
        dh_lay.addWidget(self._done_clear_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        def _toggle_done_header(ev) -> None:
            if ev.button() == Qt.MouseButton.LeftButton:
                self._toggle_done_expanded()
                ev.accept()

        d_head.mouseReleaseEvent = _toggle_done_header
        d_lay.addWidget(d_head)

        self._done_scroll = _make_scroll_area(130)
        self._done_list_widget = QWidget()
        self._done_list_widget.setStyleSheet("background: transparent;")
        self._done_list_layout = QVBoxLayout(self._done_list_widget)
        self._done_list_layout.setContentsMargins(0, 2, 2, 2)
        self._done_list_layout.setSpacing(4)
        self._done_scroll.setWidget(self._done_list_widget)
        self._done_scroll.hide()
        d_lay.addWidget(self._done_scroll)

        root.addWidget(done_box)

        # --- Humble corner Ideas jar drop-bar ---
        self._idea_bar = _IdeaJarBar()
        self._idea_bar.dropped.connect(self._on_item_dropped_to_ideas)
        if self._on_open_ideas is not None:
            self._idea_bar.open_clicked.connect(self._on_open_ideas)
        if self._on_roll_ideas is not None:
            self._idea_bar.roll_clicked.connect(self._on_roll_ideas)
        root.addWidget(self._idea_bar)
        root.addStretch()

    def _on_item_dropped_to_ideas(self, src_kind: str, item_id: str) -> None:
        def _apply() -> None:
            if self._store.move_item(src_kind, item_id, "ideas", 0):
                self.refresh_all()
                self._ctx.notify("idle", "Ideas 存钱罐", "已先帮你存进小罐子，闲下来再看～", ttl=2.8, show_bubble=True)

        QTimer.singleShot(0, _apply)

    def _on_item_dropped(self, src_kind: str, item_id: str, dst_kind: str, dst_index: int) -> None:
        # Defer widget rebuild until after QDrag.exec() unwinds cleanly
        def _apply() -> None:
            if self._store.move_item(src_kind, item_id, dst_kind, dst_index):
                self.refresh_running()
                self.refresh_todos()

        QTimer.singleShot(0, _apply)

    def _relayout_host(self) -> None:
        win = self.window()
        if win is not self and hasattr(win, "relayout_height"):
            win.relayout_height()

    def _add_running(self) -> None:
        txt = self.running_input.text()
        if not txt.strip():
            return
        self._store.add_running(txt)
        self.running_input.clear()
        self.refresh_running()

    def _open_new_todo_reminder_picker(self) -> None:
        pop = _ReminderPopover(self._pending_todo_due, parent=None)
        pop.picked.connect(self._set_pending_todo_due)
        self._reminder_popup = pop
        pop.show_near(self._todo_alarm_btn)

    def _set_pending_todo_due(self, hhmm: str) -> None:
        self._pending_todo_due = hhmm
        self._todo_alarm_btn.set_time(hhmm)

    def _open_item_reminder_picker(self, todo_id: str, current_due: str, anchor: QWidget) -> None:
        pop = _ReminderPopover(current_due, parent=None)
        pop.picked.connect(lambda val, _id=todo_id: self._apply_item_reminder(_id, val))
        self._reminder_popup = pop
        pop.show_near(anchor)

    def _apply_item_reminder(self, todo_id: str, hhmm: str) -> None:
        if self._store.set_todo_reminder(todo_id, hhmm):
            QTimer.singleShot(0, self.refresh_todos)

    def _add_todo(self) -> None:
        txt = self.todo_input.text()
        if not txt.strip():
            return
        self._store.add_todo(txt, due_hhmm=self._pending_todo_due)
        self.todo_input.clear()
        self._set_pending_todo_due("")
        self.refresh_todos()

    def _begin_edit_running(self, item_id: str) -> None:
        self._editing_running_id = item_id
        self.refresh_running()

    def _commit_edit_running(self, item_id: str, new_txt: str) -> None:
        self._editing_running_id = ""
        self._store.update_running(item_id, new_txt)
        QTimer.singleShot(0, self.refresh_running)

    def _cancel_edit_running(self) -> None:
        self._editing_running_id = ""
        QTimer.singleShot(0, self.refresh_running)

    def _begin_edit_todo(self, item_id: str) -> None:
        self._editing_todo_id = item_id
        self.refresh_todos()

    def _commit_edit_todo(self, item_id: str, new_txt: str) -> None:
        self._editing_todo_id = ""
        self._store.update_todo(item_id, new_txt)
        QTimer.singleShot(0, self.refresh_todos)

    def _cancel_edit_todo(self) -> None:
        self._editing_todo_id = ""
        QTimer.singleShot(0, self.refresh_todos)

    def _toggle_todo_expanded(self, todo_id: str) -> None:
        if todo_id in self._expanded_todo_ids:
            self._expanded_todo_ids.discard(todo_id)
            if self._adding_subtask_todo_id == todo_id:
                self._adding_subtask_todo_id = ""
        else:
            self._expanded_todo_ids.add(todo_id)
            self._scroll_to_todo_id = todo_id
        self.refresh_todos()

    def _begin_add_subtask(self, todo_id: str) -> None:
        self._expanded_todo_ids.add(todo_id)
        self._editing_subtask = ("", "")
        self._adding_subtask_todo_id = todo_id
        self._scroll_to_todo_id = todo_id
        self.refresh_todos()

    def _submit_new_subtask(self, todo_id: str, raw_text: str, keep_open: bool = True) -> None:
        added = self._store.add_subtask(todo_id, raw_text)
        if added is not None and keep_open:
            self._expanded_todo_ids.add(todo_id)
            self._adding_subtask_todo_id = todo_id
            self._scroll_to_todo_id = todo_id
        else:
            self._adding_subtask_todo_id = ""
        QTimer.singleShot(0, self.refresh_todos)

    def _close_add_subtask(self) -> None:
        self._adding_subtask_todo_id = ""
        QTimer.singleShot(0, self.refresh_todos)

    def _toggle_subtask(self, todo_id: str, sub_id: str) -> None:
        self._store.toggle_subtask(todo_id, sub_id)
        QTimer.singleShot(0, self.refresh_todos)

    def _begin_edit_subtask(self, todo_id: str, sub_id: str) -> None:
        self._adding_subtask_todo_id = ""
        self._editing_subtask = (todo_id, sub_id)
        self.refresh_todos()

    def _commit_edit_subtask(self, todo_id: str, sub_id: str, new_txt: str) -> None:
        self._editing_subtask = ("", "")
        self._store.update_subtask(todo_id, sub_id, new_txt)
        QTimer.singleShot(0, self.refresh_todos)

    def _cancel_edit_subtask(self) -> None:
        self._editing_subtask = ("", "")
        QTimer.singleShot(0, self.refresh_todos)

    def _delete_subtask(self, todo_id: str, sub_id: str) -> None:
        self._store.delete_subtask(todo_id, sub_id)
        QTimer.singleShot(0, self.refresh_todos)

    def _toggle_done_expanded(self) -> None:
        self._done_expanded = not self._done_expanded
        self._done_chevron.set_expanded(self._done_expanded)
        self.refresh_done()

    def _complete_running(self, item_id: str) -> None:
        if self._store.complete_running(item_id) is not None:
            def _sync() -> None:
                self.refresh_all()
                if self._on_done_changed is not None:
                    self._on_done_changed()
            QTimer.singleShot(0, _sync)

    def _complete_todo(self, item_id: str) -> None:
        if self._store.complete_todo(item_id) is not None:
            def _sync() -> None:
                self.refresh_all()
                if self._on_done_changed is not None:
                    self._on_done_changed()
            QTimer.singleShot(0, _sync)

    def _restore_done(self, item_id: str) -> None:
        if self._store.restore_done(item_id) is not None:
            def _sync() -> None:
                self.refresh_all()
                if self._on_done_changed is not None:
                    self._on_done_changed()
            QTimer.singleShot(0, _sync)

    def refresh_all(self) -> None:
        self.refresh_running()
        self.refresh_ai_status()
        self.refresh_todos()
        self.refresh_done()
        self._idea_bar.set_count(len(self._store.ideas))

    def refresh_running(self) -> None:
        while self._run_list_layout.count():
            ch = self._run_list_layout.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        items = self._store.running
        self._run_count_lbl.setText(str(len(items)))
        self._badge.set_running_items(items)

        if not items:
            empty = QLabel("暂无进行中的事，输入回车新建～")
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 6px 2px; background: transparent;")
            self._run_list_layout.addWidget(empty)
            self._run_list_layout.addStretch()
            return

        for item in items:
            rid = str(item.get("id") or "")
            text = str(item.get("text") or "")
            is_editing = (rid == self._editing_running_id)

            row = _DraggableRow(
                kind="running",
                item_id=rid,
                style_css=(
                    "QFrame { background: rgba(15, 23, 42, 185); "
                    "border: 1px solid rgba(129, 140, 248, 80); border-radius: 7px; }"
                ),
                drag_enabled=not is_editing,
            )
            row.setToolTip("双击编辑 · 按住拖动排序或移到 Todo / Ideas")
            row.edit_requested.connect(lambda _id=rid: self._begin_edit_running(_id))
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(6, 6, 5, 6)
            r_lay.setSpacing(6)

            grip = _DragGrip("#64748B")
            r_lay.addWidget(grip, 0, Qt.AlignmentFlag.AlignVCenter)

            cb = _RoundCheck(checked=False, accent_hex="#6366F1", border_hex="#818CF8", size=15)
            cb.setToolTip("完成并移入 Done")
            cb.clicked.connect(lambda _id=rid: self._complete_running(_id))
            r_lay.addWidget(cb, 0, Qt.AlignmentFlag.AlignVCenter)

            if is_editing:
                ed = _InlineEditLine(text, border_hex="#818CF8")
                ed.committed.connect(lambda val, _id=rid: self._commit_edit_running(_id, val))
                ed.canceled.connect(self._cancel_edit_running)
                r_lay.addWidget(ed, 1)
            else:
                lbl = QLabel(text)
                lbl.setWordWrap(True)
                lbl.setStyleSheet("color: #F1F5F9; font-size: 12px; background: transparent; border: none;")
                lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                r_lay.addWidget(lbl, 1)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(20, 20)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("直接删除（不放入 Done）")
            del_btn.setStyleSheet(
                "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 14px; }"
                "QPushButton:hover { color: #F87171; }"
            )
            del_btn.clicked.connect(lambda _=False, _id=rid: (self._store.remove_running(_id), self.refresh_running()))
            r_lay.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignTop)

            self._run_list_layout.addWidget(row)

        self._run_list_layout.addStretch()
        self._run_list_layout.activate()

    def refresh_ai_status(self) -> None:
        tasks = self._ctx.get_active_tasks()
        running = [t for t in tasks if t.get("state") in ("thinking", "working", "waiting")]
        done = [t for t in tasks if t.get("state") == "completed"]
        if running:
            names = [t.get("title") or "会话" for t in running[:2]]
            tail = "、".join(n if len(n) <= 13 else n[:12] + "…" for n in names)
            more = f" 等 {len(running)} 个" if len(running) > 2 else ""
            self._ai_status_lbl.setText(f"AI 后台进行中：{tail}{more}")
            self._ai_status_lbl.setStyleSheet("color: #FCD34D; font-size: 10px; background: transparent;")
        elif done:
            name = done[0].get("title") or "会话"
            short = name if len(name) <= 15 else name[:14] + "…"
            self._ai_status_lbl.setText(f"刚完成：{short}（别忘了回去看）")
            self._ai_status_lbl.setStyleSheet("color: #6EE7B7; font-size: 10px; background: transparent;")
        else:
            self._ai_status_lbl.setText("AI 后台暂无运行中的会话")
            self._ai_status_lbl.setStyleSheet("color: #64748B; font-size: 10px; background: transparent;")

    def refresh_todos(self) -> None:
        while self._todo_list_layout.count():
            ch = self._todo_list_layout.takeAt(0)
            w = ch.widget()
            if w is not None:
                # Disarm inline editors before unparenting so focusOut doesn't trigger re-entrant rebuilds.
                for ed in w.findChildren(_SubtaskAddLine):
                    ed._closed = True
                    ed.blockSignals(True)
                for ed in w.findChildren(_InlineEditLine):
                    ed._done = True
                    ed.blockSignals(True)
                w.hide()
                w.setParent(None)
                w.deleteLater()

        today = date.today().isoformat()
        todos = self._store.todos
        self._todo_count_lbl.setText(str(len(todos)))

        if not todos:
            empty = QLabel("今天还没有 Todo，在上方输入回车添加～")
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 6px 2px; background: transparent;")
            self._todo_list_layout.addWidget(empty)
            empty.show()
            self._todo_list_layout.addStretch()
            return

        scroll_target: Optional[QWidget] = None
        ordered = self._store.ordered_todos()
        for item in ordered:
            tid = str(item.get("id") or "")
            is_done = bool(item.get("done"))
            text = str(item.get("text") or "")
            due = str(item.get("due_hhmm") or "")
            is_carry = str(item.get("created_date") or today) < today
            is_editing = (tid == self._editing_todo_id)
            subtasks = self._store._normalize_subtasks(item.get("subtasks"))
            is_expanded = (tid in self._expanded_todo_ids) or (tid == self._adding_subtask_todo_id) or (
                self._editing_subtask[0] == tid
            )
            sub_done_cnt = sum(1 for st in subtasks if st["done"])

            row = _DraggableRow(
                kind="todo",
                item_id=tid,
                style_css="QFrame { background: rgba(15, 23, 42, 180); border: none; border-radius: 7px; }",
                drag_enabled=not is_editing and tid != self._adding_subtask_todo_id and self._editing_subtask[0] != tid,
            )
            row.setToolTip("双击标题编辑 · 点击子步骤图标拆分步骤 · 按住拖动排序或移到 Running / Ideas")
            row.edit_requested.connect(lambda _id=tid: self._begin_edit_todo(_id))
            card_lay = QVBoxLayout(row)
            card_lay.setContentsMargins(6, 6, 5, 6)
            card_lay.setSpacing(4)

            r_lay = QHBoxLayout()
            r_lay.setContentsMargins(0, 0, 0, 0)
            r_lay.setSpacing(5)

            grip = _DragGrip("#475569")
            r_lay.addWidget(grip, 0, Qt.AlignmentFlag.AlignVCenter)

            cb = _RoundCheck(checked=False, accent_hex="#10B981", border_hex="#94A3B8", size=15)
            cb.setToolTip("完成并移入 Done")
            cb.clicked.connect(lambda _id=tid: self._complete_todo(_id))
            r_lay.addWidget(cb, 0, Qt.AlignmentFlag.AlignVCenter)

            if is_editing:
                seed = f"{due} {text}" if due else text
                ed = _InlineEditLine(seed, border_hex="#34D399")
                ed.committed.connect(lambda val, _id=tid: self._commit_edit_todo(_id, val))
                ed.canceled.connect(self._cancel_edit_todo)
                r_lay.addWidget(ed, 1)
            else:
                lbl = QLabel(text)
                lbl.setWordWrap(True)
                color = "#64748B" if is_done else "#F1F5F9"
                deco = "text-decoration: line-through;" if is_done else ""
                lbl.setStyleSheet(f"color: {color}; font-size: 12px; background: transparent; border: none; {deco}")
                lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                r_lay.addWidget(lbl, 1)

            if not is_editing and due and not is_done:
                due_btn = QPushButton(due)
                due_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                due_btn.setFixedHeight(19)
                due_btn.setToolTip(f"将在 {due} 提醒 · 点击修改或关闭")
                due_btn.setStyleSheet(
                    "QPushButton { color: #FDE68A; background: rgba(180, 83, 9, 145);"
                    "border: 1px solid rgba(251, 191, 36, 95); border-radius: 4px;"
                    "padding: 0 5px; font-size: 10px; }"
                    "QPushButton:hover { color: #FFFBEB; background: rgba(217, 119, 6, 200); }"
                )
                due_btn.clicked.connect(
                    lambda _=False, _id=tid, _d=due, _b=due_btn: self._open_item_reminder_picker(_id, _d, _b)
                )
                r_lay.addWidget(due_btn, 0, Qt.AlignmentFlag.AlignTop)
            elif not is_editing and not is_done:
                if is_carry:
                    tag_lbl = QLabel("昨日")
                    tag_lbl.setStyleSheet(
                        "color: #C7D2FE; background: rgba(67, 56, 202, 145);"
                        "border-radius: 4px; padding: 1px 5px; font-size: 10px;"
                    )
                    r_lay.addWidget(tag_lbl, 0, Qt.AlignmentFlag.AlignTop)
                row_alarm = _AlarmIconBtn(compact=True)
                row_alarm.clicked.connect(
                    lambda _=False, _id=tid, _b=row_alarm: self._open_item_reminder_picker(_id, "", _b)
                )
                r_lay.addWidget(row_alarm, 0, Qt.AlignmentFlag.AlignTop)

            if not is_editing and not is_done:
                sub_btn = _SubtaskIconBtn(has_items=bool(subtasks))
                sub_btn.clicked.connect(lambda _=False, _id=tid: self._begin_add_subtask(_id))
                r_lay.addWidget(sub_btn, 0, Qt.AlignmentFlag.AlignTop)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(18, 20)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("直接删除（不放入 Done）")
            del_btn.setStyleSheet(
                "QPushButton { color: #64748B; background: transparent; border: none; font-size: 14px; }"
                "QPushButton:hover { color: #F87171; }"
            )
            del_btn.clicked.connect(lambda _=False, _id=tid: (self._store.delete_todo(_id), self.refresh_todos()))
            r_lay.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignTop)
            card_lay.addLayout(r_lay)

            # --- Subtask progress bar & collapsible sub-list ---
            if subtasks or tid == self._adding_subtask_todo_id:
                sub_bar = QHBoxLayout()
                sub_bar.setContentsMargins(20, 0, 2, 0)
                sub_bar.setSpacing(6)

                if subtasks:
                    all_done = sub_done_cnt == len(subtasks)
                    pill_fg = "#6EE7B7" if all_done else "#94A3B8"
                    pill_bg = "rgba(6, 95, 70, 145)" if all_done else "rgba(51, 65, 85, 165)"
                    tog = QFrame()
                    tog.setCursor(Qt.CursorShape.PointingHandCursor)
                    tog.setToolTip("点击展开 / 收起子步骤")
                    tog.setStyleSheet(f"QFrame {{ background: {pill_bg}; border: none; border-radius: 5px; }}")
                    tl = QHBoxLayout(tog)
                    tl.setContentsMargins(5, 1, 6, 1)
                    tl.setSpacing(4)
                    chev = _Chevron(expanded=is_expanded, color_hex=pill_fg)
                    tl.addWidget(chev, 0, Qt.AlignmentFlag.AlignVCenter)
                    cnt_lbl = QLabel(f"{sub_done_cnt}/{len(subtasks)}")
                    cnt_lbl.setStyleSheet(f"color: {pill_fg}; font-size: 9px; font-weight: 600; background: transparent; border: none;")
                    cnt_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                    tl.addWidget(cnt_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

                    def _on_tog_press(ev) -> None:
                        ev.accept()

                    def _on_tog_release(ev, _id=tid) -> None:
                        if ev.button() == Qt.MouseButton.LeftButton:
                            self._toggle_todo_expanded(_id)
                            ev.accept()

                    tog.mousePressEvent = _on_tog_press
                    tog.mouseReleaseEvent = _on_tog_release
                    sub_bar.addWidget(tog, 0, Qt.AlignmentFlag.AlignVCenter)

                    # Mini progress track
                    track = QFrame()
                    track.setFixedSize(46, 3)
                    track.setStyleSheet("background: rgba(51, 65, 85, 190); border: none; border-radius: 1px;")
                    fill_w = int(round(46 * (sub_done_cnt / max(1, len(subtasks)))))
                    if fill_w > 0:
                        fill = QFrame(track)
                        fill.setGeometry(0, 0, fill_w, 3)
                        fill.setStyleSheet(
                            f"background: {'#10B981' if all_done else '#34D399'}; border: none; border-radius: 1px;"
                        )
                    sub_bar.addWidget(track, 0, Qt.AlignmentFlag.AlignVCenter)

                sub_bar.addStretch()
                if is_expanded and tid != self._adding_subtask_todo_id:
                    add_step_btn = QPushButton("+ 子步骤")
                    add_step_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    add_step_btn.setFixedHeight(17)
                    add_step_btn.setStyleSheet(
                        "QPushButton { color: #94A3B8; background: transparent; border: none;"
                        "border-radius: 4px; padding: 0 4px; font-size: 9px; }"
                        "QPushButton:hover { color: #6EE7B7; background: rgba(52, 211, 153, 28); }"
                    )
                    add_step_btn.clicked.connect(lambda _=False, _id=tid: self._begin_add_subtask(_id))
                    sub_bar.addWidget(add_step_btn, 0, Qt.AlignmentFlag.AlignVCenter)
                card_lay.addLayout(sub_bar)

            if is_expanded:
                sub_wrap = QVBoxLayout()
                sub_wrap.setContentsMargins(20, 1, 0, 1)
                sub_wrap.setSpacing(3)
                for st in subtasks:
                    sid = st["id"]
                    st_done = st["done"]
                    st_text = st["text"]
                    is_st_edit = (self._editing_subtask == (tid, sid))

                    srow = _SubtaskRow()
                    srow.edit_requested.connect(lambda _tid=tid, _sid=sid: self._begin_edit_subtask(_tid, _sid))
                    s_lay = QHBoxLayout(srow)
                    s_lay.setContentsMargins(6, 3, 4, 3)
                    s_lay.setSpacing(5)

                    scb = _RoundCheck(
                        checked=st_done,
                        accent_hex="#10B981",
                        border_hex="#64748B",
                        size=12,
                    )
                    scb.setToolTip("标记完成 / 未完成")
                    scb.clicked.connect(lambda _tid=tid, _sid=sid: self._toggle_subtask(_tid, _sid))
                    s_lay.addWidget(scb, 0, Qt.AlignmentFlag.AlignVCenter)

                    if is_st_edit:
                        sed = _InlineEditLine(st_text, border_hex="#34D399")
                        sed.setFixedHeight(20)
                        sed.committed.connect(
                            lambda val, _tid=tid, _sid=sid: self._commit_edit_subtask(_tid, _sid, val)
                        )
                        sed.canceled.connect(self._cancel_edit_subtask)
                        s_lay.addWidget(sed, 1)
                    else:
                        slbl = QLabel(st_text)
                        slbl.setWordWrap(True)
                        s_color = "#64748B" if st_done else "#CBD5E1"
                        s_deco = "text-decoration: line-through;" if st_done else ""
                        slbl.setStyleSheet(
                            f"color: {s_color}; font-size: 11px; background: transparent; border: none; {s_deco}"
                        )
                        slbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                        s_lay.addWidget(slbl, 1)

                    sdel = QPushButton("×")
                    sdel.setFixedSize(16, 16)
                    sdel.setCursor(Qt.CursorShape.PointingHandCursor)
                    sdel.setToolTip("删除子步骤")
                    sdel.setStyleSheet(
                        "QPushButton { color: #64748B; background: transparent; border: none; font-size: 12px; }"
                        "QPushButton:hover { color: #F87171; }"
                    )
                    sdel.clicked.connect(lambda _=False, _tid=tid, _sid=sid: self._delete_subtask(_tid, _sid))
                    s_lay.addWidget(sdel, 0, Qt.AlignmentFlag.AlignTop)
                    sub_wrap.addWidget(srow)

                if tid == self._adding_subtask_todo_id:
                    add_ed = _SubtaskAddLine()
                    add_ed.submitted.connect(lambda val, _tid=tid: self._submit_new_subtask(_tid, val, keep_open=True))
                    add_ed.closed.connect(self._close_add_subtask)
                    sub_wrap.addWidget(add_ed)
                card_lay.addLayout(sub_wrap)

            self._todo_list_layout.addWidget(row)
            row.show()
            if tid == self._scroll_to_todo_id:
                scroll_target = row

        self._todo_list_layout.addStretch()
        self._todo_list_layout.activate()
        if self._scroll_to_todo_id:
            target_id = self._scroll_to_todo_id
            align_bottom = (target_id == self._adding_subtask_todo_id)
            self._scroll_to_todo_id = ""
            if scroll_target is not None:
                def _scroll_to(_id: str = target_id, _bot: bool = align_bottom) -> None:
                    for i in range(self._todo_list_layout.count()):
                        w = self._todo_list_layout.itemAt(i).widget()
                        if isinstance(w, _DraggableRow) and w.item_id == _id:
                            if _bot:
                                self._todo_scroll.ensureWidgetVisible(w, 0, 4)
                            else:
                                self._todo_scroll.verticalScrollBar().setValue(max(0, w.y() - 2))
                            break
                QTimer.singleShot(0, _scroll_to)

    def refresh_done(self) -> None:
        while self._done_list_layout.count():
            ch = self._done_list_layout.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        done_items = self._store.done
        count = len(done_items)
        self._done_count_lbl.setText(str(count))
        if count > 0:
            self._done_count_lbl.setStyleSheet(
                "color: #6EE7B7; background: rgba(6, 95, 70, 145);"
                "border-radius: 5px; padding: 0px 5px; font-size: 10px; font-weight: 600;"
            )
        else:
            self._done_count_lbl.setStyleSheet(
                "color: #94A3B8; background: rgba(51, 65, 85, 165);"
                "border-radius: 5px; padding: 0px 5px; font-size: 10px; font-weight: 600;"
            )
        self._done_clear_btn.setVisible(count > 0)
        self._done_chevron.set_expanded(self._done_expanded)

        if not self._done_expanded:
            self._done_scroll.hide()
            self._relayout_host()
            return

        if not done_items:
            empty = QLabel("还没有已完成的任务～")
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 5px 2px; background: transparent;")
            self._done_list_layout.addWidget(empty)
            self._done_scroll.setFixedHeight(32)
            self._done_scroll.show()
            self._relayout_host()
            return

        for item in done_items:
            did = str(item.get("id") or "")
            text = str(item.get("text") or "")
            origin = str(item.get("origin") or "todo")
            is_run = origin == "running"

            row = QFrame()
            row.setStyleSheet("QFrame { background: rgba(15, 23, 42, 130); border: none; border-radius: 6px; }")
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(7, 5, 5, 5)
            r_lay.setSpacing(6)

            chk_bg = "#6366F1" if is_run else "#10B981"
            cb = _RoundCheck(checked=True, accent_hex=chk_bg, border_hex=chk_bg, size=15)
            cb.setToolTip("取消勾选以恢复到 Running" if is_run else "取消勾选以恢复到 Todo")
            cb.clicked.connect(lambda _id=did: self._restore_done(_id))
            r_lay.addWidget(cb, 0, Qt.AlignmentFlag.AlignVCenter)

            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setStyleSheet(
                "color: #64748B; font-size: 11px; background: transparent; border: none;"
                "text-decoration: line-through;"
            )
            r_lay.addWidget(lbl, 1)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(18, 18)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("永久删除")
            del_btn.setStyleSheet(
                "QPushButton { color: #64748B; background: transparent; border: none; font-size: 13px; }"
                "QPushButton:hover { color: #F87171; }"
            )
            del_btn.clicked.connect(
                lambda _=False, _id=did: (
                    self._store.delete_done(_id),
                    self.refresh_done(),
                    self._on_done_changed() if self._on_done_changed else None,
                )
            )
            r_lay.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            self._done_list_layout.addWidget(row)

        self._done_list_layout.addStretch()
        self._done_list_layout.activate()
        est_h = min(130, max(36, self._done_list_widget.sizeHint().height()))
        self._done_scroll.setFixedHeight(est_h)
        self._done_scroll.show()
        self._relayout_host()


def register(ctx) -> None:
    store = _FocusState(ctx.data_dir / "state.json", ctx.data_dir / "history.json")
    holder: Dict[str, object] = {"deferred_pair": None}

    def _sync_history_win() -> None:
        hw = holder.get("history_win")
        if hw is not None and hw.isVisible():
            hw.refresh()

    def _sync_panel() -> None:
        p = holder.get("panel")
        if isinstance(p, _RunningTodoPanel):
            p.refresh_all()

    def _do_start_new_day() -> None:
        if not store.pending_new_day():
            return
        old_day, archived_cnt = store.archive_and_start_new_day()
        holder["deferred_pair"] = None
        _sync_panel()
        hw = holder.get("history_win")
        if hw is not None:
            hw._go_today()
        short_old = old_day[5:] if len(old_day) >= 10 else old_day
        if archived_cnt > 0:
            msg = f"已将 {short_old} 的 {archived_cnt} 项完成记录归档，新的一天加油～"
        else:
            msg = "已开启新的一天，未完成的 Todo 已带到今天～"
        ctx.notify(
            state="idle",
            title="新的一天",
            message=msg,
            ttl=4.5,
            show_bubble=True,
            session_id="ext:new_day",
        )

    def _ensure_prompt_card():
        card = holder.get("prompt_card")
        if card is None:
            hui = _load_history_ui_module()
            card = hui._NewDayPromptCard()

            def _on_keep() -> None:
                holder["deferred_pair"] = (store.last_date, date.today().isoformat())

            card.start_new_day.connect(_do_start_new_day)
            card.keep_previous_day.connect(_on_keep)
            holder["prompt_card"] = card
        return card

    def _check_new_day(force: bool = False) -> None:
        if not store.pending_new_day():
            return
        if not store.done:
            # No Done items to archive: silently advance outside late-night hours
            store._auto_advance_if_empty_day()
            return
        pair = (store.last_date, date.today().isoformat())
        if not force and holder.get("deferred_pair") == pair:
            return
        card = _ensure_prompt_card()
        if card.isVisible():
            return
        card.show_prompt(
            old_day=store.last_date,
            new_day=date.today().isoformat(),
            done_count=len(store.done),
            todo_count=len(store.todos),
        )

    def _ensure_history_window():
        win = holder.get("history_win")
        if win is None:
            hui = _load_history_ui_module()
            win = hui._DailyHistoryWindow(store=store)
            win.data_changed.connect(_sync_panel)
            win.request_new_day.connect(_do_start_new_day)
            holder["history_win"] = win
        return win

    def _open_history() -> None:
        win = _ensure_history_window()
        win.show_centered_on_cursor_screen(focus_iso=store.last_date)

    def _ensure_ideas_window() -> _IdeasWindow:
        win = holder.get("ideas_win")
        if not isinstance(win, _IdeasWindow):
            win = _IdeasWindow(
                store=store,
                on_notify=lambda st, title, msg, ttl: ctx.notify(
                    state=st, title=title, message=msg, ttl=ttl, show_bubble=True, session_id="ext:ideas"
                ),
            )

            win.promoted.connect(_sync_panel)
            holder["ideas_win"] = win
        return win

    def _open_ideas() -> None:
        win = _ensure_ideas_window()
        win.show_centered_on_cursor_screen()

    def _roll_ideas() -> None:
        win = _ensure_ideas_window()
        win.pick_random(notify_bubble=False)
        win.show_centered_on_cursor_screen()

    def build_badge() -> QWidget:
        badge = _RunningBadge()
        badge.set_running_items(store.running)
        badge.clicked.connect(lambda: ctx.open_panel(TAB_ID))
        holder["badge"] = badge
        return badge

    def build_panel() -> QWidget:
        badge = holder.get("badge")
        if not isinstance(badge, _RunningBadge):
            badge = _RunningBadge()
            holder["badge"] = badge
        panel = _RunningTodoPanel(
            ctx,
            store,
            badge,
            on_open_ideas=_open_ideas,
            on_roll_ideas=_roll_ideas,
            on_done_changed=_sync_history_win,
        )
        holder["panel"] = panel

        # Check due HH:MM reminders and date rollover every 20 seconds
        timer = QTimer(panel)

        def _check_due() -> None:
            for item in store.due_reminders():
                ctx.notify(
                    state="waiting",
                    title="Todo 提醒",
                    message=f"到点啦：{item.get('text', '')}",
                    ttl=None,
                    show_bubble=True,
                    session_id=f"ext:todo:{item.get('id', '')}",
                )
            _check_new_day(force=False)

        timer.timeout.connect(_check_due)
        timer.start(20000)
        holder["timer"] = timer
        # Gently ask once shortly after launch if a previous day's Done awaits archiving
        QTimer.singleShot(1500, lambda: _check_new_day(force=False))
        return panel

    def _on_state_change() -> None:
        panel = holder.get("panel")
        if isinstance(panel, _RunningTodoPanel):
            panel.refresh_ai_status()

    def _open_running_todo() -> None:
        ctx.open_panel(TAB_ID)
        panel = holder.get("panel")
        if isinstance(panel, _RunningTodoPanel):
            panel.refresh_all()
            panel.running_input.setFocus()

    def _shutdown() -> None:
        t = holder.get("timer")
        if isinstance(t, QTimer):
            t.stop()
        iw = holder.get("ideas_win")
        if isinstance(iw, _IdeasWindow):
            iw.close()
        hw = holder.get("history_win")
        if hw is not None:
            hw.close()
        pc = holder.get("prompt_card")
        if pc is not None:
            pc.close()

    ctx.register_overview_widget(build_badge)
    ctx.register_panel_tab("Running & Todo", build_panel, tab_id=TAB_ID)
    ctx.register_menu_action("Running&Todo", _open_running_todo)
    ctx.register_menu_action("Ideas 存钱罐", _open_ideas)
    ctx.register_menu_action("每日记录", _open_history)
    ctx.on_state_change(_on_state_change)
    ctx.on_shutdown(_shutdown)
