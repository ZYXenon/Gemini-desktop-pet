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

from PySide6.QtCore import QDate, QPoint, QRectF, QTime, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCalendarWidget,
    QCheckBox,
    QDateEdit,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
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
_BDAY_RE = re.compile(r"^\s*(\d{1,2})\s*(?:[-/.月])\s*(\d{1,2})\s*日?\s+(.+)$")
_BDAY_NAME_FIRST_RE = re.compile(r"^\s*(\S+)\s+(\d{1,2})\s*(?:[-/.月])\s*(\d{1,2})\s*日?(?:\s+(.+))?$")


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
        self.birthdays: List[dict] = []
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
                if isinstance(raw.get("birthdays"), list):
                    self.birthdays = [b for b in raw["birthdays"] if isinstance(b, dict)]
                self.last_holiday_greeted = str(raw.get("last_holiday_greeted") or "")
        except Exception:
            pass

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {
                        "events": self.events,
                        "birthdays": self.birthdays,
                        "last_holiday_greeted": self.last_holiday_greeted,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    @staticmethod
    def parse_birthday(raw_text: str) -> Optional[tuple[int, int, str, str]]:
        """Parse `小明 5.12 [备注]`, `05-12 小明 [备注]`, or `5月12日 小明` -> (month, day, name, note)."""
        s = " ".join(str(raw_text or "").split())
        m_nf = _BDAY_NAME_FIRST_RE.match(s)
        if m_nf:
            name = m_nf.group(1)[:24]
            month, day = int(m_nf.group(2)), int(m_nf.group(3))
            note = (m_nf.group(4) or "").strip()[:60]
        else:
            m = _BDAY_RE.match(s)
            if not m:
                return None
            month, day = int(m.group(1)), int(m.group(2))
            rest = m.group(3).strip()
            if not rest:
                return None
            parts = rest.split(" ", 1)
            name = parts[0][:24]
            note = parts[1][:60] if len(parts) > 1 else ""
        try:
            # Validate against leap year 2024 so 2-29 is accepted
            date(2024, month, day)
        except ValueError:
            return None
        return month, day, name, note

    def add_birthday(self, raw_text: str) -> Optional[dict]:
        parsed = self.parse_birthday(raw_text)
        if parsed is None:
            return None
        month, day, name, note = parsed
        item = {
            "id": uuid.uuid4().hex[:8],
            "name": name,
            "month": month,
            "day": day,
            "note": note,
            "greeted_year": 0,
        }
        self.birthdays.append(item)
        self.save()
        return item

    def delete_birthday(self, bid: str) -> None:
        self.birthdays = [b for b in self.birthdays if b.get("id") != bid]
        self.save()

    @staticmethod
    def _next_occurrence(month: int, day: int, year: int) -> date:
        if month == 2 and day == 29 and not calendar.isleap(year):
            return date(year, 2, 28)
        return date(year, month, day)

    def birthdays_for_date(self, target: date) -> List[dict]:
        hits = []
        for b in self.birthdays:
            try:
                occ = self._next_occurrence(int(b["month"]), int(b["day"]), target.year)
            except Exception:
                continue
            if occ == target:
                hits.append(b)
        return hits

    def days_until_birthday(self, b: dict, today: Optional[date] = None) -> int:
        ref = today or date.today()
        m, d = int(b.get("month", 1)), int(b.get("day", 1))
        occ = self._next_occurrence(m, d, ref.year)
        if occ < ref:
            occ = self._next_occurrence(m, d, ref.year + 1)
        return (occ - ref).days

    def sorted_birthdays(self, today: Optional[date] = None) -> List[tuple[int, dict]]:
        ref = today or date.today()
        items = [(self.days_until_birthday(b, ref), b) for b in self.birthdays]
        items.sort(key=lambda x: (x[0], int(x[1].get("month", 1)), int(x[1].get("day", 1))))
        return items

    def pop_due_birthdays(self, today: Optional[date] = None) -> List[dict]:
        """Return friends whose birthday is today and haven't been greeted this year."""
        ref = today or date.today()
        due: List[dict] = []
        changed = False
        for b in self.birthdays_for_date(ref):
            if int(b.get("greeted_year") or 0) != ref.year:
                b["greeted_year"] = ref.year
                due.append(b)
                changed = True
        if changed:
            self.save()
        return due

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

    def add_event(
        self,
        day_iso: str,
        raw_text: str,
        tag: str = "normal",
        start: str = "",
        end: str = "",
    ) -> Optional[dict]:
        p_start, p_end, title = self.parse_input(raw_text)
        if not title:
            return None
        final_start = start or p_start
        final_end = (end or p_end) if final_start else ""
        ev = {
            "id": uuid.uuid4().hex[:8],
            "date": day_iso,
            "start": final_start,
            "end": final_end,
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

    def get_event(self, event_id: str) -> Optional[dict]:
        for e in self.events:
            if e.get("id") == event_id:
                return e
        return None

    def update_event(
        self,
        event_id: str,
        day_iso: str,
        title: str,
        tag: str,
        start: str = "",
        end: str = "",
    ) -> Optional[dict]:
        clean_title = " ".join(str(title or "").split())[:80]
        if not clean_title:
            return None
        for e in self.events:
            if e.get("id") != event_id:
                continue
            old_date = str(e.get("date") or "")
            old_start = str(e.get("start") or "")
            e["date"] = day_iso
            e["title"] = clean_title
            e["tag"] = tag if tag in TAGS else "normal"
            e["start"] = start
            e["end"] = end if start else ""
            if old_date != day_iso or old_start != start:
                e["reminded_date"] = ""
            self.save()
            return e
        return None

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
        birthdays: Optional[List[dict]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.day = day
        self._in_month = in_month
        self._is_today = is_today
        self._is_selected = is_selected
        self._dot_colors = dot_colors
        self._holiday = holiday
        self._birthdays = birthdays or []
        self._hovered = False
        self.setFixedSize(50, 48)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        tips = []
        if holiday is not None:
            tips.append(f"{holiday.name} · {holiday.greeting}")
        for b in self._birthdays:
            note = f"（{b['note']}）" if b.get("note") else ""
            tips.append(f"🎂 {b.get('name', '')} 生日{note}")
        if tips:
            self.setToolTip("\n".join(tips))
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

        has_sub = (self._holiday is not None) or bool(self._birthdays)
        p.setFont(QFont("Microsoft YaHei UI", 10, weight))
        p.setPen(txt_color)
        num_y = 2 if has_sub else 6
        num_rect = QRectF(0, num_y, self.width(), 20)
        p.drawText(num_rect, Qt.AlignmentFlag.AlignCenter, str(self.day.day))

        # Holiday / Birthday short label
        if has_sub:
            p.setFont(QFont("Microsoft YaHei UI", 7, QFont.Weight.DemiBold))
            if self._holiday is not None:
                sub_txt = self._holiday.name
                hc = QColor("#FDE68A") if self._is_selected else (QColor("#64748B") if not self._in_month else QColor("#FB7185" if self._holiday.major else "#FBBF24"))
            else:
                bname = str(self._birthdays[0].get("name") or "")
                sub_txt = f"{bname[:2]}生日" if len(self._birthdays) == 1 else f"{len(self._birthdays)}人生日"
                hc = QColor("#FCE7F3") if self._is_selected else (QColor("#64748B") if not self._in_month else QColor("#F472B6"))
            p.setPen(hc)
            p.drawText(QRectF(1, 21, self.width() - 2, 14), Qt.AlignmentFlag.AlignCenter, sub_txt)

        # Event indicator dots (up to 3; add pink dot if holiday+birthday coincide)
        dots = list(self._dot_colors[:3])
        if self._holiday is not None and self._birthdays and "#F472B6" not in dots:
            dots = (["#F472B6"] + dots)[:3]
        if dots:
            gap = 7.0
            start_x = self.width() / 2.0 - (len(dots) - 1) * gap / 2.0
            p.setPen(Qt.PenStyle.NoPen)
            for idx, hex_c in enumerate(dots):
                p.setBrush(QColor("#FFFFFF") if self._is_selected else QColor(hex_c))
                p.drawEllipse(QRectF(start_x + idx * gap - 2.2, 37.5, 4.4, 4.4))


def _hhmm_to_min(hhmm: str) -> Optional[int]:
    try:
        parts = hhmm.strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except Exception:
        return None
    return None


def layout_timed_events(events: List[dict]) -> List[tuple[dict, int, int, int, int]]:
    """Assign parallel columns to overlapping timed events (Google Calendar style).

    Returns list of `(event, start_min, end_min, col_idx, total_cols)`.
    Events missing `end` (or with `end <= start`) default to 60 min visual duration.
    """
    parsed: List[tuple[int, int, dict]] = []
    for ev in events:
        sm = _hhmm_to_min(str(ev.get("start") or ""))
        if sm is None:
            continue
        em = _hhmm_to_min(str(ev.get("end") or ""))
        if em is None or em <= sm:
            em = min(1440, sm + 60)
        parsed.append((sm, em, ev))
    if not parsed:
        return []

    parsed.sort(key=lambda x: (x[0], -(x[1] - x[0])))

    # Partition into connected overlap clusters
    clusters: List[List[tuple[int, int, dict]]] = []
    cur_cluster: List[tuple[int, int, dict]] = []
    cur_end = -1
    for item in parsed:
        sm, em, _ = item
        if not cur_cluster:
            cur_cluster = [item]
            cur_end = em
        elif sm < cur_end:
            cur_cluster.append(item)
            cur_end = max(cur_end, em)
        else:
            clusters.append(cur_cluster)
            cur_cluster = [item]
            cur_end = em
    if cur_cluster:
        clusters.append(cur_cluster)

    result: List[tuple[dict, int, int, int, int]] = []
    for cl in clusters:
        col_ends: List[int] = []
        placed: List[tuple[dict, int, int, int]] = []
        for sm, em, ev in cl:
            assigned = -1
            for ci, ce in enumerate(col_ends):
                if ce <= sm:
                    assigned = ci
                    col_ends[ci] = em
                    break
            if assigned < 0:
                assigned = len(col_ends)
                col_ends.append(em)
            placed.append((ev, sm, em, assigned))
        total_cols = max(1, len(col_ends))
        for ev, sm, em, ci in placed:
            result.append((ev, sm, em, ci, total_cols))
    return result


_ARROW_UP_URL = Path(__file__).with_name("arrow_up.svg").as_posix()
_ARROW_DOWN_URL = Path(__file__).with_name("arrow_down.svg").as_posix()
_PICKER_CSS = (
    "QDateEdit, QTimeEdit { color: #F1F5F9; background: rgba(15, 23, 42, 235);"
    "border: 1px solid rgba(148, 163, 184, 90); border-radius: 5px;"
    "padding: 1px 4px 1px 6px; font-size: 11px; }"
    "QDateEdit:disabled, QTimeEdit:disabled { color: #475569; background: rgba(15, 23, 42, 110); border-color: rgba(71, 85, 105, 70); }"
    "QDateEdit::drop-down { width: 16px; border: none; border-left: 1px solid rgba(148, 163, 184, 65);"
    "background: rgba(51, 65, 85, 210); border-top-right-radius: 4px; border-bottom-right-radius: 4px; }"
    "QDateEdit::drop-down:hover { background: rgba(79, 70, 229, 225); }"
    f"QDateEdit::down-arrow {{ image: url({_ARROW_DOWN_URL}); width: 8px; height: 5px; }}"
    "QTimeEdit::up-button, QTimeEdit::down-button { width: 16px; background: rgba(51, 65, 85, 220);"
    "border: none; border-left: 1px solid rgba(148, 163, 184, 65); }"
    "QTimeEdit::up-button { border-top-right-radius: 4px; border-bottom: 1px solid rgba(148, 163, 184, 45); }"
    "QTimeEdit::down-button { border-bottom-right-radius: 4px; }"
    "QTimeEdit::up-button:hover, QTimeEdit::down-button:hover { background: rgba(79, 70, 229, 235); }"
    "QTimeEdit::up-button:disabled, QTimeEdit::down-button:disabled { background: rgba(30, 41, 59, 100); }"
    f"QTimeEdit::up-arrow {{ image: url({_ARROW_UP_URL}); width: 8px; height: 5px; }}"
    f"QTimeEdit::down-arrow {{ image: url({_ARROW_DOWN_URL}); width: 8px; height: 5px; }}"
)


_CALENDAR_POPUP_CSS = (
    "QCalendarWidget QWidget { background: #181C2E; color: #E2E8F0; alternate-background-color: #1E243B; }"
    "QCalendarWidget QWidget#qt_calendar_navigationbar { background: #312E81; padding: 2px 4px; }"
    "QCalendarWidget QToolButton { color: #F8FAFC; background: transparent; border: none;"
    "border-radius: 4px; padding: 2px 6px; font-size: 11px; font-weight: 600; }"
    "QCalendarWidget QToolButton:hover { background: rgba(99, 102, 241, 180); }"
    "QCalendarWidget QToolButton::menu-indicator { image: none; width: 0px; }"
    "QCalendarWidget QMenu { background: #181C2E; color: #F8FAFC; border: 1px solid #4338CA; }"
    "QCalendarWidget QSpinBox { color: #F8FAFC; background: #0F172A; border: 1px solid #4338CA; border-radius: 3px; }"
    "QCalendarWidget QAbstractItemView:enabled { background: #14192B; color: #E2E8F0;"
    "selection-background-color: #4F46E5; selection-color: #FFFFFF; font-size: 11px; outline: 0; }"
    "QCalendarWidget QAbstractItemView:disabled { color: #475569; }"
)


def _style_date_popup(date_edit: QDateEdit) -> None:
    """Fix elided '...' weekday headers and apply matching dark theme to QDateEdit popup."""
    cal = date_edit.calendarWidget()
    if cal is None:
        return
    cal.setGridVisible(False)
    cal.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
    cal.setHorizontalHeaderFormat(QCalendarWidget.HorizontalHeaderFormat.SingleLetterDayNames)
    cal.setMinimumSize(256, 212)
    cal.setStyleSheet(_CALENDAR_POPUP_CSS)
    from PySide6.QtGui import QTextCharFormat

    # Softly tint weekend columns (Sat/Sun) in rose instead of glaring red
    wknd_fmt = QTextCharFormat()
    wknd_fmt.setForeground(QColor("#FDA4AF"))
    cal.setWeekdayTextFormat(Qt.DayOfWeek.Saturday, wknd_fmt)
    cal.setWeekdayTextFormat(Qt.DayOfWeek.Sunday, wknd_fmt)
    hdr_fmt = QTextCharFormat()
    hdr_fmt.setForeground(QColor("#94A3B8"))
    hdr_fmt.setBackground(QColor("#1E243B"))
    cal.setHeaderTextFormat(hdr_fmt)
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QToolButton

    for obj_name, glyph in (("qt_calendar_prevmonth", "‹"), ("qt_calendar_nextmonth", "›")):
        tb = cal.findChild(QToolButton, obj_name)
        if tb is not None:
            tb.setIcon(QIcon())
            tb.setText(glyph)
            tb.setStyleSheet(
                "QToolButton { color: #F8FAFC; background: transparent; border: none;"
                "border-radius: 4px; padding: 0px 8px; font-size: 16px; font-weight: 700; }"
                "QToolButton:hover { background: rgba(99, 102, 241, 180); }"
            )


class _SmartTimeEdit(QFrame):
    """Manual-friendly HH:mm time input (supports `14:00`, `14：00`, `1400`, `9:30`, `9`)
    paired with inverted ▲/▼ chevron buttons (▲ decreases, ▼ increases).
    """

    editingFinished = Signal()

    def __init__(self, initial_time: QTime, parent=None) -> None:
        super().__init__(parent)
        self._time = initial_time if initial_time.isValid() else QTime(9, 0)
        self._enabled = True
        self.setObjectName("smartTime")
        self.setFixedWidth(68)
        self._apply_style(True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._edit = QLineEdit(self._time.toString("HH:mm"))
        self._edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._edit.setMaxLength(5)
        self._edit.setStyleSheet(
            "QLineEdit { color: #F1F5F9; background: transparent; border: none;"
            "padding: 0 2px; font-family: Consolas, monospace; font-size: 11px; }"
            "QLineEdit:disabled { color: #475569; }"
        )
        self._edit.editingFinished.connect(self._commit_text)
        lay.addWidget(self._edit, 1)

        btns = QWidget()
        btns.setFixedWidth(17)
        b_lay = QVBoxLayout(btns)
        b_lay.setContentsMargins(0, 0, 0, 0)
        b_lay.setSpacing(0)

        self._up_btn = QPushButton()
        self._up_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._up_btn.setToolTip("减少时间")
        self._up_btn.setStyleSheet(
            "QPushButton { background: rgba(51, 65, 85, 220); border: none;"
            "border-left: 1px solid rgba(148, 163, 184, 65);"
            "border-bottom: 1px solid rgba(148, 163, 184, 45);"
            "border-top-right-radius: 4px;"
            f"image: url({_ARROW_UP_URL}); padding: 3px; }}"
            "QPushButton:hover { background: rgba(79, 70, 229, 235); }"
            "QPushButton:disabled { background: rgba(30, 41, 59, 100); }"
        )
        self._up_btn.clicked.connect(lambda: self.stepBy(-1))
        b_lay.addWidget(self._up_btn, 1)

        self._down_btn = QPushButton()
        self._down_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._down_btn.setToolTip("增加时间")
        self._down_btn.setStyleSheet(
            "QPushButton { background: rgba(51, 65, 85, 220); border: none;"
            "border-left: 1px solid rgba(148, 163, 184, 65);"
            "border-bottom-right-radius: 4px;"
            f"image: url({_ARROW_DOWN_URL}); padding: 3px; }}"
            "QPushButton:hover { background: rgba(79, 70, 229, 235); }"
            "QPushButton:disabled { background: rgba(30, 41, 59, 100); }"
        )
        self._down_btn.clicked.connect(lambda: self.stepBy(1))
        b_lay.addWidget(self._down_btn, 1)

        lay.addWidget(btns)

    def _apply_style(self, enabled: bool) -> None:
        if enabled:
            self.setStyleSheet(
                "QFrame#smartTime { background: rgba(15, 23, 42, 235);"
                "border: 1px solid rgba(148, 163, 184, 90); border-radius: 5px; }"
            )
        else:
            self.setStyleSheet(
                "QFrame#smartTime { background: rgba(15, 23, 42, 110);"
                "border: 1px solid rgba(71, 85, 105, 70); border-radius: 5px; }"
            )

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        self._enabled = bool(enabled)
        self._edit.setEnabled(self._enabled)
        self._up_btn.setEnabled(self._enabled)
        self._down_btn.setEnabled(self._enabled)
        self._apply_style(self._enabled)

    def setStyleSheet(self, style: str) -> None:  # noqa: N802
        # Ignore external QTimeEdit QSS overrides so inner layout stays crisp
        if "QFrame#smartTime" in style:
            super().setStyleSheet(style)

    @staticmethod
    def parse_time_text(raw: str) -> Optional[QTime]:
        s = raw.strip().replace("：", ":").replace(".", ":")
        if not s:
            return None
        if ":" in s:
            parts = s.split(":", 1)
            if not (parts[0].isdigit() and parts[1].isdigit()):
                return None
            h, m = int(parts[0]), int(parts[1])
        elif s.isdigit():
            if len(s) <= 2:
                h, m = int(s), 0
            elif len(s) == 3:
                h, m = int(s[0]), int(s[1:])
            elif len(s) == 4:
                h, m = int(s[:2]), int(s[2:])
            else:
                return None
        else:
            return None
        if 0 <= h <= 23 and 0 <= m <= 59:
            return QTime(h, m)
        return None

    def _commit_text(self) -> None:
        parsed = self.parse_time_text(self._edit.text())
        if parsed is not None:
            self._time = parsed
        self._edit.setText(self._time.toString("HH:mm"))
        self.editingFinished.emit()

    def time(self) -> QTime:
        parsed = self.parse_time_text(self._edit.text())
        if parsed is not None:
            self._time = parsed
        return QTime(self._time)

    def setTime(self, t: QTime) -> None:  # noqa: N802
        if t.isValid():
            self._time = QTime(t.hour(), t.minute())
            self._edit.setText(self._time.toString("HH:mm"))

    def stepBy(self, delta_dir: int) -> None:  # noqa: N802
        """delta_dir < 0 (▲ button) decreases time; delta_dir > 0 (▼ button) increases time."""
        # Step minutes by 15 if cursor is after ':', else step hours by 1
        cur_pos = self._edit.cursorPosition()
        txt = self._edit.text()
        colon = txt.find(":")
        in_minutes = self._edit.hasFocus() and colon >= 0 and cur_pos > colon
        secs = (15 * 60 if in_minutes else 3600) * (1 if delta_dir > 0 else -1)
        cur = self.time()
        self.setTime(cur.addSecs(secs))
        self.editingFinished.emit()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self._enabled:
            event.ignore()
            return
        dy = event.angleDelta().y()
        if dy > 0:
            self.stepBy(-1)  # wheel up matches ▲ -> decrease
        elif dy < 0:
            self.stepBy(1)   # wheel down matches ▼ -> increase
        event.accept()


def _show_event_context_menu(
    parent: QWidget,
    global_pos: QPoint,
    is_done: bool,
    on_edit,
    on_toggle,
    on_delete,
) -> None:
    menu = QMenu(parent)
    menu.setStyleSheet(
        "QMenu { background: #181C2E; color: #F1F5F9; border: 1px solid #4338CA;"
        "border-radius: 8px; padding: 4px; }"
        "QMenu::item { padding: 5px 16px; border-radius: 5px; font-size: 11px; }"
        "QMenu::item:selected { background: #3730A3; color: #FFFFFF; }"
        "QMenu::separator { height: 1px; background: rgba(148,163,184,55); margin: 3px 6px; }"
    )
    edit_act = QAction("编辑", menu)
    edit_act.triggered.connect(on_edit)
    menu.addAction(edit_act)

    done_act = QAction("取消完成" if is_done else "标记完成", menu)
    done_act.triggered.connect(on_toggle)
    menu.addAction(done_act)

    menu.addSeparator()

    del_act = QAction("删除", menu)
    del_act.triggered.connect(on_delete)
    menu.addAction(del_act)
    menu.exec(global_pos)


class _EventEditDialog(QDialog):
    """Compact dark dialog for editing an existing schedule event."""

    def __init__(self, event: dict, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑日程")
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(332)
        self._event = event
        self._tag = str(event.get("tag") or "normal")
        if self._tag not in TAGS:
            self._tag = "normal"
        self._tag_btns: Dict[str, QPushButton] = {}
        self.result_payload: Optional[dict] = None
        self._drag_offset: Optional[QPoint] = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        head = QHBoxLayout()
        title_lbl = QLabel("✦ 编辑日程")
        title_lbl.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 13px; background: transparent;")
        head.addWidget(title_lbl)
        head.addStretch()
        x_btn = QPushButton("×")
        x_btn.setFixedSize(22, 22)
        x_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        x_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 15px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        x_btn.clicked.connect(self.reject)
        head.addWidget(x_btn)
        root.addLayout(head)

        self.title_edit = QLineEdit(str(self._event.get("title") or ""))
        self.title_edit.setPlaceholderText("日程标题…")
        self.title_edit.setFixedHeight(30)
        self.title_edit.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: rgba(15, 23, 42, 235);"
            "border: 1px solid rgba(129, 140, 248, 120); border-radius: 6px;"
            "padding: 2px 9px; font-size: 12px; }"
            "QLineEdit:focus { border-color: #818CF8; }"
        )
        self.title_edit.returnPressed.connect(self._on_save)
        root.addWidget(self.title_edit)

        picker_css = _PICKER_CSS
        dt_row = QHBoxLayout()
        dt_row.setSpacing(6)
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_edit.setFixedHeight(25)
        self.date_edit.setStyleSheet(picker_css)
        raw_d = str(self._event.get("date") or date.today().isoformat())
        try:
            pd = date.fromisoformat(raw_d)
        except ValueError:
            pd = date.today()
        self.date_edit.setDate(QDate(pd.year, pd.month, pd.day))
        _style_date_popup(self.date_edit)
        dt_row.addWidget(self.date_edit)

        st_raw = str(self._event.get("start") or "")
        en_raw = str(self._event.get("end") or "")
        is_allday = not st_raw
        self.allday_cb = QCheckBox("整天")
        self.allday_cb.setChecked(is_allday)
        self.allday_cb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.allday_cb.setStyleSheet(
            "QCheckBox { color: #CBD5E1; font-size: 11px; background: transparent; spacing: 4px; }"
            "QCheckBox::indicator { width: 14px; height: 14px; border-radius: 3px;"
            "border: 1px solid rgba(148,163,184,150); background: rgba(15,23,42,220); }"
            "QCheckBox::indicator:checked { background: #6366F1; border-color: #818CF8; }"
        )
        self.allday_cb.toggled.connect(self._on_allday)
        dt_row.addWidget(self.allday_cb)
        dt_row.addStretch()
        root.addLayout(dt_row)

        tm_row = QHBoxLayout()
        tm_row.setSpacing(6)
        t_lbl = QLabel("时间:")
        t_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        tm_row.addWidget(t_lbl)

        sm = _hhmm_to_min(st_raw)
        em = _hhmm_to_min(en_raw)
        qst = QTime(sm // 60, sm % 60) if sm is not None else QTime(9, 0)
        qen = QTime(em // 60, em % 60) if em is not None else qst.addSecs(3600)

        self.start_edit = _SmartTimeEdit(qst)
        self.start_edit.setFixedHeight(25)
        self.start_edit.setFixedWidth(68)
        self.start_edit.setStyleSheet(picker_css)
        self.start_edit.setEnabled(not is_allday)
        self.start_edit.editingFinished.connect(lambda: self._sync_end(self.start_edit.time()))
        tm_row.addWidget(self.start_edit)

        sep = QLabel("-")
        sep.setStyleSheet("color: #64748B; font-size: 11px; background: transparent;")
        tm_row.addWidget(sep)

        self.end_edit = _SmartTimeEdit(qen)
        self.end_edit.setFixedHeight(25)
        self.end_edit.setFixedWidth(68)
        self.end_edit.setStyleSheet(picker_css)
        self.end_edit.setEnabled(not is_allday)
        tm_row.addWidget(self.end_edit)
        tm_row.addStretch()
        root.addLayout(tm_row)

        tag_row = QHBoxLayout()
        tag_row.setSpacing(5)
        tl = QLabel("标签:")
        tl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        tag_row.addWidget(tl)
        for key in TAG_ORDER:
            nm, _ = TAGS[key]
            b = QPushButton(f"● {nm}")
            b.setFixedHeight(22)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._pick_tag(k))
            self._tag_btns[key] = b
            tag_row.addWidget(b)
        tag_row.addStretch()
        root.addLayout(tag_row)
        self._refresh_tags()

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("取消")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setFixedHeight(28)
        cancel_btn.setStyleSheet(
            "QPushButton { color: #CBD5E1; background: rgba(51, 65, 85, 220); border: none;"
            "border-radius: 6px; padding: 0 14px; font-size: 11px; }"
            "QPushButton:hover { background: rgba(71, 85, 105, 240); }"
        )
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        save_btn = QPushButton("保存")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setFixedHeight(28)
        save_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #4F46E5; border: none;"
            "border-radius: 6px; padding: 0 16px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #6366F1; }"
        )
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

        QTimer.singleShot(0, lambda: (self.title_edit.setFocus(), self.title_edit.selectAll()))

    def _on_allday(self, checked: bool) -> None:
        self.start_edit.setEnabled(not checked)
        self.end_edit.setEnabled(not checked)

    def _sync_end(self, t: QTime) -> None:
        if self.end_edit.time() <= t:
            self.end_edit.setTime(t.addSecs(3600))

    def _pick_tag(self, key: str) -> None:
        self._tag = key
        self._refresh_tags()

    def _refresh_tags(self) -> None:
        for key, btn in self._tag_btns.items():
            _, hex_c = TAGS[key]
            if key == self._tag:
                btn.setStyleSheet(
                    f"QPushButton {{ color: #FFFFFF; background: rgba(51, 65, 85, 240);"
                    f"border: 1px solid {hex_c}; border-radius: 5px; padding: 0 7px; font-size: 10px; font-weight: 600; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ color: {hex_c}; background: rgba(15, 23, 42, 160);"
                    "border: 1px solid transparent; border-radius: 5px; padding: 0 7px; font-size: 10px; }"
                    "QPushButton:hover { background: rgba(30, 41, 59, 220); }"
                )

    def _on_save(self) -> None:
        txt = self.title_edit.text().strip()
        if not txt:
            self.title_edit.setFocus()
            return
        qd = self.date_edit.date()
        day_iso = date(qd.year(), qd.month(), qd.day()).isoformat()
        if self.allday_cb.isChecked():
            st, en = "", ""
        else:
            st = self.start_edit.time().toString("HH:mm")
            en = self.end_edit.time().toString("HH:mm")
        self.result_payload = {
            "date": day_iso,
            "title": txt,
            "tag": self._tag,
            "start": st,
            "end": en,
        }
        self.accept()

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
        p.setBrush(QColor(18, 22, 38, 248))
        p.setPen(QColor(129, 140, 248, 175))
        p.drawRoundedRect(rect, 14, 14)


class _DayTimelineCanvas(QWidget):
    """24-hour vertical grid painting hour lines, 'now' marker, and parallel event blocks."""

    toggled = Signal(str)
    deleted = Signal(str)
    edit_requested = Signal(str)

    HOUR_HEIGHT = 44
    AXIS_W = 42
    RIGHT_PAD = 6

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._is_today = False
        self._blocks: List[QFrame] = []
        self.setMinimumWidth(270)
        self.setFixedHeight(24 * self.HOUR_HEIGHT + 16)

    def set_events(self, timed_events: List[dict], is_today: bool) -> None:
        self._is_today = is_today
        for b in self._blocks:
            b.hide()
            b.setParent(None)
            b.deleteLater()
        self._blocks.clear()

        placed = layout_timed_events(timed_events)
        usable_w = max(120, self.width() - self.AXIS_W - self.RIGHT_PAD)
        top_pad = 8

        for ev, sm, em, col_idx, total_cols in placed:
            eid = str(ev.get("id") or "")
            title = str(ev.get("title") or "")
            st = str(ev.get("start") or "")
            en = str(ev.get("end") or "")
            tag = str(ev.get("tag") or "normal")
            is_done = bool(ev.get("done"))
            tag_name, hex_c = TAGS.get(tag, TAGS["normal"])

            y1 = top_pad + int(round((sm / 60.0) * self.HOUR_HEIGHT))
            y2 = top_pad + int(round((em / 60.0) * self.HOUR_HEIGHT))
            h = max(24, y2 - y1 - 2)
            col_w = usable_w / float(total_cols)
            x = self.AXIS_W + int(round(col_idx * col_w)) + 1
            w = max(44, int(round(col_w)) - 4)

            block = QFrame(self)
            block.setObjectName("tlBlock")
            c = QColor("#475569" if is_done else hex_c)
            bg_a = 70 if is_done else 92
            bd_a = 120 if is_done else 225
            block.setStyleSheet(
                f"QFrame#tlBlock {{ background: rgba({c.red()}, {c.green()}, {c.blue()}, {bg_a});"
                f"border-left: 3px solid rgba({c.red()}, {c.green()}, {c.blue()}, {bd_a});"
                f"border-radius: 6px; }}"
            )
            block.setGeometry(x, y1 + 1, w, h)
            time_str = f"{st}-{en}" if en else st
            block.setToolTip(f"{time_str} · {title}（{tag_name}）\n点击切换完成状态")
            block.setCursor(Qt.CursorShape.PointingHandCursor)

            b_lay = QVBoxLayout(block)
            b_lay.setContentsMargins(6, 3, 4, 2)
            b_lay.setSpacing(1)

            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            head.setSpacing(2)
            t_lbl = QLabel(time_str if w >= 88 else st)
            t_lbl.setStyleSheet(
                f"color: {'#94A3B8' if is_done else '#E2E8F0'}; font-family: Consolas, monospace;"
                "font-size: 9px; font-weight: 600; background: transparent; border: none;"
            )
            t_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            head.addWidget(t_lbl)
            head.addStretch()

            del_b = QPushButton("×")
            del_b.setFixedSize(14, 14)
            del_b.setCursor(Qt.CursorShape.PointingHandCursor)
            del_b.setStyleSheet(
                "QPushButton { color: #CBD5E1; background: transparent; border: none; font-size: 11px; }"
                "QPushButton:hover { color: #FDA4AF; }"
            )
            del_b.clicked.connect(lambda _=False, _id=eid: self.deleted.emit(_id))
            head.addWidget(del_b)
            b_lay.addLayout(head)

            deco = "text-decoration: line-through;" if is_done else ""
            title_lbl = QLabel(title)
            title_lbl.setWordWrap(True)
            title_lbl.setStyleSheet(
                f"color: {'#94A3B8' if is_done else '#FFFFFF'}; font-size: 10px;"
                f"font-weight: 600; background: transparent; border: none; {deco}"
            )
            title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            b_lay.addWidget(title_lbl)
            b_lay.addStretch()

            def _mouse_ev(ev_obj, _id=eid, _done=is_done, _blk=block) -> None:
                if ev_obj.button() == Qt.MouseButton.LeftButton:
                    self.toggled.emit(_id)
                elif ev_obj.button() == Qt.MouseButton.RightButton:
                    _show_event_context_menu(
                        _blk,
                        ev_obj.globalPosition().toPoint(),
                        _done,
                        on_edit=lambda _=False, i=_id: self.edit_requested.emit(i),
                        on_toggle=lambda _=False, i=_id: self.toggled.emit(i),
                        on_delete=lambda _=False, i=_id: self.deleted.emit(i),
                    )

            block.setToolTip(f"{time_str} · {title}（{tag_name}）\n左键切换完成 · 右键编辑/删除")
            block.mouseReleaseEvent = _mouse_ev
            block.show()
            self._blocks.append(block)

        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # Re-emit width changes cleanly by parent if needed

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        top_pad = 8
        w = self.width()
        p.fillRect(self.rect(), QColor(12, 18, 34, 235))

        axis_font = QFont("Consolas", 8)
        p.setFont(axis_font)

        for hr in range(25):
            y = top_pad + hr * self.HOUR_HEIGHT
            if hr < 24:
                p.setPen(QColor("#64748B"))
                p.drawText(QRectF(0, y - 7, self.AXIS_W - 6, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{hr:02d}:00")
            p.setPen(QPen(QColor(148, 163, 184, 42), 1))
            p.drawLine(self.AXIS_W, y, w - self.RIGHT_PAD, y)
            if hr < 24:
                half_y = y + self.HOUR_HEIGHT // 2
                p.setPen(QPen(QColor(148, 163, 184, 22), 1, Qt.PenStyle.DashLine))
                p.drawLine(self.AXIS_W, half_y, w - self.RIGHT_PAD, half_y)

        # Current time rose marker line when viewing today
        if self._is_today:
            now = datetime.now()
            mins = now.hour * 60 + now.minute
            ny = top_pad + (mins / 60.0) * self.HOUR_HEIGHT
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FB7185"))
            p.drawEllipse(QRectF(self.AXIS_W - 4, ny - 4, 8, 8))
            p.setPen(QPen(QColor("#FB7185"), 1.5))
            p.drawLine(self.AXIS_W, int(ny), w - self.RIGHT_PAD, int(ny))


class _DayTimelineDrawer(QFrame):
    """Side-by-side day schedule drawer with pinned All-Day strip + 24h parallel timeline."""

    closed = Signal()
    toggled = Signal(str)
    deleted = Signal(str)
    edit_requested = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("tlDrawer")
        self.setFixedWidth(328)
        self.setStyleSheet(
            "QFrame#tlDrawer { background: rgba(20, 26, 44, 210);"
            "border: 1px solid rgba(99, 102, 241, 80); border-radius: 11px; }"
        )
        self._last_day: Optional[date] = None
        self._last_timed: List[dict] = []
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(7)

        head = QHBoxLayout()
        self._title_lbl = QLabel("")
        self._title_lbl.setStyleSheet("color: #F8FAFC; font-size: 12px; font-weight: 700; background: transparent; border: none;")
        head.addWidget(self._title_lbl)
        head.addStretch()
        self._count_lbl = QLabel("")
        self._count_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent; border: none;")
        head.addWidget(self._count_lbl)

        close_btn = QPushButton("×")
        close_btn.setFixedSize(20, 20)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("收起当日时间表")
        close_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 15px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        close_btn.clicked.connect(self.closed.emit)
        head.addWidget(close_btn)
        lay.addLayout(head)

        # --- Dedicated Pinned All-Day Section at Top ---
        self._allday_box = QFrame()
        self._allday_box.setObjectName("alldayBox")
        self._allday_box.setStyleSheet(
            "QFrame#alldayBox { background: rgba(15, 23, 42, 175);"
            "border: 1px solid rgba(148, 163, 184, 55); border-radius: 7px; }"
        )
        ad_lay = QVBoxLayout(self._allday_box)
        ad_lay.setContentsMargins(7, 5, 7, 5)
        ad_lay.setSpacing(4)
        ad_head = QLabel("整天日程")
        ad_head.setStyleSheet("color: #94A3B8; font-size: 9px; font-weight: 600; background: transparent; border: none;")
        ad_lay.addWidget(ad_head)
        self._allday_items_layout = QVBoxLayout()
        self._allday_items_layout.setSpacing(3)
        ad_lay.addLayout(self._allday_items_layout)
        self._allday_box.hide()
        lay.addWidget(self._allday_box)

        # --- Scrollable 24h Parallel Timeline ---
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setMinimumHeight(340)
        self._scroll.setStyleSheet(
            "QScrollArea { background: rgb(12, 18, 34); border-radius: 8px; }"
            "QScrollBar:vertical { width: 5px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(148,163,184,95); border-radius: 2px; }"
        )
        self._scroll.viewport().setStyleSheet("background: rgb(12, 18, 34);")
        self._canvas = _DayTimelineCanvas()
        self._canvas.setFixedWidth(298)
        self._canvas.toggled.connect(self.toggled.emit)
        self._canvas.deleted.connect(self.deleted.emit)
        self._canvas.edit_requested.connect(self.edit_requested.emit)
        self._scroll.setWidget(self._canvas)
        lay.addWidget(self._scroll, 1)

        self._hint_lbl = QLabel("同一时间段多个日程会自动分多列并行显示")
        self._hint_lbl.setStyleSheet("color: #64748B; font-size: 9px; background: transparent; border: none;")
        lay.addWidget(self._hint_lbl)

    def render_day(self, day: date, events: List[dict], auto_scroll: bool = True) -> None:
        wd = _WEEKDAYS_ZH[day.weekday()]
        today = date.today()
        suffix = " · 今天" if day == today else (" · 明天" if day == today + timedelta(days=1) else "")
        self._title_lbl.setText(f"{day.month}月{day.day}日 周{wd}{suffix}")
        self._count_lbl.setText(f"{len(events)} 项")

        allday = [e for e in events if not str(e.get("start") or "").strip()]
        timed = [e for e in events if str(e.get("start") or "").strip()]
        self._last_day = day
        self._last_timed = timed

        # Rebuild pinned All-Day chips
        while self._allday_items_layout.count():
            ch = self._allday_items_layout.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if allday:
            for ev in allday:
                eid = str(ev.get("id") or "")
                title = str(ev.get("title") or "")
                tag = str(ev.get("tag") or "normal")
                is_done = bool(ev.get("done"))
                _, hex_c = TAGS.get(tag, TAGS["normal"])
                c = QColor("#475569" if is_done else hex_c)

                pill = QFrame()
                pill.setObjectName("adPill")
                pill.setStyleSheet(
                    f"QFrame#adPill {{ background: rgba({c.red()}, {c.green()}, {c.blue()}, {55 if is_done else 80});"
                    f"border-left: 3px solid {c.name()}; border-radius: 5px; }}"
                )
                p_lay = QHBoxLayout(pill)
                p_lay.setContentsMargins(6, 2, 4, 2)
                p_lay.setSpacing(4)

                deco = "text-decoration: line-through;" if is_done else ""
                tb = QPushButton(title)
                tb.setCursor(Qt.CursorShape.PointingHandCursor)
                tb.setToolTip("左键切换完成 · 右键编辑/删除")
                tb.setStyleSheet(
                    f"QPushButton {{ color: {'#94A3B8' if is_done else '#F8FAFC'}; background: transparent;"
                    f"border: none; text-align: left; font-size: 11px; {deco} }}"
                )
                tb.clicked.connect(lambda _=False, _id=eid: self.toggled.emit(_id))
                tb.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                tb.customContextMenuRequested.connect(
                    lambda pos, _w=tb, _id=eid, _dn=is_done: _show_event_context_menu(
                        _w,
                        _w.mapToGlobal(pos),
                        _dn,
                        on_edit=lambda _=False, i=_id: self.edit_requested.emit(i),
                        on_toggle=lambda _=False, i=_id: self.toggled.emit(i),
                        on_delete=lambda _=False, i=_id: self.deleted.emit(i),
                    )
                )
                p_lay.addWidget(tb, 1)

                db = QPushButton("×")
                db.setFixedSize(16, 16)
                db.setCursor(Qt.CursorShape.PointingHandCursor)
                db.setStyleSheet(
                    "QPushButton { color: #CBD5E1; background: transparent; border: none; font-size: 12px; }"
                    "QPushButton:hover { color: #FDA4AF; }"
                )
                db.clicked.connect(lambda _=False, _id=eid: self.deleted.emit(_id))
                p_lay.addWidget(db)
                self._allday_items_layout.addWidget(pill)
            self._allday_box.show()
        else:
            self._allday_box.hide()

        self._canvas.set_events(timed, is_today=(day == today))
        if auto_scroll:
            # Scroll to earliest event (minus 30 min buffer), else 08:00
            target_min = 8 * 60
            if timed:
                mins = [_hhmm_to_min(str(e.get("start") or "")) for e in timed]
                valid = [m for m in mins if m is not None]
                if valid:
                    target_min = max(0, min(valid) - 30)
            y_pos = int(round((target_min / 60.0) * _DayTimelineCanvas.HOUR_HEIGHT))
            QTimer.singleShot(0, lambda y=y_pos: self._scroll.verticalScrollBar().setValue(y))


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
        self._bday_mode = False
        self._timeline_open = False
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
        outer = QHBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(12)

        left_wrap = QWidget()
        left_wrap.setFixedWidth(370)
        root = QVBoxLayout(left_wrap)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(9)
        outer.addWidget(left_wrap)

        self._timeline_drawer = _DayTimelineDrawer()
        self._timeline_drawer.closed.connect(self._close_timeline)
        self._timeline_drawer.toggled.connect(lambda _id: (self._store.toggle_done(_id), self.refresh_all()))
        self._timeline_drawer.deleted.connect(lambda _id: (self._store.delete_event(_id), self.refresh_all()))
        self._timeline_drawer.edit_requested.connect(self._edit_event)
        self._timeline_drawer.hide()
        outer.addWidget(self._timeline_drawer)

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
        self._prev_btn = QPushButton("‹")
        self._prev_btn.setFixedSize(24, 24)
        self._prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._prev_btn.setStyleSheet(nav_btn_css)
        self._prev_btn.clicked.connect(lambda: self._shift_month(-1))
        title_row.addWidget(self._prev_btn)

        self._month_lbl = QLabel("")
        self._month_lbl.setFixedWidth(82)
        self._month_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._month_lbl.setStyleSheet("color: #E0E7FF; font-weight: 700; font-size: 12px; background: transparent;")
        title_row.addWidget(self._month_lbl)

        self._next_btn = QPushButton("›")
        self._next_btn.setFixedSize(24, 24)
        self._next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._next_btn.setStyleSheet(nav_btn_css)
        self._next_btn.clicked.connect(lambda: self._shift_month(1))
        title_row.addWidget(self._next_btn)

        self._today_btn = QPushButton("今天")
        self._today_btn.setFixedHeight(24)
        self._today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._today_btn.setStyleSheet(
            "QPushButton { color: #C7D2FE; background: rgba(67, 56, 202, 130);"
            "border: 1px solid rgba(129, 140, 248, 120); border-radius: 6px;"
            "padding: 0 7px; font-size: 10px; font-weight: 600; }"
            "QPushButton:hover { color: #FFFFFF; background: rgba(79, 70, 229, 210); }"
        )
        self._today_btn.clicked.connect(self._jump_today)
        title_row.addWidget(self._today_btn)

        self._bday_toggle_btn = QPushButton("生日")
        self._bday_toggle_btn.setFixedHeight(24)
        self._bday_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._bday_toggle_btn.setToolTip("查看 / 管理每年重复提醒的朋友生日")
        self._bday_toggle_btn.clicked.connect(self._toggle_bday_view)
        title_row.addWidget(self._bday_toggle_btn)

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
        self._cal_card = QFrame()
        cal_card = self._cal_card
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
        self._agenda_card = QFrame()
        agenda_card = self._agenda_card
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

        # Birthday banner (only shown when selected date has friend birthdays)
        self._bday_banner = QLabel("")
        self._bday_banner.setWordWrap(True)
        self._bday_banner.setStyleSheet(
            "color: #FCE7F3; background: rgba(157, 23, 77, 115);"
            "border: 1px solid rgba(244, 114, 182, 140); border-radius: 7px;"
            "padding: 5px 8px; font-size: 10px;"
        )
        self._bday_banner.hide()
        a_lay.addWidget(self._bday_banner)

        # Quick add row
        in_row = QHBoxLayout()
        in_row.setSpacing(6)
        self.event_input = QLineEdit()
        self.event_input.setPlaceholderText("输入日程标题，回车添加…")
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

        # Date + All-Day / Start-End Time picker row
        picker_css = _PICKER_CSS
        dt_row = QHBoxLayout()
        dt_row.setSpacing(5)
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("MM-dd")
        self.date_edit.setFixedHeight(23)
        self.date_edit.setFixedWidth(74)
        self.date_edit.setDate(QDate(self._selected.year, self._selected.month, self._selected.day))
        self.date_edit.setStyleSheet(picker_css)
        _style_date_popup(self.date_edit)
        dt_row.addWidget(self.date_edit)

        self.allday_cb = QCheckBox("整天")
        self.allday_cb.setChecked(True)
        self.allday_cb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.allday_cb.setStyleSheet(
            "QCheckBox { color: #CBD5E1; font-size: 10px; background: transparent; spacing: 4px; }"
            "QCheckBox::indicator { width: 13px; height: 13px; border-radius: 3px;"
            "border: 1px solid rgba(148,163,184,150); background: rgba(15,23,42,220); }"
            "QCheckBox::indicator:checked { background: #6366F1; border-color: #818CF8; }"
        )
        self.allday_cb.toggled.connect(self._on_allday_toggled)
        dt_row.addWidget(self.allday_cb)

        self.start_edit = _SmartTimeEdit(QTime(9, 0))
        self.start_edit.setFixedHeight(23)
        self.start_edit.setFixedWidth(68)
        self.start_edit.setStyleSheet(picker_css)
        self.start_edit.setEnabled(False)
        self.start_edit.editingFinished.connect(lambda: self._sync_end_time_min(self.start_edit.time()))
        dt_row.addWidget(self.start_edit)

        dash_lbl = QLabel("-")
        dash_lbl.setStyleSheet("color: #64748B; font-size: 10px; background: transparent;")
        dt_row.addWidget(dash_lbl)

        self.end_edit = _SmartTimeEdit(QTime(10, 0))
        self.end_edit.setFixedHeight(23)
        self.end_edit.setFixedWidth(68)
        self.end_edit.setStyleSheet(picker_css)
        self.end_edit.setEnabled(False)
        dt_row.addWidget(self.end_edit)

        dt_row.addStretch()

        self._tl_btn = QPushButton("时间表")
        self._tl_btn.setFixedHeight(23)
        self._tl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tl_btn.setToolTip("展开/收起右侧当日 24 小时时间表")
        self._tl_btn.setStyleSheet(
            "QPushButton { color: #A5B4FC; background: rgba(49, 46, 129, 130);"
            "border: 1px solid rgba(129, 140, 248, 110); border-radius: 5px;"
            "padding: 0 7px; font-size: 10px; font-weight: 600; }"
            "QPushButton:hover { color: #FFFFFF; background: rgba(67, 56, 202, 210); }"
        )
        self._tl_btn.clicked.connect(self._toggle_timeline)
        dt_row.addWidget(self._tl_btn)
        a_lay.addLayout(dt_row)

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

        # --- Friends' Birthdays Card (toggled via header 「生日」 button) ---
        self._bday_card = QFrame()
        self._bday_card.setObjectName("bdayCard")
        self._bday_card.setStyleSheet(
            "QFrame#bdayCard { background: rgba(30, 41, 59, 175); border-radius: 11px; }"
        )
        b_lay = QVBoxLayout(self._bday_card)
        b_lay.setContentsMargins(12, 10, 12, 10)
        b_lay.setSpacing(8)

        b_head = QHBoxLayout()
        b_title = QLabel("朋友生日 · 每年自动提醒")
        b_title.setStyleSheet("color: #F9A8D4; font-size: 12px; font-weight: 700; background: transparent;")
        b_head.addWidget(b_title)
        b_head.addStretch()
        self._bday_count_lbl = QLabel("0 位")
        self._bday_count_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        b_head.addWidget(self._bday_count_lbl)
        b_lay.addLayout(b_head)

        b_in_row = QHBoxLayout()
        b_in_row.setSpacing(6)
        self.bday_input = QLineEdit()
        self.bday_input.setPlaceholderText("如 小明 5.12 或 小红 12.30 爱喝奶茶")
        self.bday_input.setFixedHeight(28)
        self.bday_input.setStyleSheet(
            "QLineEdit { color: #F8FAFC; background: rgba(15, 23, 42, 225);"
            "border: 1px solid rgba(244, 114, 182, 110); border-radius: 6px;"
            "padding: 2px 9px; font-size: 11px; }"
            "QLineEdit:focus { border-color: #F472B6; }"
        )
        self.bday_input.returnPressed.connect(self._add_birthday)
        b_in_row.addWidget(self.bday_input, 1)

        add_bday_btn = QPushButton("+")
        add_bday_btn.setFixedSize(28, 28)
        add_bday_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_bday_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #DB2777; border: none;"
            "border-radius: 6px; font-size: 15px; font-weight: 700; }"
            "QPushButton:hover { background: #EC4899; }"
        )
        add_bday_btn.clicked.connect(self._add_birthday)
        b_in_row.addWidget(add_bday_btn)
        b_lay.addLayout(b_in_row)

        self._bday_err_lbl = QLabel("")
        self._bday_err_lbl.setStyleSheet("color: #FDA4AF; font-size: 10px; background: transparent;")
        self._bday_err_lbl.hide()
        b_lay.addWidget(self._bday_err_lbl)

        self._bday_scroll = QScrollArea()
        self._bday_scroll.setWidgetResizable(True)
        self._bday_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._bday_scroll.setMaximumHeight(280)
        self._bday_scroll.setStyleSheet(
            "QScrollArea { background: transparent; }"
            "QScrollBar:vertical { width: 5px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(148,163,184,90); border-radius: 2px; }"
        )
        self._bday_list_widget = QWidget()
        self._bday_list_widget.setStyleSheet("background: transparent;")
        self._bday_list_layout = QVBoxLayout(self._bday_list_widget)
        self._bday_list_layout.setContentsMargins(0, 0, 2, 0)
        self._bday_list_layout.setSpacing(5)
        self._bday_scroll.setWidget(self._bday_list_widget)
        b_lay.addWidget(self._bday_scroll)

        self._bday_card.hide()
        root.addWidget(self._bday_card)

        self._refresh_bday_button_style()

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

    def _on_allday_toggled(self, checked: bool) -> None:
        self.start_edit.setEnabled(not checked)
        self.end_edit.setEnabled(not checked)

    def _sync_end_time_min(self, t: QTime) -> None:
        if self.end_edit.time() <= t:
            self.end_edit.setTime(t.addSecs(3600))

    def _update_window_width(self) -> None:
        show_tl = self._timeline_open and (not self._bday_mode)
        self._timeline_drawer.setVisible(show_tl)
        target_w = 742 if show_tl else 402
        self.setFixedWidth(target_w)
        self.layout().activate()
        self.resize(target_w, self.sizeHint().height())
        # Keep window inside current monitor bounds when expanding
        screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 8, min(self.x(), geo.right() - self.width() - 8))
            y = max(geo.top() + 8, min(self.y(), geo.bottom() - self.height() - 8))
            self.move(x, y)

    def _toggle_timeline(self) -> None:
        self._timeline_open = not self._timeline_open
        self._update_window_width()
        if self._timeline_open:
            self._timeline_drawer.render_day(self._selected, self._store.events_for_day(self._selected.isoformat()), auto_scroll=True)

    def _close_timeline(self) -> None:
        self._timeline_open = False
        self._update_window_width()

    def _jump_today(self) -> None:
        today = date.today()
        self._selected = today
        self._view_year, self._view_month = today.year, today.month
        self.date_edit.setDate(QDate(today.year, today.month, today.day))
        self.refresh_all()

    def _on_day_clicked(self, day: date) -> None:
        self._selected = day
        self._view_year, self._view_month = day.year, day.month
        self.date_edit.setDate(QDate(day.year, day.month, day.day))
        self._timeline_open = True
        self.refresh_all()

    def _edit_event(self, event_id: str) -> None:
        ev = self._store.get_event(event_id)
        if ev is None:
            return
        dlg = _EventEditDialog(ev, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload is not None:
            p = dlg.result_payload
            self._store.update_event(
                event_id=event_id,
                day_iso=p["date"],
                title=p["title"],
                tag=p["tag"],
                start=p["start"],
                end=p["end"],
            )
            try:
                nd = date.fromisoformat(p["date"])
                self._selected = nd
                self._view_year, self._view_month = nd.year, nd.month
                self.date_edit.setDate(QDate(nd.year, nd.month, nd.day))
            except ValueError:
                pass
            self.refresh_all()

    def _add_event(self) -> None:
        txt = self.event_input.text()
        if not txt.strip():
            return
        qd = self.date_edit.date()
        target_day = date(qd.year(), qd.month(), qd.day())
        st = ""
        en = ""
        if not self.allday_cb.isChecked():
            st = self.start_edit.time().toString("HH:mm")
            en = self.end_edit.time().toString("HH:mm")
        self._store.add_event(target_day.isoformat(), txt, tag=self._active_tag, start=st, end=en)
        self._selected = target_day
        self._view_year, self._view_month = target_day.year, target_day.month
        self.event_input.clear()
        self._timeline_open = True
        self.refresh_all()

    def _refresh_bday_button_style(self) -> None:
        if self._bday_mode:
            self._bday_toggle_btn.setText("日历")
            self._bday_toggle_btn.setStyleSheet(
                "QPushButton { color: #FFFFFF; background: rgba(219, 39, 119, 215);"
                "border: 1px solid rgba(244, 114, 182, 220); border-radius: 6px;"
                "padding: 0 7px; font-size: 10px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(236, 72, 153, 240); }"
            )
        else:
            self._bday_toggle_btn.setText("生日")
            self._bday_toggle_btn.setStyleSheet(
                "QPushButton { color: #F9A8D4; background: rgba(157, 23, 77, 105);"
                "border: 1px solid rgba(244, 114, 182, 110); border-radius: 6px;"
                "padding: 0 7px; font-size: 10px; font-weight: 600; }"
                "QPushButton:hover { color: #FFFFFF; background: rgba(219, 39, 119, 195); }"
            )

    def _toggle_bday_view(self) -> None:
        self._bday_mode = not self._bday_mode
        self._bday_err_lbl.hide()
        self._cal_card.setVisible(not self._bday_mode)
        self._agenda_card.setVisible(not self._bday_mode)
        self._prev_btn.setVisible(not self._bday_mode)
        self._month_lbl.setVisible(not self._bday_mode)
        self._next_btn.setVisible(not self._bday_mode)
        self._today_btn.setVisible(not self._bday_mode)
        self._bday_card.setVisible(self._bday_mode)
        self._refresh_bday_button_style()
        self.refresh_all()
        if self._bday_mode:
            self.bday_input.setFocus()

    def _add_birthday(self) -> None:
        txt = self.bday_input.text()
        if not txt.strip():
            return
        added = self._store.add_birthday(txt)
        if added is None:
            self._bday_err_lbl.setText("格式不对哦，请输入如：小明 5.12 或 05-12 小明")
            self._bday_err_lbl.show()
            return
        self._bday_err_lbl.hide()
        self.bday_input.clear()
        self.refresh_all()

    def _jump_to_birthday(self, b: dict) -> None:
        today = date.today()
        m, d = int(b.get("month", 1)), int(b.get("day", 1))
        occ = self._store._next_occurrence(m, d, today.year)
        if occ < today:
            occ = self._store._next_occurrence(m, d, today.year + 1)
        self._selected = occ
        self._view_year, self._view_month = occ.year, occ.month
        if self._bday_mode:
            self._toggle_bday_view()
        else:
            self.refresh_all()

    def _refresh_birthdays(self) -> None:
        while self._bday_list_layout.count():
            ch = self._bday_list_layout.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        items = self._store.sorted_birthdays()
        self._bday_count_lbl.setText(f"{len(items)} 位")

        if not items:
            empty = QLabel("还没有记录朋友生日～\n在上方输入如「小明 5.12」即可每年自动提醒")
            empty.setWordWrap(True)
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 10px 2px; background: transparent;")
            self._bday_list_layout.addWidget(empty)
            self._bday_scroll.setFixedHeight(58)
            return

        for days_left, b in items:
            bid = str(b.get("id") or "")
            name = str(b.get("name") or "")
            note = str(b.get("note") or "")
            date_txt = f"{int(b['month']):02d}月{int(b['day']):02d}日"
            cd_txt = "今天！" if days_left == 0 else ("明天" if days_left == 1 else f"{days_left}天后")
            cd_color = "#FFFFFF" if days_left == 0 else ("#F9A8D4" if days_left <= 7 else "#94A3B8")
            cd_bg = "rgba(219, 39, 119, 210)" if days_left == 0 else "rgba(15, 23, 42, 165)"

            row = QFrame()
            row.setObjectName("bdayRow")
            row.setStyleSheet("QFrame#bdayRow { background: rgba(15, 23, 42, 185); border-radius: 7px; }")
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(0, 0, 6, 0)
            r_lay.setSpacing(7)

            stripe = QFrame()
            stripe.setFixedWidth(4)
            stripe.setStyleSheet(
                "background: #F472B6; border-top-left-radius: 7px; border-bottom-left-radius: 7px;"
            )
            r_lay.addWidget(stripe)

            d_lbl = QLabel(date_txt)
            d_lbl.setStyleSheet("color: #FBCFE8; font-family: Consolas, monospace; font-size: 10px; background: transparent;")
            r_lay.addWidget(d_lbl)

            display = f"{name} · {note}" if note else name
            jump_btn = QPushButton(display)
            jump_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            jump_btn.setToolTip("点击跳转到日历上对应日期")
            jump_btn.setStyleSheet(
                "QPushButton { color: #F1F5F9; background: transparent; border: none;"
                "text-align: left; font-size: 12px; padding: 7px 0; }"
                "QPushButton:hover { color: #FFFFFF; }"
            )
            jump_btn.clicked.connect(lambda _=False, _b=b: self._jump_to_birthday(_b))
            r_lay.addWidget(jump_btn, 1)

            cd_lbl = QLabel(cd_txt)
            cd_lbl.setFixedHeight(20)
            cd_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cd_lbl.setStyleSheet(
                f"color: {cd_color}; background: {cd_bg}; border-radius: 5px;"
                "padding: 0px 6px; font-size: 10px; font-weight: 600;"
            )
            r_lay.addWidget(cd_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(20, 20)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet(
                "QPushButton { color: #64748B; background: transparent; border: none; font-size: 14px; }"
                "QPushButton:hover { color: #F87171; }"
            )
            del_btn.clicked.connect(lambda _=False, _id=bid: (self._store.delete_birthday(_id), self.refresh_all()))
            r_lay.addWidget(del_btn)

            self._bday_list_layout.addWidget(row)

        self._bday_list_layout.addStretch()
        est_h = min(280, max(48, len(items) * 40 + 6))
        self._bday_scroll.setFixedHeight(est_h)

    def refresh_all(self) -> None:
        self.refresh_grid()
        self.refresh_agenda()
        self._refresh_birthdays()
        if self._timeline_open and not self._bday_mode:
            self._timeline_drawer.render_day(
                self._selected,
                self._store.events_for_day(self._selected.isoformat()),
                auto_scroll=True,
            )
        self.refresh_footer()
        self._update_window_width()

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
                    birthdays=self._store.birthdays_for_date(d),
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

        bdays = self._store.birthdays_for_date(self._selected)
        if bdays:
            names = "、".join(str(b.get("name") or "") for b in bdays)
            self._bday_banner.setText(f"生日 · 这天是 {names} 的生日，记得送祝福呀～")
            self._bday_banner.show()
        else:
            self._bday_banner.hide()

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
            title_btn.setToolTip(f"{tag_name} · 左键切换完成 · 右键编辑/删除")
            deco = "text-decoration: line-through;" if is_done else ""
            title_btn.setStyleSheet(
                f"QPushButton {{ color: {'#64748B' if is_done else '#F1F5F9'}; background: transparent;"
                f"border: none; text-align: left; font-size: 12px; {deco} }}"
                "QPushButton:hover { color: #FFFFFF; }"
            )
            title_btn.clicked.connect(lambda _=False, _id=eid: (self._store.toggle_done(_id), self.refresh_all()))
            title_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            title_btn.customContextMenuRequested.connect(
                lambda pos, _w=title_btn, _id=eid, _dn=is_done: _show_event_context_menu(
                    _w,
                    _w.mapToGlobal(pos),
                    _dn,
                    on_edit=lambda _=False, i=_id: self._edit_event(i),
                    on_toggle=lambda _=False, i=_id: (self._store.toggle_done(i), self.refresh_all()),
                    on_delete=lambda _=False, i=_id: (self._store.delete_event(i), self.refresh_all()),
                )
            )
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
        for b in store.pop_due_birthdays():
            bname = str(b.get("name") or "朋友")
            note = f"（{b['note']}）" if b.get("note") else ""
            ctx.notify(
                state="completed",
                title="生日提醒",
                message=f"今天是「{bname}」的生日{note}，记得送祝福呀～",
                ttl=16.0,
                show_bubble=True,
                session_id=f"ext:bday:{b.get('id', '')}",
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
