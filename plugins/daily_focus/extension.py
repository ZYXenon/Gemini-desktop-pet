"""Built-in optional plugin: Running (active tasks) & Todo (daily checklist + HH:MM reminders).

All user data is stored purely locally under `data/extensions/daily_focus/state.json`
(gitignored), so this plugin contains zero personal data.
Toggle on/off via right-click -> 「插件管理」 (default: enabled).
"""

from __future__ import annotations

PLUGIN_NAME = "Running & Todo"
PLUGIN_DESC = "记录多个正在做的事 (Running) 与每日待办 / 定时提醒 (Todo)"
DEFAULT_ENABLED = True

import json
import re
import time
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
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


class _FocusState:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.running: List[dict] = []
        self.todos: List[dict] = []
        self.last_date: str = date.today().isoformat()
        self.load()

    def load(self) -> None:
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
            todos = raw.get("todos")
            self.todos = [t for t in todos if isinstance(t, dict)] if isinstance(todos, list) else []
            self.last_date = str(raw.get("last_date") or date.today().isoformat())
        except Exception:
            pass
        self._rollover_if_needed()

    def _rollover_if_needed(self) -> bool:
        today = date.today().isoformat()
        if self.last_date == today:
            return False
        # Drop yesterday's completed todos; carry over unchecked todos and all running items
        self.todos = [t for t in self.todos if not t.get("done")]
        self.last_date = today
        self.save()
        return True

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "running": self.running,
                "todos": self.todos,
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

    def add_todo(self, raw_text: str) -> Optional[dict]:
        s = " ".join(str(raw_text or "").split())
        if not s:
            return None
        due_hhmm = ""
        m = _TIME_RE.match(s)
        if m:
            due_hhmm = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
            s = m.group(3).strip()
        item = {
            "id": uuid.uuid4().hex[:8],
            "text": s[:80],
            "done": False,
            "due_hhmm": due_hhmm,
            "reminded_date": "",
            "created_date": date.today().isoformat(),
        }
        self.todos.insert(0, item)
        self.save()
        return item

    def toggle_todo(self, todo_id: str, done: bool) -> None:
        for t in self.todos:
            if t.get("id") == todo_id:
                t["done"] = bool(done)
                break
        self.save()

    def delete_todo(self, todo_id: str) -> None:
        self.todos = [t for t in self.todos if t.get("id") != todo_id]
        self.save()

    def due_reminders(self) -> List[dict]:
        self._rollover_if_needed()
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
        "QScrollArea { background: transparent; }"
        "QScrollBar:vertical { width: 5px; background: transparent; }"
        "QScrollBar::handle:vertical { background: rgba(148,163,184,90); border-radius: 2px; }"
    )
    return sa


