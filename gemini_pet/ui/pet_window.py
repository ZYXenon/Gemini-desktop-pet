"""Main transparent frameless PySide6 desktop pet window, popover & tray icon."""

from __future__ import annotations

import json
from typing import Optional

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QCursor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from gemini_pet.config import AVAILABLE_SCALES, DEFAULT_PORT, STATE_ORDER, STATES
from gemini_pet.sprite_engine import SpriteEngine, draw_four_point_star
from gemini_pet.state import PetStateStore, ResolvedState, save_user_config
from gemini_pet.ui.bubble import SpeechBubble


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


class ControlPopover(QWidget):
    """Compact dark popover toggled by double-clicking the pet (tasks + state preview)."""

    preview_state = Signal(str)
    clear_tasks = Signal()

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._port = port
        self._build_ui()

    def _build_ui(self) -> None:
        self.setFixedWidth(286)
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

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

        self._status_lbl = QLabel("当前状态：待机中")
        self._status_lbl.setStyleSheet("color: #C7D2FE; font-size: 11px;")
        root.addWidget(self._status_lbl)

        self._tasks_lbl = QLabel("暂无活跃 Gemini 任务")
        self._tasks_lbl.setWordWrap(True)
        self._tasks_lbl.setStyleSheet(
            "color: #CBD5E1; background: rgba(30, 41, 59, 175);"
            "border-radius: 8px; padding: 7px 9px; font-size: 11px;"
        )
        root.addWidget(self._tasks_lbl)

        preview_lbl = QLabel("快速预览状态")
        preview_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; margin-top: 2px;")
        root.addWidget(preview_lbl)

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
        root.addLayout(grid)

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
        self.adjustSize()

    def update_status(self, resolved: ResolvedState) -> None:
        meta = STATES.get(resolved.state, STATES["idle"])
        self._status_lbl.setText(f"当前状态：<b style='color:{meta.accent_hex}'>{meta.label}</b>")
        if resolved.active_tasks:
            lines = []
            for t in resolved.active_tasks[:4]:
                t_meta = STATES.get(t.state, STATES["idle"])
                label = f"[{t_meta.short_label}]"
                title = f" {t.title}:" if t.title else ""
                msg = t.message or t_meta.default_message
                lines.append(f"{label}{title} {msg}")
            self._tasks_lbl.setText("\n".join(lines))
        else:
            self._tasks_lbl.setText("暂无活跃 Gemini 任务（等待 CLI Hook 或 HTTP 调用）")
        self.adjustSize()

    def position_near(self, anchor_rect) -> None:
        screen = self.screen()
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

    def __init__(
        self,
        store: PetStateStore,
        user_config: dict,
        port: int = DEFAULT_PORT,
    ) -> None:
        super().__init__(None)
        self.store = store
        self.user_config = user_config
        self.port = port
        self._scale = float(user_config.get("scale", 1.0))
        self._always_on_top = bool(user_config.get("always_on_top", True))
        self._show_bubbles = bool(user_config.get("show_bubbles", True))
        self._lock_position = bool(user_config.get("lock_position", False))

        self._dragging = False
        self._drag_moved = False
        self._drag_offset = QPoint()
        self._hovered = False
        self._last_bubble_token = -1
        self._current_resolved = self.store.resolve()

        self.engine = SpriteEngine()
        self.bubble = SpeechBubble()
        self.bubble.clicked.connect(self._on_bubble_clicked)

        self.popover = ControlPopover(port=port)
        self.popover.preview_state.connect(self._preview_state)
        self.popover.clear_tasks.connect(self._clear_all_tasks)

        self._init_window()
        self._init_tray()
        self._apply_geometry()

        self.state_changed_signal.connect(self._refresh_state_immediately)

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._on_frame)
        self._anim_timer.start(16)  # ~60 FPS

        self._state_timer = QTimer(self)
        self._state_timer.timeout.connect(self._sync_state)
        self._state_timer.start(250)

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
            self.popover.update_status(resolved)

        meta = STATES.get(resolved.state, STATES["idle"])
        if resolved.bubble_token != self._last_bubble_token:
            self._last_bubble_token = resolved.bubble_token
            if self._show_bubbles and (resolved.message or resolved.title):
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

    def _on_frame(self) -> None:
        # Track global cursor offset softly for living companion feel
        cursor_pos = QCursor.pos()
        center = self.frameGeometry().center()
        dx = (cursor_pos.x() - center.x()) / 380.0
        dy = (cursor_pos.y() - center.y()) / 380.0
        self.engine.set_cursor_offset(dx, dy)
        self.engine.step(0.016, self._current_resolved.state)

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
            state=self._current_resolved.state,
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

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_moved = False
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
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
        if self._dragging and not self._lock_position:
            delta = event.globalPosition().toPoint() - self._drag_offset - self.frameGeometry().topLeft()
            if delta.manhattanLength() > 3:
                self._drag_moved = True
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            if self.bubble.isVisible():
                self.bubble.reposition(self._anchor_top_center())
            if self.popover.isVisible():
                self.popover.position_near(self.frameGeometry())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor if not self._lock_position else Qt.CursorShape.PointingHandCursor)
            if self._drag_moved:
                self._clamp_to_screen()
                self._save_position()
            else:
                self._on_pet_clicked()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_popover()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _on_pet_clicked(self) -> None:
        self.engine.trigger_pat()
        resolved = self.store.resolve()
        if resolved.state in ("waiting", "error", "completed"):
            self.store.dismiss_current_alert()
            self.bubble.hide()
            self._sync_state()
        elif resolved.state == "sleeping":
            self.store.wake_up()
            self._sync_state()
            if self._show_bubbles:
                self.bubble.show_message(
                    "idle", "唔…我醒啦，随时准备待命！", "Gemi", 0, self._anchor_top_center(), 3000
                )
        elif resolved.active_tasks and self._show_bubbles:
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
            self.popover.update_status(self._current_resolved)
            self.popover.position_near(self.frameGeometry())
            self.popover.show()
            self.popover.raise_()

    def _preview_state(self, state: str) -> None:
        meta = STATES[state]
        msg = meta.default_message or f"预览状态：{meta.label}"
        self.store.update(state=state, message=msg, title="状态预览", source="demo", ttl=None if meta.sticky else 8.0)
        self._sync_state()

    def _clear_all_tasks(self) -> None:
        self.store.clear_all()
        self.bubble.hide()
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
