"""Built-in optional plugin: Schedule & Month Calendar window.

All events are stored purely locally under `data/extensions/schedule/events.json`
(gitignored), so this plugin contains zero personal data.
Toggle on/off via right-click -> 「插件管理」 (default: enabled).
"""

from __future__ import annotations

PLUGIN_NAME = "日程日历"
PLUGIN_DESC = "独立月历日程窗口，支持节假日标注、Gemi 节日祝贺、时间段解析与到点提醒"
DEFAULT_ENABLED = True

import calendar
import importlib.util
import json
import re
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

# Tag key -> (label, hex color)
TAGS: Dict[str, tuple[str, str]] = {
    "normal": ("日常", "#60A5FA"),
    "important": ("重要", "#FBBF24"),
    "meeting": ("会议", "#34D399"),
    "ddl": ("DDL", "#FB7185"),
}
TAG_ORDER = ["normal", "important", "meeting", "ddl"]

_WEEKDAYS_ZH = ["一", "二", "三", "四", "五", "六", "日"]
_TIME_RANGE_RE = re.compile(r"^\s*([01]?\d|2[0-3])[:：]([0-5]\d)(?:\s*[-~～到]\s*([01]?\d|2[0-3])[:：]([0-5]\d))?\s+(.+)$")


def _load_holidays_module():
    """Load sibling holidays.py reliably even when plugin is imported via spec_from_file_location."""
    import sys

    hp = Path(__file__).with_name("holidays.py")
    mod_name = "gemini_pet_plugin_schedule_holidays"
    spec = importlib.util.spec_from_file_location(mod_name, str(hp))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


_HOLIDAYS = _load_holidays_module()
get_holiday = _HOLIDAYS.get_holiday


class _ScheduleStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.events: List[dict] = []
        self.last_holiday_greeted: str = ""
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if isinstance(raw.get("events"), list):
                    self.events = [e for e in raw["events"] if isinstance(e, dict)]
                self.last_holiday_greeted = str(raw.get("last_holiday_greeted") or "")
        except Exception:
            pass

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {"events": self.events, "last_holiday_greeted": self.last_holiday_greeted},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def pop_holiday_greeting_if_due(self, today: Optional[date] = None) -> Optional[object]:
        """Return today's HolidayInfo once per day (persisted), else None."""
        ref = today or date.today()
        iso = ref.isoformat()
        if self.last_holiday_greeted == iso:
            return None
        hol = get_holiday(ref)
        if hol is None:
            return None
        self.last_holiday_greeted = iso
        self.save()
        return hol

    @staticmethod
    def parse_input(raw_text: str) -> tuple[str, str, str]:
        """Parse optional leading `HH:MM` or `HH:MM-HH:MM` from event input."""
        s = " ".join(str(raw_text or "").split())
        m = _TIME_RANGE_RE.match(s)
        if not m:
            return "", "", s[:80]
        start = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
        end = f"{int(m.group(3)):02d}:{int(m.group(4)):02d}" if m.group(3) else ""
        title = m.group(5).strip()[:80]
        return start, end, title

    def add_event(self, day_iso: str, raw_text: str, tag: str = "normal") -> Optional[dict]:
        start, end, title = self.parse_input(raw_text)
        if not title:
            return None
        ev = {
            "id": uuid.uuid4().hex[:8],
            "date": day_iso,
            "start": start,
            "end": end,
            "title": title,
            "tag": tag if tag in TAGS else "normal",
            "done": False,
            "reminded_date": "",
        }
        self.events.append(ev)
        self.save()
        return ev

    def toggle_done(self, event_id: str) -> None:
        for e in self.events:
            if e.get("id") == event_id:
                e["done"] = not bool(e.get("done"))
                break
        self.save()

    def delete_event(self, event_id: str) -> None:
        self.events = [e for e in self.events if e.get("id") != event_id]
        self.save()

    def events_for_day(self, day_iso: str) -> List[dict]:
        items = [e for e in self.events if e.get("date") == day_iso]
        items.sort(key=lambda e: (bool(e.get("done")), 1 if not e.get("start") else 0, str(e.get("start") or "")))
        return items

    def tags_for_month(self, year: int, month: int) -> Dict[str, List[str]]:
        prefix = f"{year:04d}-{month:02d}-"
        out: Dict[str, List[str]] = {}
        for e in self.events:
            d = str(e.get("date") or "")
            if not d.startswith(prefix) or e.get("done"):
                continue
            tag = str(e.get("tag") or "normal")
            color = TAGS.get(tag, TAGS["normal"])[1]
            arr = out.setdefault(d, [])
            if color not in arr and len(arr) < 3:
                arr.append(color)
        return out

    def next_upcoming(self) -> Optional[dict]:
        now = datetime.now()
        today_iso = now.date().isoformat()
        now_hm = now.strftime("%H:%M")
        candidates = []
        for e in self.events:
            if e.get("done"):
                continue
            d = str(e.get("date") or "")
            st = str(e.get("start") or "")
            if d < today_iso:
                continue
            if d == today_iso and st and st < now_hm:
                continue
            candidates.append((d, st or "99:99", e))
        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[0], x[1]))
        return candidates[0][2]

    def due_reminders(self) -> List[dict]:
        now = datetime.now()
        today_iso = now.date().isoformat()
        now_hm = now.strftime("%H:%M")
        due: List[dict] = []
        changed = False
        for e in self.events:
            if e.get("done") or e.get("date") != today_iso:
                continue
            st = str(e.get("start") or "")
            if not st or e.get("reminded_date") == today_iso:
                continue
            if st <= now_hm:
                e["reminded_date"] = today_iso
                due.append(e)
                changed = True
        if changed:
            self.save()
        return due


