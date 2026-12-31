"""Floating UI widgets for daily Done history browsing and new-day rollover confirmation.

Kept in a sibling module to `extension.py` for readability. All data stays local
under `data/extensions/daily_focus/` (gitignored).
"""

from __future__ import annotations

import calendar
from datetime import date, datetime
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

_WEEKDAYS_ZH = ["一", "二", "三", "四", "五", "六", "日"]


def _fmt_short_date(iso: str) -> str:
    try:
        d = date.fromisoformat(iso)
        return f"{d.month:02d}-{d.day:02d}"
    except Exception:
        return iso


def _fmt_cn_date(iso: str) -> str:
    try:
        d = date.fromisoformat(iso)
        return f"{d.month}月{d.day}日（周{_WEEKDAYS_ZH[d.weekday()]}）"
    except Exception:
        return iso


def _place_on_cursor_screen(win: QWidget, prefer_bottom_right: bool = False) -> None:
    cur = QCursor.pos()
    screen = QApplication.screenAt(cur) or QApplication.primaryScreen()
    wh = win.windowHandle()
    if wh is not None and screen is not None and wh.screen() is not screen:
        wh.setScreen(screen)
    if screen is not None:
        geo = screen.availableGeometry()
        if prefer_bottom_right:
            x = geo.right() - win.width() - 28
            y = geo.bottom() - win.height() - 190
        else:
            x = cur.x() - win.width() // 2
            y = cur.y() - win.height() // 2
        x = max(geo.left() + 12, min(x, geo.right() - win.width() - 12))
        y = max(geo.top() + 12, min(y, geo.bottom() - win.height() - 12))
        win.move(x, y)


