"""Lightweight local extension host for Gemi.

Auto-discovers local extensions under `<project_root>/extensions/` (gitignored
by default so personal features never pollute the open-source `main` branch):
  - `extensions/<name>/extension.py`
  - `extensions/<name>.py`

Each extension exposes `register(ctx: ExtensionContext) -> None`.
Any load or runtime error is logged and isolated so Gemi never crashes.
"""

from __future__ import annotations

import importlib.util
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from gemini_pet.config import DATA_DIR, PROJECT_ROOT
from gemini_pet.state import PetStateStore

EXTENSIONS_DIR = PROJECT_ROOT / "extensions"


@dataclass
class PanelTabSpec:
    ext_id: str
    tab_id: str
    title: str
    factory: Callable[[], object]


@dataclass
class OverviewWidgetSpec:
    ext_id: str
    factory: Callable[[], object]


@dataclass
class MenuActionSpec:
    ext_id: str
    label: str
    callback: Callable[[], None]


class ExtensionContext:
    """Public, minimal API surface passed to each local extension's `register(ctx)`."""

    def __init__(self, ext_id: str, manager: "ExtensionManager") -> None:
        self.ext_id = ext_id
        self._manager = manager
        self.data_dir = DATA_DIR / "extensions" / ext_id
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def notify(
        self,
        state: str = "idle",
        title: str = "",
        message: str = "",
        ttl: Optional[float] = 6.0,
        show_bubble: bool = True,
        session_id: Optional[str] = None,
    ) -> None:
        """Push a notification/state update safely to Gemi (works from any thread)."""
        self._manager._emit_notify(
            ext_id=self.ext_id,
            state=state,
            title=title or self.ext_id,
            message=message,
            ttl=ttl,
            show_bubble=show_bubble,
            session_id=session_id or f"ext:{self.ext_id}",
        )

    def get_active_tasks(self) -> List[dict]:
        """Return a read-only snapshot of active AI/API tasks currently tracked by Gemi."""
        resolved = self._manager.store.resolve()
        return [
            {
                "session_id": t.session_id,
                "title": t.title,
                "state": t.state,
                "message": t.message,
                "source": t.source,
                "updated_at": t.updated_at,
            }
            for t in resolved.active_tasks
            if t.source not in ("ext", "quota", "demo")
        ]

    def register_panel_tab(
        self,
        title: str,
        widget_factory: Callable[[], object],
        tab_id: Optional[str] = None,
    ) -> None:
        """Register a custom tab inside Gemi's double-click ControlPopover."""
        self._manager.panel_tabs.append(
            PanelTabSpec(
                ext_id=self.ext_id,
                tab_id=tab_id or f"{self.ext_id}:{title}",
                title=title,
                factory=widget_factory,
            )
        )

    def register_overview_widget(self, widget_factory: Callable[[], object]) -> None:
        """Register an optional compact widget shown near the top of the Overview tab."""
        self._manager.overview_widgets.append(
            OverviewWidgetSpec(ext_id=self.ext_id, factory=widget_factory)
        )

    def register_menu_action(self, label: str, callback: Callable[[], None]) -> None:
        """Register an entry under Gemi's right-click menu."""
        self._manager.menu_actions.append(
            MenuActionSpec(ext_id=self.ext_id, label=label, callback=callback)
        )

    def open_panel(self, tab_id: Optional[str] = None) -> None:
        """Open Gemi's status popover, optionally switching straight to `tab_id`."""
        if self._manager._open_panel_cb is not None:
            self._manager._open_panel_cb(tab_id)

    def on_state_change(self, callback: Callable[[], None]) -> None:
        """Subscribe to Gemi state changes (called on the Qt main thread)."""
        self._manager._state_listeners.append((self.ext_id, callback))

    def on_shutdown(self, callback: Callable[[], None]) -> None:
        """Register a cleanup callback invoked when Gemi exits."""
        self._manager._shutdown_listeners.append((self.ext_id, callback))


class ExtensionManager:
    """Discovers, loads, and isolates local extensions under `extensions/`."""

    def __init__(self, store: PetStateStore, extensions_dir: Path = EXTENSIONS_DIR) -> None:
        self.store = store
        self.extensions_dir = Path(extensions_dir)
        self.loaded_ids: List[str] = []
        self.panel_tabs: List[PanelTabSpec] = []
        self.overview_widgets: List[OverviewWidgetSpec] = []
        self.menu_actions: List[MenuActionSpec] = []
        self._state_listeners: List[tuple[str, Callable[[], None]]] = []
        self._shutdown_listeners: List[tuple[str, Callable[[], None]]] = []
        self._notify_cb: Optional[Callable[[str, str, str, Optional[float], bool, str], None]] = None
        self._open_panel_cb: Optional[Callable[[Optional[str]], None]] = None

    def bind_ui(
        self,
        notify_cb: Callable[[str, str, str, Optional[float], bool, str], None],
        open_panel_cb: Callable[[Optional[str]], None],
    ) -> None:
        self._notify_cb = notify_cb
        self._open_panel_cb = open_panel_cb

    def _emit_notify(
        self,
        ext_id: str,
        state: str,
        title: str,
        message: str,
        ttl: Optional[float],
        show_bubble: bool,
        session_id: str,
    ) -> None:
        if self._notify_cb is not None:
            self._notify_cb(state, title, message, ttl, show_bubble, session_id)
            return
        self.store.update(
            state=state,
            title=title,
            message=message,
            session_id=session_id,
            source="ext",
            ttl=ttl,
            show_bubble=show_bubble,
        )

    def discover_and_load(self) -> List[str]:
        if not self.extensions_dir.exists() or not self.extensions_dir.is_dir():
            return []

        candidates: List[tuple[str, Path]] = []
        for entry in sorted(self.extensions_dir.iterdir()):
            if entry.name.startswith(("_", ".")):
                continue
            if entry.is_dir():
                ep = entry / "extension.py"
                if ep.is_file():
                    candidates.append((entry.name, ep))
            elif entry.is_file() and entry.suffix == ".py":
                candidates.append((entry.stem, entry))

        for ext_id, path in candidates:
            self._load_one(ext_id, path)
        return list(self.loaded_ids)

    def _load_one(self, ext_id: str, path: Path) -> None:
        mod_name = f"gemini_pet_ext_{ext_id}"
        try:
            spec = importlib.util.spec_from_file_location(mod_name, str(path))
            if spec is None or spec.loader is None:
                return
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            spec.loader.exec_module(module)
            register = getattr(module, "register", None)
            if not callable(register):
                print(f"[gemini-pet:ext] '{ext_id}' skipped: no register(ctx) found", file=sys.stderr)
                return
            ctx = ExtensionContext(ext_id=ext_id, manager=self)
            register(ctx)
            self.loaded_ids.append(ext_id)
        except Exception:
            print(f"[gemini-pet:ext] Failed to load '{ext_id}':\n{traceback.format_exc()}", file=sys.stderr)

    def notify_state_change(self) -> None:
        for ext_id, cb in list(self._state_listeners):
            try:
                cb()
            except Exception:
                print(f"[gemini-pet:ext] state listener error in '{ext_id}':\n{traceback.format_exc()}", file=sys.stderr)

    def shutdown(self) -> None:
        for ext_id, cb in list(self._shutdown_listeners):
            try:
                cb()
            except Exception:
                print(f"[gemini-pet:ext] shutdown error in '{ext_id}':\n{traceback.format_exc()}", file=sys.stderr)