class _DayCell(QPushButton):
    """Custom-painted calendar day cell with holiday label, selection ring & event dots."""

    def __init__(
        self,
        day: date,
        in_month: bool,
        is_today: bool,
        is_selected: bool,
        dot_colors: List[str],
        holiday=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.day = day
        self._in_month = in_month
        self._is_today = is_today
        self._is_selected = is_selected
        self._dot_colors = dot_colors
        self._holiday = holiday
        self._hovered = False
        self.setFixedSize(50, 48)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if holiday is not None:
            self.setToolTip(f"{holiday.name} · {holiday.greeting}")
        self.setStyleSheet("QPushButton { background: transparent; border: none; }")

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(3, 2, self.width() - 6, self.height() - 4)

        if self._is_selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#4F46E5"))
            p.drawRoundedRect(rect, 9, 9)
        elif self._is_today:
            p.setPen(QPen(QColor("#818CF8"), 1.5))
            p.setBrush(QColor(67, 56, 202, 55))
            p.drawRoundedRect(rect, 9, 9)
        elif self._hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(51, 65, 85, 160))
            p.drawRoundedRect(rect, 9, 9)

        if self._is_selected:
            txt_color = QColor("#FFFFFF")
            weight = QFont.Weight.Bold
        elif self._is_today:
            txt_color = QColor("#C7D2FE")
            weight = QFont.Weight.Bold
        elif self._in_month:
            # Softly tint weekends
            txt_color = QColor("#CBD5E1") if self.day.weekday() < 5 else QColor("#94A3B8")
            weight = QFont.Weight.DemiBold
        else:
            txt_color = QColor("#475569")
            weight = QFont.Weight.Normal

        p.setFont(QFont("Microsoft YaHei UI", 10, weight))
        p.setPen(txt_color)
        num_y = 2 if self._holiday is not None else 6
        num_rect = QRectF(0, num_y, self.width(), 20)
        p.drawText(num_rect, Qt.AlignmentFlag.AlignCenter, str(self.day.day))

        # Holiday short label
        if self._holiday is not None:
            p.setFont(QFont("Microsoft YaHei UI", 7, QFont.Weight.DemiBold))
            if self._is_selected:
                hc = QColor("#FDE68A")
            elif not self._in_month:
                hc = QColor("#64748B")
            else:
                hc = QColor("#FB7185" if self._holiday.major else "#FBBF24")
            p.setPen(hc)
            p.drawText(QRectF(1, 21, self.width() - 2, 14), Qt.AlignmentFlag.AlignCenter, self._holiday.name)

        # Event indicator dots (up to 3)
        if self._dot_colors:
            dots = self._dot_colors[:3]
            gap = 7.0
            start_x = self.width() / 2.0 - (len(dots) - 1) * gap / 2.0
            p.setPen(Qt.PenStyle.NoPen)
            for idx, hex_c in enumerate(dots):
                p.setBrush(QColor("#FFFFFF") if self._is_selected else QColor(hex_c))
                p.drawEllipse(QRectF(start_x + idx * gap - 2.2, 37.5, 4.4, 4.4))


