"""Entry point for Gemini Desktop Pet (Gemi)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

# Ensure clean HiDPI rendering on Windows
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

from PySide6.QtWidgets import QApplication  # noqa: E402

from gemini_pet.approvals import ApprovalStore  # noqa: E402
from gemini_pet.config import DEFAULT_HOST, DEFAULT_PORT  # noqa: E402
from gemini_pet.extensions import ExtensionManager  # noqa: E402
from gemini_pet.quota import QuotaMonitor  # noqa: E402
from gemini_pet.server import PetControlServer  # noqa: E402
from gemini_pet.state import PetStateStore, load_user_config  # noqa: E402
from gemini_pet.ui.pet_window import GeminiPetWindow  # noqa: E402


def _already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.35) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("ok"))
    except Exception:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemi - Gemini Desktop Pet")
    parser.add_argument("--port", type=int, default=None, help=f"Local HTTP API port (default: {DEFAULT_PORT})")
    parser.add_argument("--sleep-timeout", type=float, default=None, help="Idle seconds before sleeping")
    args = parser.parse_args()

    cfg = load_user_config()
    port = int(args.port or cfg.get("port", DEFAULT_PORT))
    if _already_running(port):
        return 0

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Gemini Desktop Pet")
    app.setStyleSheet(
        "QToolTip { color: #F8FAFC; background-color: #181C2E; "
        "border: 1px solid #4338CA; border-radius: 6px; padding: 4px 8px; font-size: 11px; }"
    )

    sleep_timeout = float(args.sleep_timeout if args.sleep_timeout is not None else cfg.get("sleep_timeout", 120.0))

    store = PetStateStore(sleep_timeout=sleep_timeout)
    quota_monitor = QuotaMonitor(enabled_alerts=bool(cfg.get("quota_alerts", True)))
    approval_store = ApprovalStore(
        enabled=bool(cfg.get("quick_approval", True)),
        trusted_sessions=cfg.get("trusted_sessions") if isinstance(cfg.get("trusted_sessions"), list) else None,
    )
    extension_manager = ExtensionManager(
        store=store,
        plugin_config=cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else None,
    )
    extension_manager.discover_and_load()
    window = GeminiPetWindow(
        store=store,
        user_config=cfg,
        port=port,
        quota_monitor=quota_monitor,
        approval_store=approval_store,
        extension_manager=extension_manager,
    )

    quota_monitor._on_update = window.quota_updated_signal.emit
    quota_monitor._on_alert = window.quota_alert_signal.emit
    quota_monitor.start()

    server = PetControlServer(
        store=store,
        host=DEFAULT_HOST,
        port=port,
        on_state_change=window.state_changed_signal.emit,
        quota_monitor=quota_monitor,
        approval_store=approval_store,
        on_approval_change=window.approval_changed_signal.emit,
    )
    server.start()
    if not server.started_ok and server.bind_error:
        print(f"[gemini-pet] Warning: could not bind HTTP server on {DEFAULT_HOST}:{port}: {server.bind_error}", file=sys.stderr)

    window.show()
    exit_code = app.exec()
    extension_manager.shutdown()
    quota_monitor.stop()
    server.stop()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
