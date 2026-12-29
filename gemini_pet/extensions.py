"""Lightweight plugin & local extension host for Gemi.

Supports two clean directories (both store user data separately under gitignored `data/extensions/<id>/`):
  - `plugins/`    — Built-in optional plugins tracked in Git. Users toggle each
                    plugin on/off via right-click -> 「插件管理」 (saved in
                    `data/user_config.json` under `"plugins"`).
  - `extensions/` — Personal/private local extensions (gitignored). Always
                    auto-loaded when present so private scripts never touch Git.

Each plugin/extension exposes `register(ctx: ExtensionContext) -> None`.
Built-in plugins may also define module-level constants (parsed via AST so
disabled plugins are never imported):
  PLUGIN_NAME = "Running & Todo"
  PLUGIN_DESC = "Short description"
  DEFAULT_ENABLED = True
"""

from __future__ import annotations

import ast
import importlib.util
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from gemini_pet.config import DATA_DIR, PROJECT_ROOT
from gemini_pet.state import PetStateStore

PLUGINS_DIR = PROJECT_ROOT / "plugins"
EXTENSIONS_DIR = PROJECT_ROOT / "extensions"


@dataclass
class PluginMeta:
    plugin_id: str
    path: Path
    name: str
    description: str
    default_enabled: bool
    enabled: bool
    loaded: bool = False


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


def _read_plugin_meta_ast(plugin_id: str, path: Path) -> tuple[str, str, bool]:
    """Read PLUGIN_NAME / PLUGIN_DESC / DEFAULT_ENABLED without executing module code."""
    name = plugin_id
    desc = ""
    default_enabled = True
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            target = node.targets[0]
            if not isinstance(target, ast.Name):
                continue
            try:
                val = ast.literal_eval(node.value)
            except Exception:
                continue
            if target.id == "PLUGIN_NAME" and isinstance(val, str) and val.strip():
                name = val.strip()
            elif target.id == "PLUGIN_DESC" and isinstance(val, str):
                desc = val.strip()
            elif target.id == "DEFAULT_ENABLED" and isinstance(val, bool):
                default_enabled = val
    except Exception:
        pass
    return name, desc, default_enabled


class ExtensionContext:
    """Public, minimal API surface passed to each plugin's `register(ctx)`."""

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
    """Discovers, toggles, loads, and isolates built-in `plugins/` and local `extensions/`."""

    def __init__(
        self,
        store: PetStateStore,
        extensions_dir: Path = EXTENSIONS_DIR,
        plugins_dir: Path = PLUGINS_DIR,
        plugin_config: Optional[Dict[str, bool]] = None,
    ) -> None:
        self.store = store
        self.extensions_dir = Path(extensions_dir)
        self.plugins_dir = Path(plugins_dir)
        self._plugin_config: Dict[str, bool] = (
            {str(k): bool(v) for k, v in plugin_config.items()}
            if isinstance(plugin_config, dict)
            else {}
        )
        self.builtin_plugins: List[PluginMeta] = []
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

    def list_builtin_plugins(self) -> List[PluginMeta]:
        return list(self.builtin_plugins)

    def get_plugin_config(self) -> Dict[str, bool]:
        return dict(self._plugin_config)

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> Dict[str, bool]:
        self._plugin_config[plugin_id] = bool(enabled)
        return dict(self._plugin_config)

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

    @staticmethod
    def _scan_dir(base: Path) -> List[tuple[str, Path]]:
        if not base.exists() or not base.is_dir():
            return []
        found: List[tuple[str, Path]] = []
        for entry in sorted(base.iterdir()):
            if entry.name.startswith(("_", ".")):
                continue
            if entry.is_dir():
                ep = entry / "extension.py"
                if ep.is_file():
                    found.append((entry.name, ep))
            elif entry.is_file() and entry.suffix == ".py":
                found.append((entry.stem, entry))
        return found

    def discover_and_load(self) -> List[str]:
        self.builtin_plugins = []
        loaded_names: set[str] = set()

        # 1. Built-in optional plugins (`plugins/` — toggleable in user_config.json)
        for pid, path in self._scan_dir(self.plugins_dir):
            name, desc, default_en = _read_plugin_meta_ast(pid, path)
            enabled = self._plugin_config.get(pid, default_en)
            meta = PluginMeta(
                plugin_id=pid,
                path=path,
                name=name,
                description=desc,
                default_enabled=default_en,
                enabled=enabled,
            )
            self.builtin_plugins.append(meta)
            if enabled:
                if self._load_one(pid, path, prefix="gemini_pet_plugin"):
                    meta.loaded = True
                    loaded_names.add(pid)

        # 2. Local private extensions (`extensions/` — gitignored, always loaded)
        for ext_id, path in self._scan_dir(self.extensions_dir):
            if ext_id in loaded_names:
                continue
            if self._load_one(ext_id, path, prefix="gemini_pet_ext"):
                loaded_names.add(ext_id)

        return list(self.loaded_ids)

    def _load_one(self, ext_id: str, path: Path, prefix: str = "gemini_pet_ext") -> bool:
        mod_name = f"{prefix}_{ext_id}"
        try:
            spec = importlib.util.spec_from_file_location(mod_name, str(path))
            if spec is None or spec.loader is None:
                return False
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            spec.loader.exec_module(module)
            register = getattr(module, "register", None)
            if not callable(register):
                print(f"[gemini-pet:ext] '{ext_id}' skipped: no register(ctx) found", file=sys.stderr)
                return False
            ctx = ExtensionContext(ext_id=ext_id, manager=self)
            register(ctx)
            self.loaded_ids.append(ext_id)
            return True
        except Exception:
            print(f"[gemini-pet:ext] Failed to load '{ext_id}':\n{traceback.format_exc()}", file=sys.stderr)
            return False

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
