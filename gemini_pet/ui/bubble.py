"""Sleek floating status speech bubble widget."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from gemini_pet.config import STATES


class SpeechBubble(QWidget):
    """Frameless dark-glass status pill floating cleanly above the mascot."""

    clicked = Signal()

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
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._state = "idle"
        self._title = ""
        self._message = ""
        self._task_count = 0
        self._auto_hide = QTimer(self)
        self._auto_hide.setSingleShot(True)
        self._auto_hide.timeout.connect(self.hide)

        self._title_font = QFont("Microsoft YaHei UI", 8, QFont.Weight.DemiBold)
        self._msg_font = QFont("Microsoft YaHei UI", 9, QFont.Weight.Normal)
        self._badge_font = QFont("Microsoft YaHei UI", 8, QFont.Weight.Bold)
        self._max_text_width = 210
        self._tail_height = 8

    def show_message(
        self,
        state: str,
        message: str,
        title: str = "",
        task_count: int = 0,
        anchor_top_center: tuple[int, int] = (0, 0),
        duration_ms: int | None = 5500,
    ) -> None:
        if not message and not title:
            self.hide()
            return

        self._state = state
        self._title = title
        self._message = message
        self._task_count = task_count

        # Measure layout cleanly
        fm_msg = self.fontMetrics()
        self.setFont(self._msg_font)
        fm_msg = self.fontMetrics()
        msg_rect = fm_msg.boundingRect(
            0, 0, self._max_text_width, 120,
            Qt.TextFlag.TextWordWrap, self._message,
        )
        self.setFont(self._title_font)
        fm_title = self.fontMetrics()
        header_text = self._header_text()
        header_w = fm_title.horizontalAdvance(header_text) + 34

        content_w = max(118, min(self._max_text_width, max(msg_rect.width(), header_w)))
        pad_x = 14
        pad_y = 10
        header_h = 18
        body_gap = 4 if self._message else 0
        body_h = msg_rect.height() if self._message else 0

        total_w = content_w + pad_x * 2 + 12  # +12 for crisp shadow margin
        total_h = pad_y * 2 + header_h + body_gap + body_h + self._tail_height + 10
        self.resize(total_w, total_h)
        self.reposition(anchor_top_center)
        self.update()
        self.show()

        self._auto_hide.stop()
        if duration_ms is not None and duration_ms > 0:
            self._auto_hide.start(duration_ms)

    def reposition(self, anchor_top_center: tuple[int, int]) -> None:
        ax, ay = anchor_top_center
        screen = QApplication.screenAt(QPoint(int(ax), int(ay))) or QApplication.primaryScreen()
        wh = self.windowHandle()
        if wh is not None and screen is not None and wh.screen() is not screen:
            wh.setScreen(screen)
        x = ax - self.width() // 2
        y = ay - self.height() + 6
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 8, min(x, geo.right() - self.width() - 8))
            y = max(geo.top() + 8, min(y, geo.bottom() - self.height() - 8))
        self.move(x, y)

    def _header_text(self) -> str:
        meta = STATES.get(self._state, STATES["idle"])
        parts = [meta.label]
        if self._title:
            parts.append(self._title)
        if self._task_count >= 2:
            parts.append(f"{self._task_count}个任务")
        return " · ".join(parts)

    def set_always_on_top(self, enabled: bool) -> None:
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            self.hide()
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        meta = STATES.get(self._state, STATES["idle"])
        accent = QColor(meta.accent_hex)

        margin = 6.0
        card_w = self.width() - margin * 2
        card_h = self.height() - margin * 2 - self._tail_height
        card_rect = QRectF(margin, margin, card_w, card_h)
        radius = 14.0

        # Build speech-bubble path with crisp bottom center tail
        path = QPainterPath()
        path.addRoundedRect(card_rect, radius, radius)
        tail_cx = self.width() / 2.0
        tail_top = card_rect.bottom() - 1.0
        tail = QPainterPath()
        tail.moveTo(tail_cx - 7.0, tail_top)
        tail.lineTo(tail_cx, tail_top + self._tail_height)
        tail.lineTo(tail_cx + 7.0, tail_top)
        tail.closeSubpath()
        bubble = path.united(tail)

        # Soft drop shadow
        painter.save()
        painter.translate(0, 2.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(15, 23, 42, 72))
        painter.drawPath(bubble)
        painter.restore()

        # Frosted deep-slate card fill
        bg_grad = QLinearGradient(0, card_rect.top(), 0, card_rect.bottom())
        bg_grad.setColorAt(0.0, QColor(24, 28, 46, 240))
        bg_grad.setColorAt(1.0, QColor(17, 20, 34, 242))
        painter.setBrush(bg_grad)

        border_col = QColor(accent)
        border_col.setAlpha(175 if meta.sticky else 115)
        painter.setPen(QPen(border_col, 1.3))
        painter.drawPath(bubble)

        # Header accent dot
        dot_cx = card_rect.left() + 18.0
        dot_cy = card_rect.top() + 19.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(QPointF(dot_cx, dot_cy), 4.2, 4.2)

        # Header text
        painter.setFont(self._title_font)
        painter.setPen(accent.lighter(135))
        painter.drawText(
            QRectF(card_rect.left() + 28.0, card_rect.top() + 9.0, card_rect.width() - 40.0, 20.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._header_text(),
        )

        # Message body
        if self._message:
            painter.setFont(self._msg_font)
            painter.setPen(QColor(241, 245, 249, 245))
            body_rect = QRectF(
                card_rect.left() + 14.0,
                card_rect.top() + 31.0,
                card_rect.width() - 28.0,
                card_rect.height() - 40.0,
            )
            painter.drawText(
                body_rect,
                Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                self._message,
            )
