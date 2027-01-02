"""Main transparent frameless PySide6 desktop pet window, popover & tray icon."""

from __future__ import annotations

import ctypes
import json
import os
import time
from typing import Optional

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QCursor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from gemini_pet.approvals import ApprovalStore
from gemini_pet.config import AVAILABLE_SCALES, DEFAULT_PORT, STATE_ORDER, STATES
from gemini_pet.extensions import ExtensionManager
from gemini_pet.quota import QuotaBucket, QuotaMonitor, format_countdown, format_local_clock
from gemini_pet.sprite_engine import SpriteEngine, draw_four_point_star
from gemini_pet.state import PetStateStore, ResolvedState, TaskStatus, save_user_config
from gemini_pet.ui.approval_card import ApprovalCard
from gemini_pet.ui.bubble import SpeechBubble


def _focus_antigravity_window(title_hint: str = "", exclude_hwnd: int = 0) -> tuple[bool, bool]:
    """Bring the matching Antigravity window to foreground on Windows.

    Returns (found_any_window, matched_title_exactly).
    """
    if os.name != "nt":
        return False, False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SW_RESTORE = 9

        candidates: list[tuple[int, str, str]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _lparam):
            if int(hwnd) == int(exclude_hwnd):
                return True
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            wtitle = buf.value.strip()
            if not wtitle or "Gemi - Gemini Desktop Pet" in wtitle:
                return True

            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe_name = ""
            if pid.value:
                hp = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
                if hp:
                    try:
                        pbuf = ctypes.create_unicode_buffer(512)
                        psize = ctypes.c_ulong(512)
                        if kernel32.QueryFullProcessImageNameW(hp, 0, pbuf, ctypes.byref(psize)):
                            exe_name = os.path.basename(pbuf.value).lower()
                    finally:
                        kernel32.CloseHandle(hp)
            if "antigravity" in exe_name:
                candidates.append((int(hwnd), wtitle, exe_name))
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not candidates:
            return False, False

        hint_low = (title_hint or "").strip().lower()
        target_hwnd: Optional[int] = None
        exact_match = False

        if hint_low and not hint_low.startswith("会话 #"):
            # Direct substring match first (e.g. "Gemini Desktop Pet" in "Gemini Desktop Pet Development")
            for hwnd, wtitle, _ in candidates:
                wt_low = wtitle.lower()
                if hint_low in wt_low or wt_low in hint_low:
                    target_hwnd = hwnd
                    exact_match = True
                    break
            # Fallback: score by overlapping words
            if target_hwnd is None:
                hwords = {w for w in hint_low.replace("-", " ").replace("_", " ").split() if len(w) >= 3}
                best_score = 0
                for hwnd, wtitle, _ in candidates:
                    wwords = {w for w in wtitle.lower().replace("-", " ").replace("_", " ").split() if len(w) >= 3}
                    score = len(hwords & wwords)
                    if score > best_score:
                        best_score = score
                        target_hwnd = hwnd
                        exact_match = True

        if target_hwnd is None:
            target_hwnd = candidates[0][0]

        if user32.IsIconic(target_hwnd):
            user32.ShowWindow(target_hwnd, SW_RESTORE)
        user32.SetForegroundWindow(target_hwnd)
        return True, exact_match
    except Exception:
        return False, False