class _CheckDot(QWidget):
    """Tiny crisp vector rounded square with white checkmark."""

    def __init__(self, accent_hex: str = "#10B981", size: int = 14, parent=None) -> None:
        super().__init__(parent)
        self._accent = QColor(accent_hex)
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.8, 0.8, self.width() - 1.6, self.height() - 1.6)
        p.setBrush(self._accent)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, 3.6, 3.6)
        p.setPen(QPen(QColor("#FFFFFF"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        w, h = float(self.width()), float(self.height())
        p.drawPolyline(QPolygonF([QPointF(w * 0.24, h * 0.52), QPointF(w * 0.43, h * 0.71), QPointF(w * 0.76, h * 0.30)]))


class _NewDayPromptCard(QWidget):
    """Gentle dark-glass confirmation card asking whether to archive Done and start a new day."""

    start_new_day = Signal()
    keep_previous_day = Signal()

    def __init__(self) -> None:
        super().__init__(None)
        self._drag_offset: Optional[QPoint] = None
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(316)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(15, 13, 15, 13)
        root.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(6)
        title = QLabel("要开始新的一天吗？")
        title.setStyleSheet("color: #E0E7FF; font-size: 13px; font-weight: 700; background: transparent;")
        head.addWidget(title)
        head.addStretch()
        close_btn = QPushButton("×")
        close_btn.setFixedSize(20, 20)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("暂不切换（继续算作前一天）")
        close_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 15px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        close_btn.clicked.connect(self._on_keep)
        head.addWidget(close_btn)
        root.addLayout(head)

        self._desc_lbl = QLabel("")
        self._desc_lbl.setWordWrap(True)
        self._desc_lbl.setStyleSheet("color: #CBD5E1; font-size: 11px; line-height: 1.45; background: transparent;")
        root.addWidget(self._desc_lbl)

        hint = QLabel("凌晨还在肝活的话可以先点「先算昨天」，之后可在「每日记录」里随时切换。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        root.addWidget(hint)

        btns = QHBoxLayout()
        btns.setSpacing(7)

        self._start_btn = QPushButton("开始新的一天")
        self._start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._start_btn.setFixedHeight(29)
        self._start_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #4F46E5; border: none;"
            "border-radius: 7px; font-size: 11px; font-weight: 600; padding: 0 12px; }"
            "QPushButton:hover { background: #6366F1; }"
        )
        self._start_btn.clicked.connect(self._on_start)
        btns.addWidget(self._start_btn, 1)

        self._keep_btn = QPushButton("先算昨天")
        self._keep_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._keep_btn.setFixedHeight(29)
        self._keep_btn.setStyleSheet(
            "QPushButton { color: #E2E8F0; background: rgba(51, 65, 85, 220); border: 1px solid rgba(148, 163, 184, 70);"
            "border-radius: 7px; font-size: 11px; padding: 0 12px; }"
            "QPushButton:hover { background: rgba(71, 85, 105, 240); }"
        )
        self._keep_btn.clicked.connect(self._on_keep)
        btns.addWidget(self._keep_btn)
        root.addLayout(btns)

    def _on_start(self) -> None:
        self.hide()
        self.start_new_day.emit()

    def _on_keep(self) -> None:
        self.hide()
        self.keep_previous_day.emit()

    def show_prompt(self, old_day: str, new_day: str, done_count: int, todo_count: int) -> None:
        old_s = _fmt_short_date(old_day)
        new_s = _fmt_short_date(new_day)
        self._desc_lbl.setText(
            f"检测到日期已来到 {new_s}，当前记录仍停留在 {old_s}。\n"
            f"归档后将把 Done 中的 {done_count} 项保存到 {old_s}，未完成的 {todo_count} 项 Todo 会自动带到今天。"
        )
        self._start_btn.setText(f"归档到 {old_s} 并开始新一天")
        self.layout().activate()
        self.resize(self.width(), self.sizeHint().height())
        _place_on_cursor_screen(self, prefer_bottom_right=True)
        self.show()
        self.raise_()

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
        p.setBrush(QColor(15, 20, 36, 248))
        p.setPen(QColor(129, 140, 248, 175))
        p.drawRoundedRect(rect, 13, 13)


class _DayCell(QFrame):
    """Single clickable day cell in the compact history calendar grid."""

    clicked = Signal(str)

    def __init__(
        self,
        iso: str,
        day_num: int,
        in_month: bool,
        count: int,
        is_selected: bool,
        is_active_day: bool,
        is_real_today: bool,
    ) -> None:
        super().__init__()
        self._iso = iso
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(36)
        self.setObjectName("hDay")

        if is_selected:
            bg = "rgba(79, 70, 229, 155)"
            border = "1.5px solid #A5B4FC"
        elif is_active_day:
            bg = "rgba(30, 41, 59, 195)"
            border = "1px solid rgba(129, 140, 248, 145)"
        elif is_real_today:
            bg = "rgba(30, 41, 59, 165)"
            border = "1px solid rgba(52, 211, 153, 110)"
        else:
            bg = "rgba(15, 23, 42, 110)" if in_month else "transparent"
            border = "1px solid transparent"

        self.setStyleSheet(
            f"QFrame#hDay {{ background: {bg}; border: {border}; border-radius: 7px; }}"
            "QFrame#hDay:hover { background: rgba(51, 65, 85, 195); }"
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 3, 2, 3)
        lay.setSpacing(1)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        num_color = "#F8FAFC" if in_month else "#475569"
        if is_selected:
            num_color = "#FFFFFF"
        elif is_real_today and in_month:
            num_color = "#6EE7B7"

        num_lbl = QLabel(str(day_num))
        num_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        num_lbl.setStyleSheet(
            f"color: {num_color}; font-size: 11px; font-weight: {'700' if (is_selected or count > 0) else '500'};"
            "background: transparent; border: none;"
        )
        num_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(num_lbl)

        if count > 0:
            dot_color = "#A5B4FC" if is_active_day and not is_selected else "#34D399"
            if is_selected:
                dot_color = "#FDE68A"
            cnt_lbl = QLabel(str(count) if count <= 99 else "99+")
            cnt_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cnt_lbl.setStyleSheet(
                f"color: {dot_color}; font-size: 9px; font-weight: 700; background: transparent; border: none;"
            )
            cnt_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            lay.addWidget(cnt_lbl)
        else:
            spacer = QLabel("")
            spacer.setFixedHeight(10)
            spacer.setStyleSheet("background: transparent; border: none;")
            spacer.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            lay.addWidget(spacer)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._iso)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _DailyHistoryWindow(QWidget):
    """Floating dark-glass calendar window to inspect what was completed on any date."""

    data_changed = Signal()
    request_new_day = Signal()

    def __init__(self, store) -> None:
        super().__init__(None)
        self._store = store
        self._drag_offset: Optional[QPoint] = None
        init_d = self._safe_parse_date(store.last_date)
        self._view_year = init_d.year
        self._view_month = init_d.month
        self._selected_iso = init_d.isoformat()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(366)
        self.setStyleSheet(
            "QToolTip { color: #F8FAFC; background-color: #181C2E; "
            "border: 1px solid #6366F1; border-radius: 6px; padding: 4px 8px; font-size: 11px; }"
        )
        self._build_ui()
        self.refresh()

    @staticmethod
    def _safe_parse_date(iso: str) -> date:
        try:
            return date.fromisoformat(iso)
        except Exception:
            return date.today()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Header
        head = QHBoxLayout()
        head.setSpacing(6)
        title = QLabel("每日记录")
        title.setStyleSheet("color: #E0E7FF; font-weight: 700; font-size: 13px; background: transparent;")
        head.addWidget(title)
        head.addStretch()

        nav_btn_css = (
            "QPushButton { color: #CBD5E1; background: rgba(30, 41, 59, 210);"
            "border: 1px solid rgba(148, 163, 184, 55); border-radius: 6px;"
            "font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { color: #FFFFFF; background: rgba(51, 65, 85, 240); }"
        )
        prev_btn = QPushButton("‹")
        prev_btn.setFixedSize(24, 24)
        prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        prev_btn.setStyleSheet(nav_btn_css)
        prev_btn.clicked.connect(lambda: self._shift_month(-1))
        head.addWidget(prev_btn)

        self._month_lbl = QLabel("")
        self._month_lbl.setMinimumWidth(82)
        self._month_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._month_lbl.setStyleSheet("color: #F8FAFC; font-size: 12px; font-weight: 600; background: transparent;")
        head.addWidget(self._month_lbl)

        next_btn = QPushButton("›")
        next_btn.setFixedSize(24, 24)
        next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        next_btn.setStyleSheet(nav_btn_css)
        next_btn.clicked.connect(lambda: self._shift_month(1))
        head.addWidget(next_btn)

        today_btn = QPushButton("今天")
        today_btn.setFixedHeight(24)
        today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        today_btn.setStyleSheet(
            "QPushButton { color: #E0E7FF; background: rgba(79, 70, 229, 175);"
            "border: none; border-radius: 6px; padding: 0 8px; font-size: 11px; }"
            "QPushButton:hover { background: #6366F1; }"
        )
        today_btn.clicked.connect(self._go_today)
        head.addWidget(today_btn)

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

        # Optional pending-new-day banner
        self._pending_bar = QFrame()
        self._pending_bar.setObjectName("pendingBar")
        self._pending_bar.setStyleSheet(
            "QFrame#pendingBar { background: rgba(49, 46, 129, 150);"
            "border: 1px solid rgba(129, 140, 248, 130); border-radius: 8px; }"
        )
        pb_lay = QHBoxLayout(self._pending_bar)
        pb_lay.setContentsMargins(9, 6, 7, 6)
        pb_lay.setSpacing(6)
        self._pending_lbl = QLabel("")
        self._pending_lbl.setWordWrap(True)
        self._pending_lbl.setStyleSheet("color: #E0E7FF; font-size: 10px; background: transparent; border: none;")
        pb_lay.addWidget(self._pending_lbl, 1)
        start_btn = QPushButton("开始新一天")
        start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        start_btn.setFixedHeight(22)
        start_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #4F46E5; border: none;"
            "border-radius: 5px; padding: 0 8px; font-size: 10px; font-weight: 600; }"
            "QPushButton:hover { background: #6366F1; }"
        )
        start_btn.clicked.connect(self.request_new_day.emit)
        pb_lay.addWidget(start_btn)
        self._pending_bar.hide()
        root.addWidget(self._pending_bar)

        # Calendar card
        cal_box = QFrame()
        cal_box.setObjectName("calBox")
        cal_box.setStyleSheet(
            "QFrame#calBox { background: rgba(30, 41, 59, 140);"
            "border: 1px solid rgba(148, 163, 184, 45); border-radius: 10px; }"
        )
        c_lay = QVBoxLayout(cal_box)
        c_lay.setContentsMargins(8, 7, 8, 8)
        c_lay.setSpacing(4)

        w_row = QGridLayout()
        w_row.setHorizontalSpacing(4)
        for col, name in enumerate(_WEEKDAYS_ZH):
            lbl = QLabel(name)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("color: #94A3B8; font-size: 10px; font-weight: 600; background: transparent;")
            w_row.addWidget(lbl, 0, col)
        c_lay.addLayout(w_row)

        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(4)
        self._grid.setVerticalSpacing(4)
        c_lay.addLayout(self._grid)
        root.addWidget(cal_box)

        # Selected day detail box
        detail_box = QFrame()
        detail_box.setObjectName("detailBox")
        detail_box.setStyleSheet(
            "QFrame#detailBox { background: rgba(30, 41, 59, 165);"
            "border: 1px solid rgba(148, 163, 184, 45); border-radius: 10px; }"
        )
        d_lay = QVBoxLayout(detail_box)
        d_lay.setContentsMargins(10, 8, 10, 8)
        d_lay.setSpacing(6)

        d_head = QHBoxLayout()
        d_head.setSpacing(6)
        self._day_title_lbl = QLabel("")
        self._day_title_lbl.setStyleSheet("color: #F8FAFC; font-size: 12px; font-weight: 700; background: transparent;")
        d_head.addWidget(self._day_title_lbl)

        self._day_tag_lbl = QLabel("")
        self._day_tag_lbl.setFixedHeight(17)
        self._day_tag_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        d_head.addWidget(self._day_tag_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        d_head.addStretch()
        self._day_count_lbl = QLabel("0 项")
        self._day_count_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")
        d_head.addWidget(self._day_count_lbl)
        d_lay.addLayout(d_head)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setMaximumHeight(190)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; }"
            "QScrollBar:vertical { width: 5px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(148,163,184,90); border-radius: 2px; }"
        )
        self._scroll.viewport().setStyleSheet("background: transparent;")
        self._list_widget = QWidget()
        self._list_widget.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_widget)
        self._list_layout.setContentsMargins(0, 0, 2, 0)
        self._list_layout.setSpacing(5)
        self._scroll.setWidget(self._list_widget)
        d_lay.addWidget(self._scroll)
        root.addWidget(detail_box)

        foot = QLabel("纯本地存储 · data/extensions/daily_focus/history.json")
        foot.setStyleSheet("color: #64748B; font-size: 9px; background: transparent;")
        root.addWidget(foot)

    def _shift_month(self, delta: int) -> None:
        m = self._view_month + delta
        y = self._view_year
        while m < 1:
            m += 12
            y -= 1
        while m > 12:
            m -= 12
            y += 1
        self._view_year, self._view_month = y, m
        self.refresh()

    def _go_today(self) -> None:
        today = date.today()
        self._view_year, self._view_month = today.year, today.month
        self._selected_iso = today.isoformat()
        self.refresh()

    def _select_day(self, iso: str) -> None:
        d = self._safe_parse_date(iso)
        self._view_year, self._view_month = d.year, d.month
        self._selected_iso = d.isoformat()
        self.refresh()

    def _delete_item(self, iso: str, item_id: str) -> None:
        self._store.delete_day_item(iso, item_id)
        self.refresh()
        self.data_changed.emit()

    def refresh(self) -> None:
        self._month_lbl.setText(f"{self._view_year}年 {self._view_month:02d}月")

        # Pending new-day banner
        if self._store.pending_new_day():
            old_s = _fmt_short_date(self._store.last_date)
            self._pending_lbl.setText(
                f"当前仍算作 {old_s}（Done {len(self._store.done)} 项），归档后开始今天"
            )
            self._pending_bar.show()
        else:
            self._pending_bar.hide()

        # Clear grid cells without ghosts
        while self._grid.count():
            ch = self._grid.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        counts = self._store.day_record_counts()
        active_day = self._store.last_date
        real_today = date.today().isoformat()

        cal = calendar.Calendar(firstweekday=0)
        weeks = cal.monthdatescalendar(self._view_year, self._view_month)
        for r, week in enumerate(weeks):
            for c, d in enumerate(week):
                iso = d.isoformat()
                cell = _DayCell(
                    iso=iso,
                    day_num=d.day,
                    in_month=(d.month == self._view_month),
                    count=int(counts.get(iso, 0)),
                    is_selected=(iso == self._selected_iso),
                    is_active_day=(iso == active_day),
                    is_real_today=(iso == real_today),
                )
                cell.clicked.connect(self._select_day)
                self._grid.addWidget(cell, r, c)

        # Selected day details
        self._day_title_lbl.setText(_fmt_cn_date(self._selected_iso))
        items = self._store.get_day_items(self._selected_iso)
        self._day_count_lbl.setText(f"{len(items)} 项")

        if self._selected_iso == active_day:
            self._day_tag_lbl.setText("当前")
            self._day_tag_lbl.setStyleSheet(
                "color: #C7D2FE; background: rgba(67, 56, 202, 160);"
                "border-radius: 5px; padding: 0 6px; font-size: 9px; font-weight: 600;"
            )
            self._day_tag_lbl.show()
        elif items:
            self._day_tag_lbl.setText("已归档")
            self._day_tag_lbl.setStyleSheet(
                "color: #A7F3D0; background: rgba(6, 95, 70, 150);"
                "border-radius: 5px; padding: 0 6px; font-size: 9px; font-weight: 600;"
            )
            self._day_tag_lbl.show()
        else:
            self._day_tag_lbl.hide()

        while self._list_layout.count():
            ch = self._list_layout.takeAt(0)
            w = ch.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not items:
            empty = QLabel("这一天还没有已完成的任务记录～")
            empty.setStyleSheet("color: #64748B; font-size: 11px; padding: 8px 2px; background: transparent;")
            self._list_layout.addWidget(empty)
            self._scroll.setFixedHeight(38)
        else:
            for it in items:
                iid = str(it.get("id") or "")
                text = str(it.get("text") or "")
                origin = str(it.get("origin") or "todo")
                due = str(it.get("due_hhmm") or "")
                accent = "#6366F1" if origin == "running" else "#10B981"

                row = QFrame()
                row.setStyleSheet("QFrame { background: rgba(15, 23, 42, 185); border: none; border-radius: 7px; }")
                r_lay = QHBoxLayout(row)
                r_lay.setContentsMargins(8, 6, 6, 6)
                r_lay.setSpacing(7)

                r_lay.addWidget(_CheckDot(accent_hex=accent, size=14), 0, Qt.AlignmentFlag.AlignVCenter)

                lbl = QLabel(text)
                lbl.setWordWrap(True)
                lbl.setStyleSheet("color: #E2E8F0; font-size: 11px; background: transparent; border: none;")
                r_lay.addWidget(lbl, 1)

                if due:
                    due_lbl = QLabel(due)
                    due_lbl.setStyleSheet(
                        "color: #FDE68A; background: rgba(180, 83, 9, 130);"
                        "border-radius: 4px; padding: 1px 5px; font-size: 9px;"
                    )
                    r_lay.addWidget(due_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

                del_btn = QPushButton("×")
                del_btn.setFixedSize(18, 18)
                del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                del_btn.setToolTip("删除这条记录")
                del_btn.setStyleSheet(
                    "QPushButton { color: #64748B; background: transparent; border: none; font-size: 13px; }"
                    "QPushButton:hover { color: #F87171; }"
                )
                del_btn.clicked.connect(lambda _=False, _d=self._selected_iso, _id=iid: self._delete_item(_d, _id))
                r_lay.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignVCenter)

                self._list_layout.addWidget(row)

            self._list_layout.addStretch()
            self._list_layout.activate()
            est_h = min(190, max(44, self._list_widget.sizeHint().height()))
            self._scroll.setFixedHeight(est_h)

        self.layout().activate()
        self.resize(self.width(), self.sizeHint().height())

    def show_centered_on_cursor_screen(self, focus_iso: str = "") -> None:
        if focus_iso:
            d = self._safe_parse_date(focus_iso)
            self._view_year, self._view_month = d.year, d.month
            self._selected_iso = d.isoformat()
        self.refresh()
        _place_on_cursor_screen(self, prefer_bottom_right=False)
        self.show()
        self.raise_()
        self.activateWindow()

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
        p.setBrush(QColor(15, 20, 36, 246))
        p.setPen(QColor(99, 102, 241, 150))
        p.drawRoundedRect(rect, 14, 14)