class _RunningTodoPanel(QWidget):
    """Running (multiple active items) + Todo (daily checklist) panel inside ControlPopover."""

    def __init__(self, ctx, store: _FocusState, badge: _RunningBadge) -> None:
        super().__init__(None)
        self._ctx = ctx
        self._store = store
        self._badge = badge
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 0)
        root.setSpacing(8)

        # --- Card 1: Running ---
        run_box = QFrame()
        run_box.setObjectName("runBox")
        run_box.setStyleSheet(
            "QFrame#runBox { background: rgba(30, 41, 59, 185); border-radius: 9px; }"
        )
        r_lay = QVBoxLayout(run_box)
        r_lay.setContentsMargins(10, 9, 10, 9)
        r_lay.setSpacing(6)
        r_lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        r_head = QHBoxLayout()
        r_title = QLabel("▶ Running")
        r_title.setStyleSheet("color: #A5B4FC; font-size: 12px; font-weight: 700; background: transparent;")
        r_head.addWidget(r_title)
        r_head.addStretch()
        self._run_count_lbl = QLabel("0")
        self._run_count_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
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

        self._run_scroll = _make_scroll_area(140)
        self._run_list_widget = QWidget()
        self._run_list_widget.setStyleSheet("background: transparent;")
        self._run_list_layout = QVBoxLayout(self._run_list_widget)
        self._run_list_layout.setContentsMargins(0, 0, 2, 0)
        self._run_list_layout.setSpacing(5)
        self._run_scroll.setWidget(self._run_list_widget)
        r_lay.addWidget(self._run_scroll)

        self._ai_status_lbl = QLabel("")
        self._ai_status_lbl.setWordWrap(True)
        self._ai_status_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        r_lay.addWidget(self._ai_status_lbl)
        root.addWidget(run_box)

        # --- Card 2: Todo ---
        todo_box = QFrame()
        todo_box.setObjectName("todoBox")
        todo_box.setStyleSheet(
            "QFrame#todoBox { background: rgba(30, 41, 59, 185); border-radius: 9px; }"
        )
        t_lay = QVBoxLayout(todo_box)
        t_lay.setContentsMargins(10, 9, 10, 9)
        t_lay.setSpacing(6)
        t_lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        t_head = QHBoxLayout()
        t_title = QLabel("✓ Todo")
        t_title.setStyleSheet("color: #6EE7B7; font-size: 12px; font-weight: 700; background: transparent;")
        t_head.addWidget(t_title)
        t_head.addStretch()
        self._todo_count_lbl = QLabel("0/0")
        self._todo_count_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        t_head.addWidget(self._todo_count_lbl)
        t_lay.addLayout(t_head)

        t_input_row = QHBoxLayout()
        t_input_row.setSpacing(6)
        self.todo_input = QLineEdit()
        self.todo_input.setPlaceholderText("添加 Todo，如 15:30 开组会")
        self.todo_input.setFixedHeight(28)
        self.todo_input.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: rgba(15, 23, 42, 225);"
            "border: 1px solid rgba(148, 163, 184, 75); border-radius: 6px;"
            "padding: 2px 9px; font-size: 11px; }"
            "QLineEdit:focus { border-color: #34D399; }"
        )
        self.todo_input.returnPressed.connect(self._add_todo)
        t_input_row.addWidget(self.todo_input, 1)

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

        self._todo_scroll = _make_scroll_area(195)
        self._todo_list_widget = QWidget()
        self._todo_list_widget.setStyleSheet("background: transparent;")
        self._todo_list_layout = QVBoxLayout(self._todo_list_widget)
        self._todo_list_layout.setContentsMargins(0, 0, 2, 0)
        self._todo_list_layout.setSpacing(5)
        self._todo_scroll.setWidget(self._todo_list_widget)
        t_lay.addWidget(self._todo_scroll)

        root.addWidget(todo_box)
        root.addStretch()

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

    def _add_todo(self) -> None:
        txt = self.todo_input.text()
        if not txt.strip():
            return
        self._store.add_todo(txt)
        self.todo_input.clear()
        self.refresh_todos()

    def refresh_all(self) -> None:
        self.refresh_running()
        self.refresh_ai_status()
        self.refresh_todos()

    def refresh_running(self) -> None:
        while self._run_list_layout.count():
            ch = self._run_list_layout.takeAt(0)
            if ch.widget() is not None:
                ch.widget().deleteLater()

        items = self._store.running
        self._run_count_lbl.setText(str(len(items)))
        self._badge.set_running_items(items)

        if not items:
            empty = QLabel("暂无进行中的事，输入回车新建～")
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 6px 2px; background: transparent;")
            self._run_list_layout.addWidget(empty)
            self._run_scroll.setFixedHeight(36)
            self._relayout_host()
            return

        for item in items:
            rid = str(item.get("id") or "")
            text = str(item.get("text") or "")

            row = QFrame()
            row.setStyleSheet(
                "QFrame { background: rgba(15, 23, 42, 185); "
                "border: 1px solid rgba(129, 140, 248, 80); border-radius: 7px; }"
            )
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(8, 6, 5, 6)
            r_lay.setSpacing(7)

            dot = QLabel("●")
            dot.setStyleSheet("color: #818CF8; font-size: 9px; background: transparent; border: none;")
            r_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)

            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #F1F5F9; font-size: 12px; background: transparent; border: none;")
            r_lay.addWidget(lbl, 1)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(20, 20)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("完成并移除")
            del_btn.setStyleSheet(
                "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 14px; }"
                "QPushButton:hover { color: #F87171; }"
            )
            del_btn.clicked.connect(lambda _=False, _id=rid: (self._store.remove_running(_id), self.refresh_running()))
            r_lay.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignTop)

            self._run_list_layout.addWidget(row)

        self._run_list_layout.addStretch()
        est_h = min(140, max(44, len(items) * 38 + 6))
        self._run_scroll.setFixedHeight(est_h)
        self._relayout_host()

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
            if ch.widget() is not None:
                ch.widget().deleteLater()

        today = date.today().isoformat()
        todos = self._store.todos
        done_cnt = sum(1 for t in todos if t.get("done"))
        self._todo_count_lbl.setText(f"{done_cnt}/{len(todos)}")

        if not todos:
            empty = QLabel("今天还没有 Todo，在上方输入回车添加～")
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 6px 2px; background: transparent;")
            self._todo_list_layout.addWidget(empty)
            self._todo_scroll.setFixedHeight(36)
            self._relayout_host()
            return

        # Keep unchecked first, then checked
        ordered = [t for t in todos if not t.get("done")] + [t for t in todos if t.get("done")]
        for item in ordered:
            tid = str(item.get("id") or "")
            is_done = bool(item.get("done"))
            text = str(item.get("text") or "")
            due = str(item.get("due_hhmm") or "")
            is_carry = str(item.get("created_date") or today) < today

            row = QFrame()
            row.setStyleSheet(
                "QFrame { background: rgba(15, 23, 42, 180); border-radius: 7px; }"
            )
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(8, 6, 5, 6)
            r_lay.setSpacing(7)

            cb = QCheckBox()
            cb.setChecked(is_done)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.setStyleSheet(
                "QCheckBox::indicator { width: 15px; height: 15px; border-radius: 4px; "
                "border: 1.5px solid rgba(148, 163, 184, 155); background: rgba(15, 23, 42, 230); }"
                "QCheckBox::indicator:hover { border-color: #34D399; }"
                "QCheckBox::indicator:checked { background: #10B981; border-color: #10B981; }"
            )
            cb.toggled.connect(lambda checked, _id=tid: (self._store.toggle_todo(_id, checked), self.refresh_todos()))
            r_lay.addWidget(cb, 0, Qt.AlignmentFlag.AlignTop)

            lbl = QLabel(text)
            lbl.setWordWrap(True)
            color = "#64748B" if is_done else "#F1F5F9"
            deco = "text-decoration: line-through;" if is_done else ""
            lbl.setStyleSheet(f"color: {color}; font-size: 12px; background: transparent; {deco}")
            r_lay.addWidget(lbl, 1)

            if due and not is_done:
                due_lbl = QLabel(due)
                due_lbl.setStyleSheet(
                    "color: #FDE68A; background: rgba(180, 83, 9, 145);"
                    "border-radius: 4px; padding: 1px 5px; font-size: 10px;"
                )
                r_lay.addWidget(due_lbl, 0, Qt.AlignmentFlag.AlignTop)
            elif is_carry and not is_done:
                tag_lbl = QLabel("昨日")
                tag_lbl.setStyleSheet(
                    "color: #C7D2FE; background: rgba(67, 56, 202, 145);"
                    "border-radius: 4px; padding: 1px 5px; font-size: 10px;"
                )
                r_lay.addWidget(tag_lbl, 0, Qt.AlignmentFlag.AlignTop)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(20, 20)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet(
                "QPushButton { color: #64748B; background: transparent; border: none; font-size: 14px; }"
                "QPushButton:hover { color: #F87171; }"
            )
            del_btn.clicked.connect(lambda _=False, _id=tid: (self._store.delete_todo(_id), self.refresh_todos()))
            r_lay.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignTop)

            self._todo_list_layout.addWidget(row)

        self._todo_list_layout.addStretch()
        est_h = min(195, max(44, len(ordered) * 38 + 6))
        self._todo_scroll.setFixedHeight(est_h)
        self._relayout_host()