class _SessionCard(QPushButton):
    """Single clickable rounded card showing only status dot, session name, and arrow."""

    def __init__(self, session_id: str, title: str, state: str, source: str, parent=None) -> None:
        super().__init__(parent)
        self.session_id = session_id
        self.session_title = title
        self.session_source = source
        self._is_alert = source in ("quota", "demo", "ext") or session_id in ("quota-alert", "__demo__")
        meta = STATES.get(state, STATES["idle"])
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(32)
        if self._is_alert:
            self.setToolTip("提醒 · 点击标记知道了并关闭")
        else:
            self.setToolTip(f"{meta.label} · 点击跳转到 Antigravity 对应会话")
        self.setStyleSheet(
            "QPushButton { background: rgba(30, 41, 59, 195); border: 1px solid rgba(148, 163, 184, 55);"
            "border-radius: 8px; text-align: left; padding: 0 10px; }"
            f"QPushButton:hover {{ background: rgba(45, 55, 78, 235); border-color: {meta.accent_hex}; }}"
            "QPushButton:pressed { background: rgba(67, 56, 202, 180); }"
        )
        self._accent = QColor(meta.accent_hex)
        self._state_short = "知道了" if self._is_alert else meta.short_label
        self._display_name = title or session_id

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()

        # Status dot
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._accent)
        p.drawEllipse(QRectF(10, (h - 7) / 2.0, 7, 7))

        # Compact right arrow (sessions) or dismiss label (quota/ext reminders)
        right_w = 60 if self._is_alert else 56
        badge_font = QFont("Microsoft YaHei UI", 8)
        p.setFont(badge_font)
        p.setPen(self._accent.lighter(130))
        right_txt = "知道了 ×" if self._is_alert else f"{self._state_short} ↗"
        p.drawText(
            QRectF(w - right_w - 8, 0, right_w, h),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            right_txt,
        )

        # Elided session name ONLY (no thinking text!)
        name_font = QFont("Microsoft YaHei UI", 9)
        p.setFont(name_font)
        p.setPen(QColor("#E2E8F0"))
        avail_w = max(40, w - 26 - right_w - 14)
        elided = p.fontMetrics().elidedText(self._display_name, Qt.TextElideMode.ElideRight, int(avail_w))
        p.drawText(
            QRectF(24, 0, avail_w, h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            elided,
        )


class _AlertCard(QFrame):
    """Clickable multi-line alert card that wraps cleanly inside ControlPopover."""

    clicked = Signal()

    def __init__(
        self,
        header: str,
        body: str,
        bg_rgba: str,
        hover_rgba: str,
        border_rgba: str,
        header_color: str,
        body_color: str,
        tooltip: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("alertCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            self.setToolTip(tooltip)
        self.setStyleSheet(
            f"QFrame#alertCard {{ background: {bg_rgba}; border: 1px solid {border_rgba}; border-radius: 8px; }}"
            f"QFrame#alertCard:hover {{ background: {hover_rgba}; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(9, 6, 9, 6)
        lay.setSpacing(2)

        head_lbl = QLabel(header)
        head_lbl.setWordWrap(True)
        head_lbl.setStyleSheet(
            f"color: {header_color}; font-size: 10px; font-weight: 700; background: transparent; border: none;"
        )
        head_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(head_lbl)

        body_lbl = QLabel(body)
        body_lbl.setWordWrap(True)
        body_lbl.setStyleSheet(
            f"color: {body_color}; font-size: 10px; background: transparent; border: none;"
        )
        body_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(body_lbl)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _build_tray_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#1E1B4B"))
    p.drawEllipse(QRectF(4, 4, 56, 56))
    draw_four_point_star(p, 32, 32, 21, QColor("#60A5FA"))
    draw_four_point_star(p, 32, 32, 13, QColor("#C084FC"), 45)
    p.end()
    return QIcon(pm)


class _QuotaBar(QWidget):
    """Compact sleek progress bar with label, percentage, and reset countdown."""

    def __init__(self, label: str) -> None:
        super().__init__(None)
        self._label = label
        self._percent = 100
        self._reset_text = "—"
        self._accent = QColor("#10B981")
        self.setFixedHeight(34)

    def set_data(self, percent: int, reset_text: str) -> None:
        self._percent = max(0, min(100, int(percent)))
        self._reset_text = reset_text
        if self._percent <= 20:
            self._accent = QColor("#EF4444")
        elif self._percent <= 50:
            self._accent = QColor("#F59E0B")
        else:
            self._accent = QColor("#10B981")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = self.width()

        top_font = QFont("Microsoft YaHei UI", 8, QFont.Weight.DemiBold)
        p.setFont(top_font)
        p.setPen(QColor("#E2E8F0"))
        p.drawText(QRectF(0, 1, w * 0.42, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{self._label}  {self._percent}%")

        right_font = QFont("Microsoft YaHei UI", 7)
        p.setFont(right_font)
        p.setPen(QColor("#94A3B8"))
        p.drawText(QRectF(w * 0.43, 1, w * 0.57, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._reset_text)

        track = QRectF(0, 23, w, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(51, 65, 85, 210))
        p.drawRoundedRect(track, 3, 3)

        fill_w = max(0.0, w * (self._percent / 100.0))
        if fill_w > 0:
            p.setBrush(self._accent)
            p.drawRoundedRect(QRectF(0, 23, max(6.0, fill_w), 6), 3, 3)


class _AutoHeightStack(QStackedWidget):
    """QStackedWidget whose sizeHint tracks only the active page's height."""

    def sizeHint(self) -> QSize:  # noqa: N802
        cur = self.currentWidget()
        if cur is not None:
            return cur.sizeHint()
        return super().sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        cur = self.currentWidget()
        if cur is not None:
            return cur.minimumSizeHint()
        return super().minimumSizeHint()


class ControlPopover(QWidget):
    """Compact dark popover toggled by double-clicking the pet (tasks + quota + state preview + optional extensions)."""

    preview_state = Signal(str)
    clear_tasks = Signal()
    refresh_quota = Signal()
    switch_account = Signal()
    switch_login = Signal()
    open_session = Signal(str, str, str)  # (session_id, title, source)
    tab_changed = Signal()

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._port = port
        self._tab_ids: list[str] = ["overview"]
        self._tab_buttons: dict[str, QPushButton] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        self.setFixedWidth(316)
        self.setStyleSheet(
            "QToolTip { color: #F8FAFC; background-color: #181C2E; "
            "border: 1px solid #4338CA; border-radius: 6px; padding: 4px 8px; font-size: 11px; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(7)

        header = QHBoxLayout()
        title = QLabel("✦ Gemi 状态面板")
        title.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 13px;")
        header.addWidget(title)
        header.addStretch()
        close_btn = QPushButton("×")
        close_btn.setFixedSize(22, 22)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 15px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)
        root.addLayout(header)

        # Compact tab bar (hidden when no local extensions register tabs)
        self._tab_bar = QWidget()
        self._tab_bar_layout = QHBoxLayout(self._tab_bar)
        self._tab_bar_layout.setContentsMargins(0, 0, 0, 2)
        self._tab_bar_layout.setSpacing(5)
        self._tab_bar.hide()
        root.addWidget(self._tab_bar)

        self._stack = _AutoHeightStack()
        root.addWidget(self._stack)

        # --- Overview page (index 0) ---
        overview_page = QWidget()
        ov_layout = QVBoxLayout(overview_page)
        ov_layout.setContentsMargins(0, 0, 0, 0)
        ov_layout.setSpacing(7)

        self._status_lbl = QLabel("当前状态：待机中")
        self._status_lbl.setStyleSheet("color: #C7D2FE; font-size: 11px;")
        ov_layout.addWidget(self._status_lbl)

        self._ext_overview_container = QWidget()
        self._ext_overview_layout = QVBoxLayout(self._ext_overview_container)
        self._ext_overview_layout.setContentsMargins(0, 0, 0, 0)
        self._ext_overview_layout.setSpacing(5)
        self._ext_overview_container.hide()
        ov_layout.addWidget(self._ext_overview_container)

        self._sessions_container = QWidget()
        self._sessions_layout = QVBoxLayout(self._sessions_container)
        self._sessions_layout.setContentsMargins(0, 0, 0, 0)
        self._sessions_layout.setSpacing(5)
        self._last_sessions_sig: tuple = ()

        self._empty_tasks_lbl = QLabel("暂无活跃会话")
        self._empty_tasks_lbl.setStyleSheet(
            "color: #94A3B8; background: rgba(30, 41, 59, 150);"
            "border-radius: 8px; padding: 6px 10px; font-size: 11px;"
        )
        self._sessions_layout.addWidget(self._empty_tasks_lbl)
        ov_layout.addWidget(self._sessions_container)

        # --- Sticky pending approvals / ask_question reminders ---
        self._alerts_container = QWidget()
        self._alerts_layout = QVBoxLayout(self._alerts_container)
        self._alerts_layout.setContentsMargins(0, 0, 0, 0)
        self._alerts_layout.setSpacing(5)
        self._alerts_container.hide()
        self._last_alerts_sig: tuple = ()
        ov_layout.addWidget(self._alerts_container)

        # --- Quota monitoring card ---
        quota_box = QWidget()
        quota_box.setObjectName("quotaBox")
        quota_box.setStyleSheet(
            "QWidget#quotaBox { background: rgba(30, 41, 59, 175); border-radius: 9px; }"
        )
        q_layout = QVBoxLayout(quota_box)
        q_layout.setContentsMargins(10, 9, 10, 10)
        q_layout.setSpacing(6)

        q_head = QHBoxLayout()
        q_head.setContentsMargins(0, 0, 0, 2)
        q_title = QLabel("额度监控")
        q_title.setStyleSheet("color: #A5B4FC; font-size: 10px; font-weight: 600; background: transparent;")
        q_head.addWidget(q_title)
        q_head.addStretch()

        self._acct_btn = QPushButton("账号 A ⇄")
        self._acct_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._acct_btn.setFixedHeight(22)
        self._acct_btn.setToolTip("点击选择：切换 Antigravity 登录，或仅切换本地快照标签（平时手动切号也会自动识别）")
        self._acct_btn.setStyleSheet(
            "QPushButton { color: #E0E7FF; background: rgba(67, 56, 202, 175);"
            "border: none; border-radius: 6px; padding: 2px 8px; font-size: 10px; }"
            "QPushButton:hover { background: rgba(99, 102, 241, 230); }"
        )
        self._acct_btn.clicked.connect(self._show_account_menu)
        q_head.addWidget(self._acct_btn)

        self._q_refresh_btn = QPushButton("↻")
        self._q_refresh_btn.setFixedSize(20, 20)
        self._q_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._q_refresh_btn.setToolTip("立即刷新额度 (agy usage --json)")
        self._q_refresh_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 12px; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        self._q_refresh_btn.clicked.connect(self.refresh_quota.emit)
        q_head.addWidget(self._q_refresh_btn)
        q_layout.addLayout(q_head)
        q_layout.addSpacing(4)

        self._bar_5h = _QuotaBar("Gemini 5h")
        self._bar_weekly = _QuotaBar("Gemini 周")
        q_layout.addWidget(self._bar_5h)
        q_layout.addWidget(self._bar_weekly)

        self._q_other_lbl = QLabel("副号快照：切号后点右上角标签即可记住重置时间")
        self._q_other_lbl.setWordWrap(True)
        self._q_other_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent; margin-top: 2px;")
        q_layout.addWidget(self._q_other_lbl)

        self._q_hint_lbl = QLabel("")
        self._q_hint_lbl.setStyleSheet("color: #64748B; font-size: 9px; background: transparent;")
        self._q_hint_lbl.hide()
        q_layout.addWidget(self._q_hint_lbl)
        ov_layout.addWidget(quota_box)

        preview_lbl = QLabel("快速预览状态")
        preview_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; margin-top: 2px;")
        ov_layout.addWidget(preview_lbl)

        grid = QGridLayout()
        grid.setSpacing(5)
        for idx, state in enumerate(STATE_ORDER):
            meta = STATES[state]
            btn = QPushButton(meta.short_label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                f"QPushButton {{ color: #F1F5F9; background: rgba(51, 65, 85, 210);"
                f"border: 1px solid rgba(148, 163, 184, 70); border-radius: 7px;"
                f"padding: 4px 6px; font-size: 11px; }}"
                f"QPushButton:hover {{ border-color: {meta.accent_hex}; background: rgba(71, 85, 105, 235); }}"
            )
            btn.clicked.connect(lambda _=False, s=state: self.preview_state.emit(s))
            grid.addWidget(btn, idx // 4, idx % 4)
        ov_layout.addLayout(grid)

        self._overview_page = overview_page
        self._stack.addWidget(overview_page)

        footer = QHBoxLayout()
        api_lbl = QLabel(f"API: 127.0.0.1:{self._port}")
        api_lbl.setStyleSheet("color: #64748B; font-size: 10px;")
        footer.addWidget(api_lbl)
        footer.addStretch()
        clear_btn = QPushButton("清空任务")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.setStyleSheet(
            "QPushButton { color: #94A3B8; background: transparent; border: none; font-size: 10px; }"
            "QPushButton:hover { color: #F8FAFC; }"
        )
        clear_btn.clicked.connect(self.clear_tasks.emit)
        footer.addWidget(clear_btn)
        root.addLayout(footer)
        self._add_tab_button("overview", "概览")
        self._refresh_tab_styles()
        self.adjustSize()

    def _add_tab_button(self, tab_id: str, title: str) -> None:
        btn = QPushButton(title.replace("&", "&&"))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(24)
        btn.clicked.connect(lambda _=False, tid=tab_id: self.switch_tab(tid))
        self._tab_buttons[tab_id] = btn
        self._tab_bar_layout.addWidget(btn, 1)

    def _refresh_tab_styles(self) -> None:
        cur_idx = self._stack.currentIndex()
        cur_id = self._tab_ids[cur_idx] if 0 <= cur_idx < len(self._tab_ids) else "overview"
        for tid, btn in self._tab_buttons.items():
            if tid == cur_id:
                btn.setStyleSheet(
                    "QPushButton { color: #FFFFFF; background: rgba(79, 70, 229, 220);"
                    "border: 1px solid rgba(129, 140, 248, 200); border-radius: 7px;"
                    "padding: 2px 8px; font-size: 10px; font-weight: 600; }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { color: #94A3B8; background: rgba(30, 41, 59, 160);"
                    "border: 1px solid rgba(148, 163, 184, 50); border-radius: 7px;"
                    "padding: 2px 8px; font-size: 10px; }"
                    "QPushButton:hover { color: #E2E8F0; background: rgba(51, 65, 85, 210); }"
                )

    def add_extension_tab(self, tab_id: str, title: str, widget: QWidget) -> None:
        self._tab_ids.append(tab_id)
        self._stack.addWidget(widget)
        self._add_tab_button(tab_id, title)
        self._tab_bar.show()
        self._refresh_tab_styles()
        self.relayout_height()

    def add_overview_widget(self, widget: QWidget) -> None:
        self._ext_overview_layout.addWidget(widget)
        self._ext_overview_container.show()
        self.relayout_height()

    def switch_tab(self, tab_id: str) -> None:
        if tab_id not in self._tab_ids:
            return
        idx = self._tab_ids.index(tab_id)
        self._stack.setCurrentIndex(idx)
        self._refresh_tab_styles()
        self.relayout_height()
        self.tab_changed.emit()

    def relayout_height(self) -> None:
        cur = self._stack.currentWidget()
        if cur is not None:
            if cur.layout() is not None:
                cur.layout().invalidate()
                cur.layout().activate()
            cur.updateGeometry()
            self._stack.setFixedHeight(max(0, cur.sizeHint().height()))
        self._stack.updateGeometry()
        if self.layout() is not None:
            self.layout().invalidate()
            self.layout().activate()
        target_h = self.sizeHint().height()
        self.resize(self.width(), target_h)

    def _show_account_menu(self) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #181C2E; color: #F1F5F9; border: 1px solid #4338CA; border-radius: 8px; padding: 4px; }"
            "QMenu::item { padding: 6px 14px; border-radius: 5px; font-size: 11px; }"
            "QMenu::item:selected { background: #3730A3; color: #FFFFFF; }"
        )
        login_act = QAction("切换 Antigravity 登录 (打开浏览器)…", menu)
        login_act.triggered.connect(self.switch_login.emit)
        menu.addAction(login_act)

        label_act = QAction("仅切换本地快照标签 (A ⇄ B)", menu)
        label_act.triggered.connect(self.switch_account.emit)
        menu.addAction(label_act)

        menu.exec(self._acct_btn.mapToGlobal(QPoint(0, self._acct_btn.height() + 4)))

    def update_quota(self, view: dict) -> None:
        active_lbl = view.get("active_label", "账号 A")
        other_lbl = view.get("other_label", "账号 B")
        self._acct_btn.setText(f"{active_lbl} ⇄")
        self._q_refresh_btn.setText("…" if view.get("fetching") else "↻")

        active = view.get("active")
        if active and active.get("buckets"):
            bmap = {b["id"]: QuotaBucket.from_dict(b) for b in active["buckets"]}
            b5 = bmap.get("gemini-5h")
            bw = bmap.get("gemini-weekly")
            if b5:
                clock = format_local_clock(b5.reset_ts)
                cd = format_countdown(b5.reset_ts)
                self._bar_5h.set_data(b5.percent, f"{cd} ({clock})" if clock else cd)
            if bw:
                clock = format_local_clock(bw.reset_ts)
                cd = format_countdown(bw.reset_ts)
                self._bar_weekly.set_data(bw.percent, f"{cd} ({clock})" if clock else cd)
        else:
            err = view.get("last_error") or ("正在查询额度…" if view.get("fetching") else "等待获取额度")
            self._bar_5h.set_data(0, err)
            self._bar_weekly.set_data(0, "—")
        self._q_hint_lbl.hide()

        other = view.get("other")
        if other and other.get("buckets"):
            omap = {b["id"]: QuotaBucket.from_dict(b) for b in other["buckets"]}
            parts = []
            ob5 = omap.get("gemini-5h")
            obw = omap.get("gemini-weekly")
            if ob5:
                cd5 = format_countdown(ob5.reset_ts)
                clk5 = format_local_clock(ob5.reset_ts)
                if cd5 == "已到重置时间":
                    parts.append("<span style='color:#34D399'>5h 预计 100% · 已到重置时间</span>")
                else:
                    tail5 = f"{cd5} ({clk5})" if clk5 else cd5
                    parts.append(f"<span style='color:#94A3B8'>5h {ob5.percent}% · {tail5}</span>")
            if obw:
                cdw = format_countdown(obw.reset_ts)
                clkw = format_local_clock(obw.reset_ts)
                if cdw == "已到重置时间":
                    parts.append("<span style='color:#34D399'>周 预计 100% · 已到重置时间</span>")
                else:
                    tailw = f"{cdw} ({clkw})" if clkw else cdw
                    parts.append(f"<span style='color:#94A3B8'>周 {obw.percent}% · {tailw}</span>")
            if parts:
                self._q_other_lbl.setText(f"<span style='color:#CBD5E1'>{other_lbl} 快照</span><br>" + "<br>".join(parts))
            else:
                self._q_other_lbl.setText(f"{other_lbl}：已保存快照")
        else:
            self._q_other_lbl.setText(f"{other_lbl} 快照：切号后点「{active_lbl} ⇄」切换记录")

        self.relayout_height()

    @staticmethod
    def _session_display_name(t: TaskStatus) -> str:
        if t.title:
            return t.title
        sid_clean = t.session_id.replace("-", "")
        if sid_clean and t.session_id not in ("default", "__demo__", "quota-alert"):
            return f"会话 #{sid_clean[-4:]}"
        return STATES.get(t.state, STATES["idle"]).label

    def update_status(self, resolved: ResolvedState) -> None:
        meta = STATES.get(resolved.state, STATES["idle"])
        is_non_session_wait = (
            resolved.state == "waiting"
            and (
                resolved.source in ("quota", "demo", "ext")
                or resolved.active_session_id in ("quota-alert", "__demo__")
            )
        )
        status_label = "有提醒" if is_non_session_wait else meta.label
        real_cnt = sum(
            1
            for t in resolved.active_tasks
            if t.source not in ("quota", "demo", "ext") and t.session_id not in ("quota-alert", "__demo__")
        )
        alert_cnt = len(resolved.active_tasks) - real_cnt
        if real_cnt > 0:
            count_html = f" · <span style='color:#E2E8F0'>{real_cnt} 个活跃会话</span>"
        elif alert_cnt > 0:
            count_html = f" · <span style='color:#E2E8F0'>{alert_cnt} 条提醒</span>"
        else:
            count_html = ""
        self._status_lbl.setText(f"当前状态：<b style='color:{meta.accent_hex}'>{status_label}</b>{count_html}")

        items = resolved.active_tasks[:6]
        sig = tuple((t.session_id, self._session_display_name(t), t.state, t.source) for t in items)
        if sig == self._last_sessions_sig:
            return
        self._last_sessions_sig = sig

        # Rebuild per-session clickable cards
        while self._sessions_layout.count():
            child = self._sessions_layout.takeAt(0)
            w = child.widget()
            if w is not None and w is not self._empty_tasks_lbl:
                w.deleteLater()

        if items:
            self._empty_tasks_lbl.hide()
            self._sessions_container.setFixedHeight(len(items) * 32 + max(0, len(items) - 1) * 5)
            for t in items:
                name = self._session_display_name(t)
                card = _SessionCard(t.session_id, name, t.state, t.source, self._sessions_container)
                card.clicked.connect(
                    lambda _=False, sid=t.session_id, nm=name, src=t.source: self.open_session.emit(sid, nm, src)
                )
                self._sessions_layout.addWidget(card)
        else:
            self._sessions_container.setMinimumHeight(0)
            self._sessions_container.setMaximumHeight(16777215)
            self._empty_tasks_lbl.show()
            self._sessions_layout.addWidget(self._empty_tasks_lbl)

        self._sessions_layout.activate()
        self.relayout_height()

    def update_alerts(self, approvals: list, questions: list) -> None:
        """Show sticky pending command approvals and ask_question body-only cards."""
        sig = (
            tuple((a.id, a.title, a.command[:60], a.status) for a in approvals),
            tuple((q.session_id, q.title, q.question) for q in questions),
        )
        if sig == self._last_alerts_sig:
            return
        self._last_alerts_sig = sig

        while self._alerts_layout.count():
            child = self._alerts_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        if not approvals and not questions:
            self._alerts_container.hide()
            self._alerts_layout.activate()
            self.relayout_height()
            return

        for a in approvals[:3]:
            tag = "⚡ 命令待审批（已转交窗口）" if a.status == "handed_off" else "⚡ 命令待审批"
            cmd_preview = " ".join(a.command.split())
            if len(cmd_preview) > 96:
                cmd_preview = cmd_preview[:95] + "…"
            card = _AlertCard(
                header=tag,
                body=f"{a.title}：{cmd_preview}" if a.title else cmd_preview,
                bg_rgba="rgba(120, 53, 15, 165)",
                hover_rgba="rgba(146, 64, 14, 215)",
                border_rgba="rgba(245, 158, 11, 180)",
                header_color="#FDE68A",
                body_color="#FEF3C7",
                tooltip="点击跳转到 Antigravity 对应窗口处理审批",
                parent=self._alerts_container,
            )
            card.clicked.connect(
                lambda sid=a.session_id, nm=a.title: self.open_session.emit(sid, nm, "antigravity")
            )
            self._alerts_layout.addWidget(card)

        for q in questions[:3]:
            q_text = q.question.strip() or "有选择等你确认"
            if len(q_text) > 120:
                q_text = q_text[:119] + "…"
            # Show ONLY question body — NO options!
            card = _AlertCard(
                header=f"？ {q.title}" if q.title else "？ 等待你做选择",
                body=q_text,
                bg_rgba="rgba(49, 46, 129, 175)",
                hover_rgba="rgba(67, 56, 202, 220)",
                border_rgba="rgba(129, 140, 248, 170)",
                header_color="#C7D2FE",
                body_color="#E0E7FF",
                tooltip="点击跳转到 Antigravity 窗口作答",
                parent=self._alerts_container,
            )
            card.clicked.connect(
                lambda sid=q.session_id, nm=q.title: self.open_session.emit(sid, nm, "antigravity")
            )
            self._alerts_layout.addWidget(card)

        self._alerts_container.show()
        self._alerts_layout.activate()
        self.relayout_height()

    def position_near(self, anchor_rect) -> None:
        screen = QApplication.screenAt(anchor_rect.center()) or QApplication.primaryScreen()
        wh = self.windowHandle()
        if wh is not None and screen is not None and wh.screen() is not screen:
            wh.setScreen(screen)
        x = anchor_rect.center().x() - self.width() // 2
        y = anchor_rect.top() - self.height() - 6
        if screen is not None:
            geo = screen.availableGeometry()
            if y < geo.top() + 8:
                y = anchor_rect.bottom() + 6
            x = max(geo.left() + 8, min(x, geo.right() - self.width() - 8))
            y = max(geo.top() + 8, min(y, geo.bottom() - self.height() - 8))
        self.move(x, y)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        p.setBrush(QColor(15, 20, 36, 240))
        p.setPen(QColor(99, 102, 241, 130))
        p.drawRoundedRect(rect, 14, 14)


class GeminiPetWindow(QWidget):
    """Floating transparent always-on-top Gemini mascot window."""

    state_changed_signal = Signal()
    quota_updated_signal = Signal()
    quota_alert_signal = Signal(str, str, str)
    approval_changed_signal = Signal()
    ext_notify_signal = Signal(str, str, str, object, bool, str)

    def __init__(
        self,
        store: PetStateStore,
        user_config: dict,
        port: int = DEFAULT_PORT,
        quota_monitor: Optional[QuotaMonitor] = None,
        approval_store: Optional[ApprovalStore] = None,
        extension_manager: Optional[ExtensionManager] = None,
    ) -> None:
        super().__init__(None)
        self.store = store
        self.user_config = user_config
        self.port = port
        self.quota_monitor = quota_monitor
        self.approval_store = approval_store
        self.extension_manager = extension_manager
        self._last_ext_state_sig: tuple = ()
        self._scale = float(user_config.get("scale", 1.0))
        self._always_on_top = bool(user_config.get("always_on_top", True))
        self._show_bubbles = bool(user_config.get("show_bubbles", True))
        self._lock_position = bool(user_config.get("lock_position", False))
        self._follow_cursor = bool(user_config.get("follow_cursor", True))
        self._quota_alerts = bool(user_config.get("quota_alerts", True))
        self._quick_approval = bool(user_config.get("quick_approval", True))

        self._dragging = False
        self._drag_moved = False
        self._drag_offset = QPoint()
        self._pressed_zone: Optional[str] = None
        self._hovered = False
        self._last_bubble_token = -1
        self._current_resolved = self.store.resolve()
        self._visual_state = self._current_resolved.state
        self._visual_state_since = time.perf_counter()
        self._last_frame_at = time.perf_counter()

        self.engine = SpriteEngine()
        self.bubble = SpeechBubble()
        self.bubble.clicked.connect(self._on_bubble_clicked)

        self.approval_card = ApprovalCard()
        self.approval_card.decided.connect(self._on_approval_decided)

        self.popover = ControlPopover(port=port)
        self.popover.preview_state.connect(self._preview_state)
        self.popover.clear_tasks.connect(self._clear_all_tasks)
        self.popover.refresh_quota.connect(self._refresh_quota_now)
        self.popover.switch_account.connect(self._switch_quota_account)
        self.popover.switch_login.connect(self._switch_antigravity_login)
        self.popover.open_session.connect(self._open_session_in_antigravity)
        self.popover.tab_changed.connect(lambda: self.popover.position_near(self.frameGeometry()))

        self._init_window()
        self._init_tray()
        self._apply_geometry()

        self.state_changed_signal.connect(self._refresh_state_immediately)
        self.quota_updated_signal.connect(self._refresh_quota_ui)
        self.quota_alert_signal.connect(self._on_quota_alert)
        self.approval_changed_signal.connect(self._refresh_approvals_ui)
        self.ext_notify_signal.connect(self._on_ext_notify)

        if self.extension_manager is not None:
            self.extension_manager.bind_ui(
                notify_cb=self.ext_notify_signal.emit,
                open_panel_cb=self._open_popover_tab,
            )
            self._mount_extensions()

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._on_frame)
        self._anim_timer.start(16)  # ~60 FPS

        self._state_timer = QTimer(self)
        self._state_timer.timeout.connect(self._sync_state)
        self._state_timer.start(250)

        self._countdown_timer = QTimer(self)
        self._countdown_timer.timeout.connect(self._refresh_quota_ui_if_visible)
        self._countdown_timer.start(1000)

        # Greet user softly on launch
        QTimer.singleShot(
            450,
            lambda: self._show_welcome_bubble(),
        )

    def _init_window(self) -> None:
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
        )
        if self._always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setWindowTitle("Gemi - Gemini Desktop Pet")
        self.setWindowIcon(_build_tray_icon())

    def _init_tray(self) -> None:
        self._tray = QSystemTrayIcon(_build_tray_icon(), self)
        self._tray.setToolTip(f"Gemi · Gemini 桌面宠物 (127.0.0.1:{self.port})")
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.setContextMenu(self._build_context_menu())
        self._tray.show()

    def _apply_geometry(self) -> None:
        w = int(round(220 * self._scale))
        h = int(round(216 * self._scale))
        self.setFixedSize(w, h)

        saved_x = self.user_config.get("x")
        saved_y = self.user_config.get("y")
        screen = QApplication.primaryScreen()
        if saved_x is not None and saved_y is not None:
            x, y = int(saved_x), int(saved_y)
        elif screen is not None:
            geo = screen.availableGeometry()
            x = geo.right() - w - 36
            y = geo.bottom() - h - 24
        else:
            x, y = 800, 500
        self.move(x, y)
        self._clamp_to_screen()

    def _clamp_to_screen(self) -> None:
        screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = max(geo.left() - 10, min(self.x(), geo.right() - self.width() + 10))
        y = max(geo.top() - 10, min(self.y(), geo.bottom() - self.height() + 10))
        self.move(x, y)

    def _save_position(self) -> None:
        self.user_config["x"] = self.x()
        self.user_config["y"] = self.y()
        save_user_config(self.user_config)

    def _anchor_top_center(self) -> tuple[int, int]:
        return (self.x() + self.width() // 2, self.y() + int(22 * self._scale))

    def _show_welcome_bubble(self) -> None:
        if self._show_bubbles:
            self.bubble.show_message(
                state="idle",
                title="Gemi 已就绪",
                message="双击打开状态面板，右键查看更多设置～",
                task_count=0,
                anchor_top_center=self._anchor_top_center(),
                duration_ms=4200,
            )

    def _refresh_state_immediately(self) -> None:
        self._sync_state()

    def _sync_state(self) -> None:
        resolved = self.store.resolve()
        prev_state = self._current_resolved.state
        self._current_resolved = resolved

        if self.popover.isVisible():
            old_h = self.popover.height()
            self.popover.update_status(resolved)
            if self.popover.height() != old_h:
                self.popover.position_near(self.frameGeometry())
            if self.bubble.isVisible():
                self.bubble.hide()

        meta = STATES.get(resolved.state, STATES["idle"])
        if resolved.bubble_token != self._last_bubble_token:
            self._last_bubble_token = resolved.bubble_token
            if (
                self._show_bubbles
                and not self.popover.isVisible()
                and not self.approval_card.isVisible()
                and (resolved.message or resolved.title)
            ):
                duration: Optional[int] = None if meta.sticky else (6500 if resolved.state == "completed" else 5200)
                if resolved.state in ("working", "thinking"):
                    duration = 4800
                self.bubble.show_message(
                    state=resolved.state,
                    message=resolved.message,
                    title=resolved.title,
                    task_count=len(resolved.active_tasks),
                    anchor_top_center=self._anchor_top_center(),
                    duration_ms=duration,
                )
        elif prev_state != resolved.state and resolved.state in ("idle", "sleeping"):
            # Gently hide stale bubbles once back to idle/sleeping
            self.bubble.hide()

        self._tray.setToolTip(f"Gemi · {meta.label}" + (f" ({len(resolved.active_tasks)} 任务)" if resolved.active_tasks else ""))
        if self.extension_manager is not None:
            ext_sig = (
                resolved.state,
                tuple((t.session_id, t.state, t.title) for t in resolved.active_tasks),
            )
            if ext_sig != self._last_ext_state_sig:
                self._last_ext_state_sig = ext_sig
                self.extension_manager.notify_state_change()

    def _mount_extensions(self) -> None:
        if self.extension_manager is None:
            return
        for ov in self.extension_manager.overview_widgets:
            try:
                w = ov.factory()
                if isinstance(w, QWidget):
                    self.popover.add_overview_widget(w)
            except Exception as exc:
                print(f"[gemini-pet:ext] overview widget error in '{ov.ext_id}': {exc}")
        for tab in self.extension_manager.panel_tabs:
            try:
                w = tab.factory()
                if isinstance(w, QWidget):
                    self.popover.add_extension_tab(tab.tab_id, tab.title, w)
            except Exception as exc:
                print(f"[gemini-pet:ext] panel tab error in '{tab.ext_id}': {exc}")

    def _on_ext_notify(
        self,
        state: str,
        title: str,
        message: str,
        ttl: object,
        show_bubble: bool,
        session_id: str,
    ) -> None:
        ttl_val = float(ttl) if isinstance(ttl, (int, float)) else None
        self.store.update(
            state=state,
            title=title,
            message=message,
            session_id=session_id,
            source="ext",
            ttl=ttl_val,
            show_bubble=show_bubble,
        )
        self._sync_state()

    def _open_popover_tab(self, tab_id: Optional[str] = None) -> None:
        self.bubble.hide()
        self.popover.update_status(self._current_resolved)
        self._refresh_quota_ui()
        if self.approval_store is not None:
            self.popover.update_alerts(
                self.approval_store.get_sticky_approvals(),
                self.approval_store.get_questions(),
            )
        if tab_id:
            self.popover.switch_tab(tab_id)
        else:
            self.popover.relayout_height()
        self.popover.position_near(self.frameGeometry())
        self.popover.show()
        self.popover.raise_()
        self.popover.activateWindow()

    def _on_frame(self) -> None:
        now = time.perf_counter()
        dt = max(0.001, min(0.05, now - self._last_frame_at))
        self._last_frame_at = now

        # Anti-flap hold: keep non-urgent loops (thinking/working) for at least 1.1s
        # so rapid hook alternations don't make Gemi jitter; urgent alerts switch immediately.
        target_state = self._current_resolved.state
        is_urgent = (
            target_state in ("waiting", "error", "completed")
            or self._current_resolved.source == "demo"
            or self._visual_state in ("idle", "sleeping")
        )
        if target_state != self._visual_state:
            if is_urgent or (now - self._visual_state_since) >= 1.1:
                self._visual_state = target_state
                self._visual_state_since = now

        # Track global cursor offset softly for living companion feel
        if self._follow_cursor:
            cursor_pos = self.mapFromGlobal(QCursor.pos())
            raw_dx = cursor_pos.x() - self.width() / 2
            raw_dy = cursor_pos.y() - self.height() / 2
            if self.engine.idle_rig:
                eye_dy = raw_dy + 13 * self._scale  # eye line above the window center
                radius = (raw_dx * raw_dx + eye_dy * eye_dy + (92 * self._scale) ** 2) ** 0.5
                dx, dy = raw_dx / radius, eye_dy / radius
                rel = (raw_dx / max(self._scale, 0.25), eye_dy / max(self._scale, 0.25))
                self.engine.set_cursor_offset(dx, dy, cursor_rel=rel, follow_cursor=True)
            else:
                self.engine.set_cursor_offset(raw_dx / 380.0, raw_dy / 380.0, cursor_rel=None, follow_cursor=True)
        else:
            self.engine.set_cursor_offset(0.0, 0.0, cursor_rel=None, follow_cursor=False)
        self.engine.step(dt, self._visual_state)

        if self.bubble.isVisible():
            self.bubble.reposition(self._anchor_top_center())
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        center_x = self.width() / 2.0
        baseline_y = self.height() - 20.0 * self._scale
        self.engine.paint(
            painter=painter,
            center_x=center_x,
            baseline_y=baseline_y,
            state=self._visual_state,
            scale=self._scale,
            active_task_count=len(self._current_resolved.active_tasks),
            is_hovered=self._hovered,
        )

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.setCursor(Qt.CursorShape.OpenHandCursor if not self._lock_position else Qt.CursorShape.PointingHandCursor)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        super().leaveEvent(event)

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.UngrabMouse, QEvent.Type.Hide) and getattr(self, "_dragging", False):
            self._dragging = False
            self._pressed_zone = None
            if self._drag_moved:
                self.engine.release_reaction("dangle")
            if self.engine.rig:
                self.engine.rig.release(dragged=True)
        return super().event(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_moved = False
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._pressed_zone = None
            rig = self.engine.idle_rig
            if rig and self._current_resolved.state == "idle":
                self._pressed_zone = rig.hit(event.position())
                rig.press(self._pressed_zone)
            if not self._lock_position:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            menu = self._build_context_menu()
            menu.exec(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            delta = event.globalPosition().toPoint() - self._drag_offset - self.frameGeometry().topLeft()
            rig = self.engine.idle_rig
            if rig and rig.held in ("head", "hair_l", "hair_r") and rig.touch_age >= 0.18:
                # After a deliberate hold, allow short strokes without moving the window.
                if self._lock_position or delta.manhattanLength() <= 14 * self._scale:
                    rig.stroke(delta.x() / self._scale)
                    event.accept()
                    return
            if self._lock_position:
                event.accept()
                return
            if not self._drag_moved:
                if delta.manhattanLength() <= 3:
                    event.accept()
                    return
                self._drag_moved = True
                if self.engine.rig:
                    self.engine.rig.release(dragged=True)
                self.engine.trigger_reaction("dangle", hold=True)
            if rig:
                rig.drag(delta.x() / self._scale, delta.y() / self._scale)
            self.engine.add_drag_impulse(delta.x() / max(self._scale, 0.25))
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            if self.bubble.isVisible():
                self.bubble.reposition(self._anchor_top_center())
            if self.popover.isVisible():
                self.popover.position_near(self.frameGeometry())
            if self.approval_card.isVisible():
                self.approval_card.position_near(self.frameGeometry())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            if self.engine.rig:
                self.engine.rig.release()
            self.setCursor(Qt.CursorShape.OpenHandCursor if not self._lock_position else Qt.CursorShape.PointingHandCursor)
            if self._drag_moved:
                self.engine.release_reaction("dangle")
                self._clamp_to_screen()
                self._save_position()
                if self.bubble.isVisible():
                    self.bubble.reposition(self._anchor_top_center())
                if self.popover.isVisible():
                    self.popover.position_near(self.frameGeometry())
                if self.approval_card.isVisible():
                    self.approval_card.position_near(self.frameGeometry())
            else:
                pos = event.position()
                self._on_pet_clicked(pos.x(), pos.y(), self._pressed_zone)
            self._pressed_zone = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_popover()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _on_pet_clicked(
        self, pos_x: Optional[float] = None, pos_y: Optional[float] = None, pressed_zone: Optional[str] = None
    ) -> None:
        resolved = self.store.resolve()
        # A gesture begun on idle must not clear an alert that arrived mid-press.
        if pressed_zone is not None:
            if resolved.state == "idle" and pressed_zone in ("body", "nape"):
                self.engine.trigger_pat()
            return
        if resolved.state in ("waiting", "error", "completed"):
            self.engine.trigger_pat()
            self.store.dismiss_current_alert()
            self.bubble.hide()
            self._sync_state()
            return
        if resolved.state == "sleeping":
            self.engine.trigger_pat()
            self.store.wake_up()
            self._sync_state()
            if self._show_bubbles:
                self.bubble.show_message(
                    "idle", "唔…我醒啦，随时准备待命！", "Gemi", 0, self._anchor_top_center(), 3000
                )
            return

        # Keep the existing clips for other poses and replacement skins.
        zone = "body"
        if pos_x is not None and pos_y is not None:
            center_x = self.width() / 2.0
            baseline_y = self.height() - 20.0 * self._scale
            zone = self.engine.hit_zone(pos_x, pos_y, center_x, baseline_y, self._scale)

        played = False
        if zone == "head":
            played = self.engine.trigger_reaction("pat_head", hold=False)
        elif zone == "cheek":
            played = self.engine.trigger_reaction("poke_cheek", hold=False)
        if not played:
            self.engine.trigger_pat()

        if resolved.active_tasks and self._show_bubbles:
            self.bubble.show_message(
                resolved.state,
                resolved.message,
                resolved.title,
                len(resolved.active_tasks),
                self._anchor_top_center(),
                4500,
            )

    def _on_bubble_clicked(self) -> None:
        self.store.dismiss_current_alert()
        self._sync_state()

    def _toggle_popover(self) -> None:
        if self.popover.isVisible():
            self.popover.hide()
        else:
            self.bubble.hide()
            self.popover.update_status(self._current_resolved)
            self._refresh_quota_ui()
            if self.approval_store is not None:
                self.popover.update_alerts(
                    self.approval_store.get_sticky_approvals(),
                    self.approval_store.get_questions(),
                )
            self.popover.position_near(self.frameGeometry())
            self.popover.show()
            self.popover.raise_()

    def _refresh_approvals_ui(self) -> None:
        if self.approval_store is None:
            return
        pending = self.approval_store.get_active_pending_approval()
        if pending is not None:
            if self.approval_card.current_id != pending.id:
                self.bubble.hide()
                self.popover.hide()
                self.approval_card.show_item(pending, self.frameGeometry())
        else:
            if self.approval_card.isVisible():
                self.approval_card.clear_item()

        if self.popover.isVisible():
            old_h = self.popover.height()
            self.popover.update_alerts(
                self.approval_store.get_sticky_approvals(),
                self.approval_store.get_questions(),
            )
            if self.popover.height() != old_h:
                self.popover.position_near(self.frameGeometry())

    def _on_approval_decided(self, approval_id: str, decision: str) -> None:
        if self.approval_store is None:
            return
        item = self.approval_store.resolve_approval(approval_id, decision)
        if item is not None:
            if decision == "trust_session":
                self.user_config["trusted_sessions"] = self.approval_store.get_trusted_sessions()
                save_user_config(self.user_config)
                self.store.update(
                    state="working",
                    title=item.title,
                    message="已将该会话设为免审 (Turbo)",
                    session_id=item.session_id,
                    source="antigravity",
                    show_bubble=False,
                )
                if self._show_bubbles:
                    self.bubble.show_message(
                        "idle",
                        "已将该会话加入免审名单，后续命令将直接放行～",
                        item.title or "免审",
                        0,
                        self._anchor_top_center(),
                        3200,
                    )
            elif decision == "ask":
                self.store.update(
                    state="waiting",
                    title=item.title,
                    message="有命令待审批（已转交窗口）",
                    session_id=item.session_id,
                    source="antigravity",
                    show_bubble=False,
                )
                _focus_antigravity_window(title_hint=item.title, exclude_hwnd=int(self.winId()))
            elif decision == "deny":
                self.store.update(
                    state="idle",
                    title=item.title,
                    message="已拒绝该命令执行",
                    session_id=item.session_id,
                    source="antigravity",
                    ttl=3.0,
                )
        self._refresh_approvals_ui()
        self._sync_state()

    def _toggle_builtin_plugin(self, plugin_id: str, plugin_name: str, checked: bool) -> None:
        if self.extension_manager is None:
            return
        new_cfg = self.extension_manager.set_plugin_enabled(plugin_id, checked)
        for m in self.extension_manager.builtin_plugins:
            if m.plugin_id == plugin_id:
                m.enabled = bool(checked)
                break
        self.user_config["plugins"] = new_cfg
        save_user_config(self.user_config)
        action_txt = "已开启" if checked else "已关闭"
        if self._show_bubbles:
            self.bubble.show_message(
                "idle",
                f"{action_txt}「{plugin_name}」，重启 Gemi 后生效～",
                "插件管理",
                0,
                self._anchor_top_center(),
                3600,
            )

    def _toggle_quick_approval(self, checked: bool) -> None:
        self._quick_approval = checked
        self.user_config["quick_approval"] = checked
        save_user_config(self.user_config)
        if self.approval_store is not None:
            self.approval_store.set_enabled(checked)

    def _refresh_quota_ui(self) -> None:
        if self.quota_monitor is not None:
            self.popover.update_quota(self.quota_monitor.get_view())

    def _refresh_quota_ui_if_visible(self) -> None:
        if self.popover.isVisible() and self.quota_monitor is not None:
            self.popover.update_quota(self.quota_monitor.get_view())

    def _refresh_quota_now(self) -> None:
        if self.quota_monitor is not None:
            self.quota_monitor.refresh_now()

    def _switch_quota_account(self) -> None:
        if self.quota_monitor is not None:
            self.quota_monitor.switch_active_account()
            self._refresh_quota_ui()

    def _switch_antigravity_login(self) -> None:
        if self.quota_monitor is None:
            return
        ok, msg = self.quota_monitor.launch_official_account_switch()
        self.popover.hide()
        if self._show_bubbles:
            self.bubble.show_message(
                "idle" if ok else "error",
                msg,
                "切换账号",
                0,
                self._anchor_top_center(),
                4500,
            )

    def _open_session_in_antigravity(self, session_id: str, title: str, source: str) -> None:
        if source in ("quota", "demo", "ext") or session_id in ("quota-alert", "__demo__"):
            self.store.clear_session(session_id)
            self.bubble.hide()
            self._sync_state()
            return
        found, exact = _focus_antigravity_window(title_hint=title, exclude_hwnd=int(self.winId()))
        self.popover.hide()
        if found and not exact and self._show_bubbles:
            self.bubble.show_message(
                "idle",
                f"已切回 Antigravity，请在窗口内选择「{title}」",
                "跳转会话",
                0,
                self._anchor_top_center(),
                3600,
            )
        elif not found and self._show_bubbles:
            self.bubble.show_message(
                "idle",
                "未找到正在运行的 Antigravity 窗口",
                "提示",
                0,
                self._anchor_top_center(),
                3000,
            )

    def _on_quota_alert(self, state: str, title: str, message: str) -> None:
        self.store.update(
            state=state,
            title=title,
            message=message,
            session_id="quota-alert",
            source="quota",
            ttl=None if state == "waiting" else 9.0,
        )
        self._sync_state()

    def _toggle_quota_alerts(self, checked: bool) -> None:
        self._quota_alerts = checked
        self.user_config["quota_alerts"] = checked
        save_user_config(self.user_config)
        if self.quota_monitor is not None:
            self.quota_monitor.set_alerts_enabled(checked)

    def _preview_state(self, state: str) -> None:
        meta = STATES[state]
        msg = meta.default_message or f"预览状态：{meta.label}"
        self.store.update(state=state, message=msg, title="状态预览", source="demo", ttl=None if meta.sticky else 8.0)
        self._sync_state()

    def _clear_all_tasks(self) -> None:
        self.store.clear_all()
        if self.approval_store is not None:
            self.approval_store.clear_all_resolved()
        self.bubble.hide()
        self._refresh_approvals_ui()
        self._sync_state()

    def _set_scale(self, new_scale: float) -> None:
        old_center = self.frameGeometry().center()
        self._scale = new_scale
        self.user_config["scale"] = new_scale
        save_user_config(self.user_config)
        w = int(round(220 * self._scale))
        h = int(round(216 * self._scale))
        self.setFixedSize(w, h)
        self.move(old_center.x() - w // 2, old_center.y() - h // 2)
        self._clamp_to_screen()
        self._save_position()
        self.update()

    def _toggle_topmost(self, checked: bool) -> None:
        self._always_on_top = checked
        self.user_config["always_on_top"] = checked
        save_user_config(self.user_config)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.bubble.set_always_on_top(checked)
        self.approval_card.set_always_on_top(checked)
        self.popover.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.show()

    def _toggle_bubbles(self, checked: bool) -> None:
        self._show_bubbles = checked
        self.user_config["show_bubbles"] = checked
        save_user_config(self.user_config)
        if not checked:
            self.bubble.hide()

    def _toggle_lock(self, checked: bool) -> None:
        self._lock_position = checked
        self.user_config["lock_position"] = checked
        save_user_config(self.user_config)

    def _toggle_follow_cursor(self, checked: bool) -> None:
        self._follow_cursor = checked
        self.user_config["follow_cursor"] = checked
        save_user_config(self.user_config)
        if not checked:
            self.engine.set_cursor_offset(0.0, 0.0, cursor_rel=None, follow_cursor=False)

    def _copy_api_example(self) -> None:
        snippet = (
            f'Invoke-RestMethod -Uri "http://127.0.0.1:{self.port}/state" -Method Post '
            f'-ContentType "application/json" '
            f'-Body \'{{"state":"working","title":"Gemini","message":"正在写代码…"}}\''
        )
        QApplication.clipboard().setText(snippet)
        if self._show_bubbles:
            self.bubble.show_message(
                "idle", "已复制 PowerShell 调用示例到剪贴板！", "API", 0, self._anchor_top_center(), 3000
            )

    def _build_context_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: #181C2E; color: #F1F5F9; border: 1px solid #4338CA; border-radius: 8px; padding: 4px; }"
            "QMenu::item { padding: 6px 18px 6px 14px; border-radius: 5px; }"
            "QMenu::item:selected { background: #3730A3; color: #FFFFFF; }"
            "QMenu::separator { height: 1px; background: rgba(148, 163, 184, 60); margin: 4px 8px; }"
        )

        panel_act = QAction("打开状态面板 (双击)", menu)
        panel_act.triggered.connect(self._toggle_popover)
        menu.addAction(panel_act)

        preview_menu = menu.addMenu("切换预览状态")
        for state in STATE_ORDER:
            meta = STATES[state]
            act = QAction(meta.label, preview_menu)
            act.triggered.connect(lambda _=False, s=state: self._preview_state(s))
            preview_menu.addAction(act)

        clear_act = QAction("清空当前任务", menu)
        clear_act.triggered.connect(self._clear_all_tasks)
        menu.addAction(clear_act)

        menu.addSeparator()

        scale_menu = menu.addMenu("宠物大小")
        scale_group = QActionGroup(scale_menu)
        scale_group.setExclusive(True)
        for s in AVAILABLE_SCALES:
            act = QAction(f"{int(round(s * 100))}%", scale_menu)
            act.setCheckable(True)
            act.setChecked(abs(self._scale - s) < 0.01)
            act.triggered.connect(lambda _=False, val=s: self._set_scale(val))
            scale_group.addAction(act)
            scale_menu.addAction(act)

        top_act = QAction("始终置顶", menu)
        top_act.setCheckable(True)
        top_act.setChecked(self._always_on_top)
        top_act.triggered.connect(self._toggle_topmost)
        menu.addAction(top_act)

        bubble_act = QAction("显示状态气泡", menu)
        bubble_act.setCheckable(True)
        bubble_act.setChecked(self._show_bubbles)
        bubble_act.triggered.connect(self._toggle_bubbles)
        menu.addAction(bubble_act)

        lock_act = QAction("锁定窗口位置", menu)
        lock_act.setCheckable(True)
        lock_act.setChecked(self._lock_position)
        lock_act.triggered.connect(self._toggle_lock)
        menu.addAction(lock_act)

        follow_cursor_act = QAction("鼠标追随", menu)
        follow_cursor_act.setCheckable(True)
        follow_cursor_act.setChecked(self._follow_cursor)
        follow_cursor_act.triggered.connect(self._toggle_follow_cursor)
        menu.addAction(follow_cursor_act)

        if self.quota_monitor is not None:
            quota_alert_act = QAction("额度与重置提醒", menu)
            quota_alert_act.setCheckable(True)
            quota_alert_act.setChecked(self._quota_alerts)
            quota_alert_act.triggered.connect(self._toggle_quota_alerts)
            menu.addAction(quota_alert_act)

            refresh_q_act = QAction("立即刷新额度", menu)
            refresh_q_act.triggered.connect(self._refresh_quota_now)
            menu.addAction(refresh_q_act)

            switch_login_act = QAction("切换 Antigravity 登录…", menu)
            switch_login_act.triggered.connect(self._switch_antigravity_login)
            menu.addAction(switch_login_act)

        if self.approval_store is not None:
            qa_act = QAction("Gemi 快捷审批命令 (60s)", menu)
            qa_act.setCheckable(True)
            qa_act.setChecked(self._quick_approval)
            qa_act.triggered.connect(self._toggle_quick_approval)
            menu.addAction(qa_act)

        if self.extension_manager is not None:
            builtin_list = self.extension_manager.list_builtin_plugins()
            if builtin_list:
                menu.addSeparator()
                pm_menu = menu.addMenu("插件管理")
                for meta in builtin_list:
                    act = QAction(meta.name.replace("&", "&&"), pm_menu)
                    act.setCheckable(True)
                    act.setChecked(meta.enabled)
                    if meta.description:
                        act.setToolTip(meta.description)
                    act.triggered.connect(
                        lambda checked=False, pid=meta.plugin_id, nm=meta.name: self._toggle_builtin_plugin(pid, nm, checked)
                    )
                    pm_menu.addAction(act)

            if self.extension_manager.menu_actions:
                menu.addSeparator()
                target_menu = menu if len(self.extension_manager.menu_actions) <= 4 else menu.addMenu("扩展功能")
                for spec in self.extension_manager.menu_actions:
                    act = QAction(spec.label.replace("&", "&&"), target_menu)
                    act.triggered.connect(lambda _=False, cb=spec.callback: cb())
                    target_menu.addAction(act)

        menu.addSeparator()

        copy_act = QAction(f"复制 HTTP API 示例 (:{self.port})", menu)
        copy_act.triggered.connect(self._copy_api_example)
        menu.addAction(copy_act)

        quit_act = QAction("退出 Gemi", menu)
        quit_act.triggered.connect(QApplication.quit)
        menu.addAction(quit_act)
        return menu

    def _on_tray_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show()
            self.raise_()
            self._toggle_popover()
