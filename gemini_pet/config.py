"""Central configuration, paths, and state definitions for Gemini Desktop Pet."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = PROJECT_ROOT / "assets"
RAW_SPRITES_DIR = ASSETS_DIR / "raw"
SPRITES_DIR = ASSETS_DIR / "sprites"
SPRITESHEET_PATH = ASSETS_DIR / "spritesheet.png"
MANIFEST_PATH = ASSETS_DIR / "manifest.json"
DATA_DIR = PROJECT_ROOT / "data"
USER_CONFIG_PATH = DATA_DIR / "user_config.json"
STATUS_FILE_PATH = DATA_DIR / "status.json"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47621
DEFAULT_SCALE = 1.0
AVAILABLE_SCALES = (0.75, 1.0, 1.25, 1.5)
SLEEP_TIMEOUT_SECONDS = 120.0
COMPLETED_HOLD_SECONDS = 6.0
DEFAULT_SESSION_STALE_SECONDS = 600.0
WORKING_STALE_SECONDS = 180.0
SPRITE_CELL_SIZE = 384


@dataclass(frozen=True)
class StateMeta:
    key: str
    label: str
    short_label: str
    priority: int
    accent_hex: str
    badge_text: str
    default_message: str
    sticky: bool = False  # Keep visible until cleared/clicked/replaced


STATES: Dict[str, StateMeta] = {
    "waiting": StateMeta(
        key="waiting",
        label="等待确认",
        short_label="确认",
        priority=100,
        accent_hex="#F59E0B",
        badge_text="!",
        default_message="需要你的确认才能继续哦～",
        sticky=True,
    ),
    "error": StateMeta(
        key="error",
        label="出错了",
        short_label="错误",
        priority=90,
        accent_hex="#EF4444",
        badge_text="×",
        default_message="哎呀，任务遇到一点问题…",
        sticky=True,
    ),
    "working": StateMeta(
        key="working",
        label="执行中",
        short_label="工作中",
        priority=70,
        accent_hex="#4285F4",
        badge_text="⚙",
        default_message="正在努力执行任务…",
    ),
    "thinking": StateMeta(
        key="thinking",
        label="思考中",
        short_label="思考",
        priority=60,
        accent_hex="#8B5CF6",
        badge_text="✦",
        default_message="正在认真思考中…",
    ),
    "completed": StateMeta(
        key="completed",
        label="已完成",
        short_label="完成",
        priority=50,
        accent_hex="#10B981",
        badge_text="✓",
        default_message="任务完成啦！",
    ),
    "idle": StateMeta(
        key="idle",
        label="待机中",
        short_label="待机",
        priority=10,
        accent_hex="#6366F1",
        badge_text="",
        default_message="",
    ),
    "sleeping": StateMeta(
        key="sleeping",
        label="休眠中",
        short_label="休眠",
        priority=0,
        accent_hex="#64748B",
        badge_text="z",
        default_message="",
    ),
}

STATE_ORDER = (
    "idle",
    "thinking",
    "working",
    "waiting",
    "completed",
    "error",
    "sleeping",
)

STATE_ALIASES = {
    "idle": "idle",
    "ready": "idle",
    "standby": "idle",
    "sleep": "sleeping",
    "sleeping": "sleeping",
    "zzz": "sleeping",
    "think": "thinking",
    "thinking": "thinking",
    "reasoning": "thinking",
    "planning": "thinking",
    "work": "working",
    "working": "working",
    "running": "working",
    "executing": "working",
    "tool": "working",
    "coding": "working",
    "wait": "waiting",
    "waiting": "waiting",
    "needs_input": "waiting",
    "blocked": "waiting",
    "approval": "waiting",
    "permission": "waiting",
    "notification": "waiting",
    "done": "completed",
    "complete": "completed",
    "completed": "completed",
    "success": "completed",
    "finished": "completed",
    "error": "error",
    "failed": "error",
    "fail": "error",
}


def normalize_state(raw: str | None) -> str:
    """Normalize arbitrary state aliases into one of the canonical state keys."""
    if not raw:
        return "idle"
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    return STATE_ALIASES.get(key, "idle")


def ensure_runtime_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SPRITES_DIR.mkdir(parents=True, exist_ok=True)