def register(ctx) -> None:
    store = _FocusState(ctx.data_dir / "state.json")
    holder: Dict[str, object] = {}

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
        panel = _RunningTodoPanel(ctx, store, badge)
        holder["panel"] = panel

        # Check due HH:MM reminders every 20 seconds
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

        timer.timeout.connect(_check_due)
        timer.start(20000)
        holder["timer"] = timer
        return panel

    def _on_state_change() -> None:
        panel = holder.get("panel")
        if isinstance(panel, _RunningTodoPanel):
            panel.refresh_ai_status()

    def _open_running() -> None:
        ctx.open_panel(TAB_ID)
        panel = holder.get("panel")
        if isinstance(panel, _RunningTodoPanel):
            panel.refresh_all()
            panel.running_input.setFocus()

    def _open_todo() -> None:
        ctx.open_panel(TAB_ID)
        panel = holder.get("panel")
        if isinstance(panel, _RunningTodoPanel):
            panel.refresh_all()
            panel.todo_input.setFocus()

    def _shutdown() -> None:
        t = holder.get("timer")
        if isinstance(t, QTimer):
            t.stop()

    ctx.register_overview_widget(build_badge)
    ctx.register_panel_tab("Running & Todo", build_panel, tab_id=TAB_ID)
    ctx.register_menu_action("添加 Running…", _open_running)
    ctx.register_menu_action("打开 Todo", _open_todo)
    ctx.on_state_change(_on_state_change)
    ctx.on_shutdown(_shutdown)
