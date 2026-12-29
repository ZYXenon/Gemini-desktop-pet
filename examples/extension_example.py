"""Minimal template for a local Gemi extension.

To activate a personal extension:
1. Copy this file to `extensions/hello_ext/extension.py` (or `extensions/hello_ext.py`).
2. Restart Gemi — the `extensions/` folder is gitignored so your personal
   features and `data/extensions/<id>/` storage never touch the open-source repo.
"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


def register(ctx) -> None:
    def build_panel() -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 2, 0, 2)
        lbl = QLabel(f"Hello from local extension!\nData dir: {ctx.data_dir}")
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #CBD5E1; font-size: 11px;")
        lay.addWidget(lbl)
        return box

    ctx.register_panel_tab("示例", build_panel, tab_id="hello:main")
    ctx.register_menu_action(
        "打个招呼 (示例扩展)",
        lambda: ctx.notify(state="completed", title="示例扩展", message="扩展运行正常！", ttl=4.0),
    )