class _CalendarWindow(QWidget):
    """Standalone frameless dark-glass month calendar & daily schedule window."""

    def __init__(self, store: _ScheduleStore) -> None:
        super().__init__(None)
        self._store = store
        today = date.today()
        self._view_year = today.year
        self._view_month = today.month
        self._selected = today
        self._active_tag = "normal"
        self._drag_offset: Optional[QPoint] = None
        self._tag_buttons: Dict[str, QPushButton] = {}

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(402)
        self.setStyleSheet(
            "QToolTip { color: #F8FAFC; background-color: #181C2E; "
            "border: 1px solid #4338CA; border-radius: 6px; padding: 4px 8px; font-size: 11px; }"
        )
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(9)

        # --- Top Title Bar ---
        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        app_lbl = QLabel("✦ 日程日历")
        app_lbl.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 14px; background: transparent;")
        title_row.addWidget(app_lbl)
        title_row.addStretch()

        nav_btn_css = (
            "QPushButton { color: #CBD5E1; background: rgba(30, 41, 59, 185);"
            "border: 1px solid rgba(148, 163, 184, 55); border-radius: 6px;"
            "font-size: 13px; font-weight: 600; }"
            "QPushButton:hover { color: #FFFFFF; background: rgba(51, 65, 85, 225); }"
        )
        prev_btn = QPushButton("‹")
        prev_btn.setFixedSize(24, 24)
        prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        prev_btn.setStyleSheet(nav_btn_css)
        prev_btn.clicked.connect(lambda: self._shift_month(-1))
        title_row.addWidget(prev_btn)

        self._month_lbl = QLabel("")
        self._month_lbl.setFixedWidth(92)
        self._month_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._month_lbl.setStyleSheet("color: #E0E7FF; font-weight: 700; font-size: 12px; background: transparent;")
        title_row.addWidget(self._month_lbl)

        next_btn = QPushButton("›")
        next_btn.setFixedSize(24, 24)
        next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        next_btn.setStyleSheet(nav_btn_css)
        next_btn.clicked.connect(lambda: self._shift_month(1))
        title_row.addWidget(next_btn)

        today_btn = QPushButton("今天")
        today_btn.setFixedHeight(24)
        today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        today_btn.setStyleSheet(
            "QPushButton { color: #C7D2FE; background: rgba(67, 56, 202, 130);"
            "border: 1px solid rgba(129, 140, 248, 120); border-radius: 6px;"
            "padding: 0 8px; font-size: 10px; font-weight: 600; }"
            "QPushButton:hover { color: #FFFFFF; background: rgba(79, 70, 229, 210); }"
        )
        today_btn.clicked.connect(self._jump_today)
        title_row.addWidget(today_btn)

        close_btn = QPushButton("×")
        close_btn.setFixedSize(24, 24)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 16px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        close_btn.clicked.connect(self.hide)
        title_row.addWidget(close_btn)
        root.addLayout(title_row)

        # --- Month Grid Card ---
        cal_card = QFrame()
        cal_card.setObjectName("calCard")
        cal_card.setStyleSheet(
            "QFrame#calCard { background: rgba(30, 41, 59, 160); border-radius: 11px; }"
        )
        c_lay = QVBoxLayout(cal_card)
        c_lay.setContentsMargins(10, 8, 10, 8)
        c_lay.setSpacing(3)

        wk_row = QHBoxLayout()
        wk_row.setSpacing(0)
        for idx, wd in enumerate(_WEEKDAYS_ZH):
            lbl = QLabel(wd)
            lbl.setFixedWidth(50)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            color = "#94A3B8" if idx < 5 else "#64748B"
            lbl.setStyleSheet(f"color: {color}; font-size: 10px; font-weight: 600; background: transparent;")
            wk_row.addWidget(lbl)
        c_lay.addLayout(wk_row)

        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 2, 0, 0)
        self._grid.setSpacing(0)
        c_lay.addLayout(self._grid)
        root.addWidget(cal_card)

        # --- Selected Day Schedule Card ---
        agenda_card = QFrame()
        agenda_card.setObjectName("agendaCard")
        agenda_card.setStyleSheet(
            "QFrame#agendaCard { background: rgba(30, 41, 59, 175); border-radius: 11px; }"
        )
        a_lay = QVBoxLayout(agenda_card)
        a_lay.setContentsMargins(12, 10, 12, 10)
        a_lay.setSpacing(7)

        a_head = QHBoxLayout()
        self._day_title_lbl = QLabel("")
        self._day_title_lbl.setStyleSheet("color: #F8FAFC; font-size: 12px; font-weight: 700; background: transparent;")
        a_head.addWidget(self._day_title_lbl)
        a_head.addStretch()
        self._day_count_lbl = QLabel("0 条")
        self._day_count_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        a_head.addWidget(self._day_count_lbl)
        a_lay.addLayout(a_head)

        # Holiday greeting banner (only shown when selected date is a holiday)
        self._holiday_banner = QLabel("")
        self._holiday_banner.setWordWrap(True)
        self._holiday_banner.setStyleSheet(
            "color: #FFE4E6; background: rgba(159, 18, 57, 115);"
            "border: 1px solid rgba(251, 113, 133, 125); border-radius: 7px;"
            "padding: 5px 8px; font-size: 10px;"
        )
        self._holiday_banner.hide()
        a_lay.addWidget(self._holiday_banner)

        # Quick add row
        in_row = QHBoxLayout()
        in_row.setSpacing(6)
        self.event_input = QLineEdit()
        self.event_input.setPlaceholderText("如 15:30-16:30 组会 / 交报告…")
        self.event_input.setFixedHeight(28)
        self.event_input.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: rgba(15, 23, 42, 225);"
            "border: 1px solid rgba(148, 163, 184, 75); border-radius: 6px;"
            "padding: 2px 9px; font-size: 11px; }"
            "QLineEdit:focus { border-color: #818CF8; }"
        )
        self.event_input.returnPressed.connect(self._add_event)
        in_row.addWidget(self.event_input, 1)

        add_btn = QPushButton("+")
        add_btn.setFixedSize(28, 28)
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #4F46E5; border: none;"
            "border-radius: 6px; font-size: 15px; font-weight: 700; }"
            "QPushButton:hover { background: #6366F1; }"
        )
        add_btn.clicked.connect(self._add_event)
        in_row.addWidget(add_btn)
        a_lay.addLayout(in_row)

        # Compact tag selector pills
        tag_row = QHBoxLayout()
        tag_row.setSpacing(5)
        tag_hint = QLabel("标签:")
        tag_hint.setStyleSheet("color: #64748B; font-size: 10px; background: transparent;")
        tag_row.addWidget(tag_hint)
        for key in TAG_ORDER:
            name, hex_c = TAGS[key]
            btn = QPushButton(f"● {name}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(20)
            btn.clicked.connect(lambda _=False, k=key: self._select_tag(k))
            self._tag_buttons[key] = btn
            tag_row.addWidget(btn)
        tag_row.addStretch()
        a_lay.addLayout(tag_row)
        self._refresh_tag_styles()

        # Scrollable day events
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setMaximumHeight(168)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; }"
            "QScrollBar:vertical { width: 5px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(148,163,184,90); border-radius: 2px; }"
        )
        self._list_widget = QWidget()
        self._list_widget.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 2, 0)
        self._list_layout.setSpacing(5)
        self._scroll.setWidget(self._list_widget)
        a_lay.addWidget(self._scroll)
        root.addWidget(agenda_card)

        # --- Footer: Next Upcoming ---
        self._footer_lbl = QLabel("")
        self._footer_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        root.addWidget(self._footer_lbl)

    def _select_tag(self, key: str) -> None:
        self._active_tag = key
        self._refresh_tag_styles()

    def _refresh_tag_styles(self) -> None:
        for key, btn in self._tag_buttons.items():
            _, hex_c = TAGS[key]
            if key == self._active_tag:
                btn.setStyleSheet(
                    f"QPushButton {{ color: #FFFFFF; background: rgba(51, 65, 85, 240);"
                    f"border: 1px solid {hex_c}; border-radius: 5px; padding: 0 7px; font-size: 10px; font-weight: 600; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ color: {hex_c}; background: rgba(15, 23, 42, 160);"
                    f"border: 1px solid transparent; border-radius: 5px; padding: 0 7px; font-size: 10px; }}"
                    "QPushButton:hover { background: rgba(30, 41, 59, 220); }"
                )

    def _shift_month(self, delta: int) -> None:
        y, m = self._view_year, self._view_month + delta
        if m < 1:
            y -= 1
            m = 12
        elif m > 12:
            y += 1
            m = 1
        self._view_year, self._view_month = y, m
        self.refresh_grid()

    def _jump_today(self) -> None:
        today = date.today()
        self._selected = today
        self._view_year, self._view_month = today.year, today.month
        self.refresh_all()

    def _on_day_clicked(self, day: date) -> None:
        self._selected = day
        self._view_year, self._view_month = day.year, day.month
        self.refresh_all()

    def _add_event(self) -> None:
        txt = self.event_input.text()
        if not txt.strip():
            return
        self._store.add_event(self._selected.isoformat(), txt, tag=self._active_tag)
        self.event_input.clear()
        self.refresh_all()

    def refresh_all(self) -> None:
        self.refresh_grid()
        self.refresh_agenda()
        self.refresh_footer()
        self.layout().activate()
        self.resize(self.width(), self.sizeHint().height())

    def refresh_grid(self) -> None:
        while self._grid.count():
            ch = self._grid.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        self._month_lbl.setText(f"{self._view_year}年 {self._view_month:02d}月")
        today = date.today()
        cal = calendar.Calendar(firstweekday=0)
        month_weeks = cal.monthdatescalendar(self._view_year, self._view_month)
        # Always keep 6 rows or natural weeks; natural weeks keeps height snug
        dots_map = self._store.tags_for_month(self._view_year, self._view_month)
        # Also peek adjacent overflow months for subtle dot accuracy
        for r, week in enumerate(month_weeks):
            for c, d in enumerate(week):
                in_month = d.year == self._view_year and d.month == self._view_month
                iso = d.isoformat()
                cell = _DayCell(
                    day=d,
                    in_month=in_month,
                    is_today=(d == today),
                    is_selected=(d == self._selected),
                    dot_colors=dots_map.get(iso, []),
                    holiday=get_holiday(d),
                )
                cell.clicked.connect(lambda _=False, _d=d: self._on_day_clicked(_d))
                self._grid.addWidget(cell, r, c)

    def refresh_agenda(self) -> None:
        while self._list_layout.count():
            ch = self._list_layout.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        wd = _WEEKDAYS_ZH[self._selected.weekday()]
        today = date.today()
        suffix = " · 今天" if self._selected == today else (" · 明天" if self._selected == today + timedelta(days=1) else "")
        self._day_title_lbl.setText(f"{self._selected.month}月{self._selected.day}日 周{wd}{suffix}")

        hol = get_holiday(self._selected)
        if hol is not None:
            self._holiday_banner.setText(f"{hol.name} · {hol.greeting}")
            self._holiday_banner.show()
        else:
            self._holiday_banner.hide()

        items = self._store.events_for_day(self._selected.isoformat())
        self._day_count_lbl.setText(f"{len(items)} 条")

        if not items:
            empty = QLabel("这天还没有日程，在上方输入回车添加～")
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 8px 2px; background: transparent;")
            self._list_layout.addWidget(empty)
            self._scroll.setFixedHeight(38)
            return

        for ev in items:
            eid = str(ev.get("id") or "")
            title = str(ev.get("title") or "")
            st = str(ev.get("start") or "")
            en = str(ev.get("end") or "")
            tag = str(ev.get("tag") or "normal")
            is_done = bool(ev.get("done"))
            tag_name, hex_c = TAGS.get(tag, TAGS["normal"])

            row = QFrame()
            row.setObjectName("evRow")
            row.setStyleSheet("QFrame#evRow { background: rgba(15, 23, 42, 185); border-radius: 7px; }")
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(0, 0, 6, 0)
            r_lay.setSpacing(7)

            stripe = QFrame()
            stripe.setFixedWidth(4)
            stripe.setStyleSheet(
                f"background: {'#475569' if is_done else hex_c}; border-top-left-radius: 7px; border-bottom-left-radius: 7px;"
            )
            r_lay.addWidget(stripe)

            content = QWidget()
            c_lay = QHBoxLayout(content)
            c_lay.setContentsMargins(2, 6, 0, 6)
            c_lay.setSpacing(6)

            time_txt = f"{st}-{en}" if (st and en) else (st or "全天")
            t_lbl = QLabel(time_txt)
            t_lbl.setStyleSheet(
                f"color: {'#64748B' if is_done else '#CBD5E1'}; "
                "font-family: Consolas, monospace; font-size: 10px; background: transparent;"
            )
            c_lay.addWidget(t_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

            title_btn = QPushButton(title)
            title_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            title_btn.setToolTip(f"{tag_name} · 点击切换完成状态")
            deco = "text-decoration: line-through;" if is_done else ""
            title_btn.setStyleSheet(
                f"QPushButton {{ color: {'#64748B' if is_done else '#F1F5F9'}; background: transparent;"
                f"border: none; text-align: left; font-size: 12px; {deco} }}"
                "QPushButton:hover { color: #FFFFFF; }"
            )
            title_btn.clicked.connect(lambda _=False, _id=eid: (self._store.toggle_done(_id), self.refresh_all()))
            c_lay.addWidget(title_btn, 1)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(20, 20)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet(
                "QPushButton { color: #64748B; background: transparent; border: none; font-size: 14px; }"
                "QPushButton:hover { color: #F87171; }"
            )
            del_btn.clicked.connect(lambda _=False, _id=eid: (self._store.delete_event(_id), self.refresh_all()))
            c_lay.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            r_lay.addWidget(content, 1)
            self._list_layout.addWidget(row)

        self._list_layout.addStretch()
        est_h = min(168, max(42, len(items) * 38 + 6))
        self._scroll.setFixedHeight(est_h)

    def refresh_footer(self) -> None:
        nxt = self._store.next_upcoming()
        total = len(self._store.events)
        if nxt is None:
            self._footer_lbl.setText(f"共 {total} 条日程 · 纯本地存储（data/extensions/schedule/）")
            return
        d_str = str(nxt.get("date") or "")
        today = date.today().isoformat()
        tmr = (date.today() + timedelta(days=1)).isoformat()
        day_lbl = "今天" if d_str == today else ("明天" if d_str == tmr else d_str[5:])
        st = str(nxt.get("start") or "全天")
        title = str(nxt.get("title") or "")
        if len(title) > 18:
            title = title[:17] + "…"
        self._footer_lbl.setText(f"接下来：{day_lbl} {st} {title}")

    def show_on_cursor_screen(self) -> None:
        self.refresh_all()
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
        self.event_input.setFocus()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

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
        p.setPen(QColor(99, 102, 241, 145))
        p.drawRoundedRect(rect, 15, 15)


def register(ctx) -> None:
    store = _ScheduleStore(ctx.data_dir / "events.json")
    holder: Dict[str, object] = {}

    def _open_calendar() -> None:
        win = holder.get("win")
        if not isinstance(win, _CalendarWindow):
            win = _CalendarWindow(store)
            holder["win"] = win
        win.show_on_cursor_screen()

    # Background timer checks today's HH:MM reminders and daily holiday greeting
    timer = QTimer()

    def _check_holiday() -> None:
        hol = store.pop_holiday_greeting_if_due()
        if hol is not None:
            ctx.notify(
                state="completed",
                title=f"{hol.name}快乐",
                message=hol.greeting,
                ttl=14.0,
                show_bubble=True,
                session_id="ext:holiday",
            )

    def _check_due() -> None:
        _check_holiday()
        for ev in store.due_reminders():
            st = str(ev.get("start") or "")
            title = str(ev.get("title") or "")
            ctx.notify(
                state="waiting",
                title="日程提醒",
                message=f"{st} {title}",
                ttl=None,
                show_bubble=True,
                session_id=f"ext:sched:{ev.get('id', '')}",
            )

    QTimer.singleShot(5000, _check_holiday)
    timer.timeout.connect(_check_due)
    timer.start(20000)
    holder["timer"] = timer

    def _shutdown() -> None:
        timer.stop()
        win = holder.get("win")
        if isinstance(win, _CalendarWindow):
            win.close()

    ctx.register_menu_action("日程日历", _open_calendar)
    ctx.on_shutdown(_shutdown)
