"""Sleek floating approval & question reminder card anchored above Gemi."""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gemini_pet.approvals import ApprovalItem


class ApprovalCard(QWidget):
    """Floating card for `run_command` Allow / Deny / Handoff approval (60s timer)."""

    decided = Signal(str, str)  # (approval_id, "allow" | "deny" | "ask" | "trust_session")

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._item: Optional[ApprovalItem] = None

        self._countdown = QTimer(self)
        self._countdown.timeout.connect(self._tick)

        self._build_ui()

    def _build_ui(self) -> None:
        self.setFixedWidth(316)
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(7)

        head = QHBoxLayout()
        self._head_lbl = QLabel("⚡ 命令待审批")
        self._head_lbl.setStyleSheet("color: #FBBF24; font-weight: 700; font-size: 12px;")
        head.addWidget(self._head_lbl)
        head.addStretch()
        self._timer_lbl = QLabel("60s")
        self._timer_lbl.setFixedHeight(20)
        self._timer_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._timer_lbl.setStyleSheet(
            "color: #FDE68A; background: rgba(180, 83, 9, 130);"
            "border-radius: 6px; padding: 0px 7px; font-size: 10px; font-weight: 600;"
        )
        head.addWidget(self._timer_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(head)

        self._meta_lbl = QLabel("")
        self._meta_lbl.setStyleSheet("color: #CBD5E1; font-size: 10px;")
        self._meta_lbl.setWordWrap(True)
        root.addWidget(self._meta_lbl)

        self._cmd_lbl = QLabel("")
        self._cmd_lbl.setWordWrap(True)
        self._cmd_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._cmd_lbl.setStyleSheet(
            "color: #F1F5F9; background: rgba(15, 23, 42, 220);"
            "border: 1px solid rgba(148, 163, 184, 65); border-radius: 8px;"
            "padding: 7px 9px; font-family: Consolas, monospace; font-size: 10px;"
        )
        root.addWidget(self._cmd_lbl)

        btns = QHBoxLayout()
        btns.setSpacing(6)

        allow_btn = QPushButton("允许")
        allow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        allow_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #059669; border: none;"
            "border-radius: 7px; padding: 6px 10px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #10B981; }"
        )
        allow_btn.clicked.connect(lambda: self._emit_decision("allow"))
        btns.addWidget(allow_btn, 1)

        deny_btn = QPushButton("拒绝")
        deny_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        deny_btn.setStyleSheet(
            "QPushButton { color: #FFFFFF; background: #DC2626; border: none;"
            "border-radius: 7px; padding: 6px 10px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #EF4444; }"
        )
        deny_btn.clicked.connect(lambda: self._emit_decision("deny"))
        btns.addWidget(deny_btn, 1)

        handoff_btn = QPushButton("交给窗口")
        handoff_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        handoff_btn.setStyleSheet(
            "QPushButton { color: #E2E8F0; background: rgba(51, 65, 85, 230);"
            "border: 1px solid rgba(148, 163, 184, 80); border-radius: 7px;"
            "padding: 6px 8px; font-size: 11px; }"
            "QPushButton:hover { background: rgba(71, 85, 105, 245); }"
        )
        handoff_btn.clicked.connect(lambda: self._emit_decision("ask"))
        btns.addWidget(handoff_btn, 1)

        root.addLayout(btns)

        trust_btn = QPushButton("本会话免审（Turbo / 后续不再弹窗）")
        trust_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        trust_btn.setToolTip("允许本次命令，并将当前会话加入免审名单，之后该会话执行命令不再弹出审批卡片")
        trust_btn.setStyleSheet(
            "QPushButton { color: #A5B4FC; background: rgba(49, 46, 129, 95);"
            "border: 1px solid rgba(129, 140, 248, 85); border-radius: 7px;"
            "padding: 4px 8px; font-size: 10px; }"
            "QPushButton:hover { color: #E0E7FF; background: rgba(67, 56, 202, 165); }"
        )
        trust_btn.clicked.connect(lambda: self._emit_decision("trust_session"))
        root.addWidget(trust_btn)

        self.adjustSize()

    @property
    def current_id(self) -> Optional[str]:
        return self._item.id if self._item is not None else None

    def show_item(self, item: ApprovalItem, anchor_rect) -> None:
        self._item = item
        meta_parts = [item.title] if item.title else []
        if item.summary:
            meta_parts.append(item.summary)
        self._meta_lbl.setText(" · ".join(meta_parts) if meta_parts else "Antigravity 请求执行命令")

        cmd_txt = item.command.strip()
        if len(cmd_txt) > 260:
            cmd_txt = cmd_txt[:257] + "…"
        self._cmd_lbl.setText(cmd_txt or "(empty command)")

        self._tick()
        self.layout().activate()
        self.resize(self.width(), self.sizeHint().height())
        self.position_near(anchor_rect)
        self.show()
        self.raise_()
        self._countdown.start(250)

    def clear_item(self) -> None:
        self._item = None
        self._countdown.stop()
        self.hide()

    def _tick(self) -> None:
        if self._item is None:
            self._countdown.stop()
            self.hide()
            return
        remain = int(max(0.0, self._item.expires_at - time.time()) + 0.99)
        self._timer_lbl.setText(f"{remain}s")
        if remain <= 0:
            self._countdown.stop()
            self.hide()

    def _emit_decision(self, decision: str) -> None:
        if self._item is None:
            return
        aid = self._item.id
        self.clear_item()
        self.decided.emit(aid, decision)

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

    def set_always_on_top(self, enabled: bool) -> None:
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        p.setBrush(QColor(18, 22, 38, 246))
        p.setPen(QPen(QColor(245, 158, 11, 200), 1.5))
        p.drawRoundedRect(rect, 14, 14)
