"""Official `agy usage --json` quota monitor with dual-account snapshot countdowns.

Privacy & safety:
- Uses ONLY the officially documented `agy usage --json` CLI command.
- Never reads browser cookies, credentials, tokens, or undocumented endpoints.
- Stores ONLY user-chosen labels (e.g. "账号 A" / "账号 B"), remaining fractions,
  and public reset timestamps in `data/quota_accounts.json`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from gemini_pet.config import DATA_DIR, ensure_runtime_dirs

QUOTA_STATE_PATH = DATA_DIR / "quota_accounts.json"
DEFAULT_POLL_INTERVAL = 180.0  # 3 minutes (zero tokens consumed)
LOW_WARN_FRACTION = 0.20
LOW_CRIT_FRACTION = 0.05
RESET_SOON_SECONDS = 15 * 60
DEFAULT_ACCOUNTS = ("账号 A", "账号 B")


def find_agy_executable() -> Optional[str]:
    on_path = shutil.which("agy")
    if on_path:
        return on_path
    candidates = [
        Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
        Path.home() / ".local" / "bin" / "agy",
    ]
    for cand in candidates:
        if cand.exists():
            return str(cand)
    return None


def parse_iso_utc(raw: str | None) -> Optional[float]:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def format_countdown(reset_ts: Optional[float], now: Optional[float] = None) -> str:
    if reset_ts is None:
        return "未开始计窗"
    ref = time.time() if now is None else now
    diff = reset_ts - ref
    if diff <= 0:
        return "已到重置时间"
    total_min = int((diff + 59) // 60)
    days, rem = divmod(total_min, 1440)
    hours, mins = divmod(rem, 60)
    if days > 0:
        return f"{days}天{hours}h"
    if hours > 0:
        return f"{hours}h{mins:02d}m"
    return f"{mins}m"


def format_local_clock(reset_ts: Optional[float]) -> str:
    if reset_ts is None:
        return ""
    dt = datetime.fromtimestamp(reset_ts)
    today = datetime.now().date()
    if dt.date() == today:
        return dt.strftime("%H:%M")
    return dt.strftime("%m-%d %H:%M")


@dataclass
class QuotaBucket:
    id: str
    group: str
    window: str  # "5h", "weekly", etc.
    label: str
    remaining_fraction: float
    reset_time: Optional[str] = None
    reset_ts: Optional[float] = None

    @property
    def percent(self) -> int:
        return int(round(max(0.0, min(1.0, self.remaining_fraction)) * 100))

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "group": self.group,
            "window": self.window,
            "label": self.label,
            "remaining_fraction": self.remaining_fraction,
            "reset_time": self.reset_time,
            "reset_ts": self.reset_ts,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "QuotaBucket":
        rt = data.get("reset_time")
        rts = data.get("reset_ts")
        if rts is None and rt:
            rts = parse_iso_utc(rt)
        return cls(
            id=str(data.get("id", "")),
            group=str(data.get("group", "")),
            window=str(data.get("window", "")),
            label=str(data.get("label", "")),
            remaining_fraction=float(data.get("remaining_fraction", 1.0)),
            reset_time=str(rt) if rt else None,
            reset_ts=float(rts) if rts is not None else None,
        )


@dataclass
class AccountSnapshot:
    label: str
    updated_at: float = 0.0
    buckets: List[QuotaBucket] = field(default_factory=list)

    def get_bucket(self, bucket_id: str) -> Optional[QuotaBucket]:
        for b in self.buckets:
            if b.id == bucket_id:
                return b
        return None

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "updated_at": self.updated_at,
            "buckets": [b.to_dict() for b in self.buckets],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AccountSnapshot":
        return cls(
            label=str(data.get("label", "")),
            updated_at=float(data.get("updated_at", 0.0) or 0.0),
            buckets=[QuotaBucket.from_dict(b) for b in data.get("buckets", []) if isinstance(b, dict)],
        )


def parse_agy_usage_json(payload: dict) -> List[QuotaBucket]:
    """Parse the official `agy usage --json` structure into flat QuotaBuckets."""
    buckets: List[QuotaBucket] = []
    cmd = payload.get("command") or {}
    data = cmd.get("data") or {}
    groups = data.get("groups") or []
    for grp in groups:
        gname = str(grp.get("name") or "")
        for b in grp.get("buckets") or []:
            rt = b.get("reset_time")
            buckets.append(
                QuotaBucket(
                    id=str(b.get("id") or ""),
                    group=gname,
                    window=str(b.get("window") or ""),
                    label=str(b.get("name") or ""),
                    remaining_fraction=float(b.get("remaining_fraction", 1.0)),
                    reset_time=str(rt) if rt else None,
                    reset_ts=parse_iso_utc(str(rt)) if rt else None,
                )
            )
    return buckets


class QuotaMonitor:
    """Background quota poller, dual-account snapshot store, and alert emitter."""

    def __init__(
        self,
        on_alert: Optional[Callable[[str, str, str], None]] = None,
        on_update: Optional[Callable[[], None]] = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        enabled_alerts: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._on_alert = on_alert
        self._on_update = on_update
        self._poll_interval = max(30.0, float(poll_interval))
        self._enabled_alerts = bool(enabled_alerts)
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._active_label: str = DEFAULT_ACCOUNTS[0]
        self._accounts: Dict[str, AccountSnapshot] = {}
        self._last_error: str = ""
        self._last_poll_at: float = 0.0
        self._fetching: bool = False
        self._fired_alerts: set[tuple[str, str, str, str]] = set()
        self._agy_path: Optional[str] = find_agy_executable()

        self._load_state()

    def _load_state(self) -> None:
        ensure_runtime_dirs()
        if not QUOTA_STATE_PATH.exists():
            return
        try:
            raw = json.loads(QUOTA_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                active = raw.get("active_label")
                if active:
                    self._active_label = str(active)
                for lbl, snap in (raw.get("accounts") or {}).items():
                    if isinstance(snap, dict):
                        self._accounts[str(lbl)] = AccountSnapshot.from_dict(snap)
        except Exception:
            pass

    def _save_state(self) -> None:
        ensure_runtime_dirs()
        try:
            data = {
                "active_label": self._active_label,
                "accounts": {k: v.to_dict() for k, v in self._accounts.items()},
            }
            QUOTA_STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="gemini-pet-quota", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def refresh_now(self) -> None:
        self._wake_event.set()

    def set_alerts_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled_alerts = bool(enabled)

    def switch_active_account(self, label: str | None = None) -> str:
        """Toggle between 账号 A / 账号 B (or set a specific label) and immediately refresh."""
        with self._lock:
            if label:
                self._active_label = label
            else:
                self._active_label = DEFAULT_ACCOUNTS[1] if self._active_label == DEFAULT_ACCOUNTS[0] else DEFAULT_ACCOUNTS[0]
            new_label = self._active_label
            self._save_state()
        self._wake_event.set()
        if self._on_update:
            self._on_update()
        return new_label

    def launch_official_account_switch(self) -> tuple[bool, str]:
        """Open a visible terminal running the official `agy logout` then `agy login`.

        Never touches credential files or OAuth tokens directly. Once the user
        completes browser sign-in, refreshes quota so auto-detect switches the
        panel label cleanly.
        """
        if not self._agy_path:
            self._agy_path = find_agy_executable()
        if not self._agy_path:
            return False, "未检测到 agy CLI，无法发起切换登录"

        if os.name == "nt":
            escaped = self._agy_path.replace("'", "''")
            ps_cmd = (
                "Write-Host '=== Gemi · 切换 Antigravity 账号 ===' -ForegroundColor Cyan; "
                "Write-Host '正在退出当前登录并打开浏览器，请在浏览器中选择目标 Google 账号…' -ForegroundColor Gray; "
                f"& '{escaped}' logout; "
                f"& '{escaped}' login; "
                "if ($LASTEXITCODE -eq 0) { "
                "  Write-Host '登录完成！Gemi 将自动刷新并识别新账号…' -ForegroundColor Green; "
                "  Start-Sleep -Seconds 2 "
                "} else { "
                "  Write-Host '登录未完成或已取消，按回车关闭窗口…' -ForegroundColor Yellow; "
                "  Read-Host | Out-Null "
                "}"
            )
            creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
            try:
                proc = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
                    creationflags=creationflags,
                )
            except Exception as exc:
                return False, f"启动终端失败：{exc}"
        else:
            return False, "当前平台请手动在终端执行 agy logout && agy login"

        def _wait_and_refresh() -> None:
            try:
                proc.wait(timeout=300)
            except Exception:
                return
            self.refresh_now()

        threading.Thread(target=_wait_and_refresh, name="gemini-pet-login-wait", daemon=True).start()
        return True, "已打开官方登录终端，请在浏览器中完成切号～"

    @staticmethod
    def _weekly_reset_ts(buckets: List[QuotaBucket]) -> Optional[float]:
        for b in buckets:
            if b.id == "gemini-weekly" and b.reset_ts is not None:
                return b.reset_ts
        return None

    def _auto_detect_account_locked(self, buckets: List[QuotaBucket], now: float) -> Optional[str]:
        """Detect account switch from the gemini-weekly reset_time fingerprint.

        Returns the new active label if switched automatically, else None.
        """
        new_w = self._weekly_reset_ts(buckets)
        if new_w is None:
            return None

        active_snap = self._accounts.get(self._active_label)
        active_w = self._weekly_reset_ts(active_snap.buckets) if active_snap else None

        # Same weekly reset anchor (±15 min) -> definitely same account
        if active_w is not None and abs(new_w - active_w) <= 900.0:
            return None

        # 1. Exact match against any OTHER saved account's weekly reset anchor
        for lbl, snap in self._accounts.items():
            if lbl == self._active_label:
                continue
            ow = self._weekly_reset_ts(snap.buckets)
            if ow is not None and abs(new_w - ow) <= 900.0:
                self._active_label = lbl
                return lbl

        # 2. Weekly anchor shifted by > 1h BEFORE the active account's week expired
        #    -> user switched to a different account whose snapshot isn't saved yet
        if active_w is not None and abs(new_w - active_w) > 3600.0 and now < active_w - 600.0:
            other_lbl = DEFAULT_ACCOUNTS[1] if self._active_label == DEFAULT_ACCOUNTS[0] else DEFAULT_ACCOUNTS[0]
            if other_lbl not in self._accounts:
                self._active_label = other_lbl
                return other_lbl
            # If both slots already exist with different anchors, keep active overwritten safely
            # unless the other slot's snapshot is much older and already expired
            other_w = self._weekly_reset_ts(self._accounts[other_lbl].buckets)
            if other_w is not None and now >= other_w:
                self._active_label = other_lbl
                return other_lbl

        return None

    def get_view(self) -> dict:
        with self._lock:
            other_label = DEFAULT_ACCOUNTS[1] if self._active_label == DEFAULT_ACCOUNTS[0] else DEFAULT_ACCOUNTS[0]
            active_snap = self._accounts.get(self._active_label)
            other_snap = self._accounts.get(other_label)
            return {
                "agy_available": self._agy_path is not None,
                "active_label": self._active_label,
                "other_label": other_label,
                "active": active_snap.to_dict() if active_snap else None,
                "other": other_snap.to_dict() if other_snap else None,
                "last_poll_at": self._last_poll_at,
                "last_error": self._last_error,
                "fetching": self._fetching,
                "alerts_enabled": self._enabled_alerts,
            }

    def _loop(self) -> None:
        # Initial quick fetch shortly after startup
        if self._stop_event.wait(2.5):
            return
        while not self._stop_event.is_set():
            self._poll_once()
            # Also check countdown alerts every ~30s even between subprocess polls
            elapsed = 0.0
            while elapsed < self._poll_interval and not self._stop_event.is_set():
                if self._wake_event.wait(timeout=30.0):
                    self._wake_event.clear()
                    break
                elapsed += 30.0
                self._check_inactive_reset_alerts()

    def _poll_once(self) -> None:
        if not self._agy_path:
            self._agy_path = find_agy_executable()
        if not self._agy_path:
            with self._lock:
                self._last_error = "未检测到 agy CLI"
            return

        with self._lock:
            self._fetching = True
        if self._on_update:
            self._on_update()

        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
            proc = subprocess.run(
                [self._agy_path, "usage", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=25,
                creationflags=creationflags,
            )
            if proc.returncode != 0:
                raise RuntimeError((proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:80])
            payload = json.loads(proc.stdout)
            buckets = parse_agy_usage_json(payload)
            if not buckets:
                raise RuntimeError("返回数据为空")

            now = time.time()
            auto_switched_to: Optional[str] = None
            with self._lock:
                auto_switched_to = self._auto_detect_account_locked(buckets, now)
                prev_snap = self._accounts.get(self._active_label)
                self._accounts[self._active_label] = AccountSnapshot(
                    label=self._active_label,
                    updated_at=now,
                    buckets=buckets,
                )
                self._last_poll_at = now
                self._last_error = ""
                self._save_state()
                active_lbl = self._active_label

            if auto_switched_to and self._on_alert and self._enabled_alerts:
                self._on_alert("idle", "已自动识别切号", f"当前已切换为【{auto_switched_to}】额度视图～")

            self._evaluate_active_alerts(active_lbl, prev_snap, buckets, now)
            self._check_inactive_reset_alerts(now)
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)[:60]
        finally:
            with self._lock:
                self._fetching = False
            if self._on_update:
                self._on_update()

    def _emit_once(self, key: tuple[str, str, str, str], state: str, title: str, message: str) -> None:
        with self._lock:
            if not self._enabled_alerts or key in self._fired_alerts:
                return
            self._fired_alerts.add(key)
        if self._on_alert:
            self._on_alert(state, title, message)

    def _evaluate_active_alerts(
        self,
        label: str,
        prev_snap: Optional[AccountSnapshot],
        buckets: List[QuotaBucket],
        now: float,
    ) -> None:
        for b in buckets:
            if b.id not in ("gemini-5h", "gemini-weekly"):
                continue
            rt_key = b.reset_time or "none"
            win_name = "5h" if b.window == "5h" else "周"
            clock = format_local_clock(b.reset_ts)

            # Detect active reset completion
            if prev_snap is not None:
                old_b = prev_snap.get_bucket(b.id)
                if old_b is not None:
                    jumped = (
                        (old_b.reset_ts and b.reset_ts and b.reset_ts > old_b.reset_ts + 60)
                        or (b.remaining_fraction - old_b.remaining_fraction >= 0.25)
                    )
                    if jumped:
                        self._emit_once(
                            (label, b.id, rt_key, "reset_done"),
                            "completed",
                            f"{label} · 额度已刷新",
                            f"Gemini {win_name} 额度已重置，当前 {b.percent}%！",
                        )

            # Low quota warnings (focus on 5h window first, also warn if weekly <= 15%)
            if b.id == "gemini-5h":
                if b.remaining_fraction <= LOW_CRIT_FRACTION:
                    hint = f"将于 {clock} 重置" if clock else "即将见底"
                    self._emit_once(
                        (label, b.id, rt_key, "low_5"),
                        "error",
                        f"{label} · 额度告急",
                        f"Gemini 5h 仅剩 {b.percent}%，{hint}，准备切号吧～",
                    )
                elif b.remaining_fraction <= LOW_WARN_FRACTION:
                    hint = f"，{clock} 重置" if clock else ""
                    self._emit_once(
                        (label, b.id, rt_key, "low_20"),
                        "waiting",
                        f"{label} · 额度偏低",
                        f"Gemini 5h 剩余 {b.percent}%{hint}，注意分配哦～",
                    )

                # Approaching reset warning
                if b.reset_ts is not None:
                    secs_left = b.reset_ts - now
                    if 0 < secs_left <= RESET_SOON_SECONDS and b.remaining_fraction < 0.90:
                        mins = max(1, int((secs_left + 59) // 60))
                        self._emit_once(
                            (label, b.id, rt_key, "soon_15"),
                            "idle",
                            f"{label} · 即将刷新",
                            f"Gemini 5h 还有 {mins} 分钟重置（当前剩 {b.percent}%）！",
                        )
            elif b.id == "gemini-weekly" and b.remaining_fraction <= 0.15:
                hint = f"，{clock} 重置" if clock else ""
                self._emit_once(
                    (label, b.id, rt_key, "low_weekly"),
                    "waiting",
                    f"{label} · 周额度偏低",
                    f"Gemini 周额度仅剩 {b.percent}%{hint}！",
                )

    def _check_inactive_reset_alerts(self, now: Optional[float] = None) -> None:
        ref = time.time() if now is None else now
        with self._lock:
            active_lbl = self._active_label
            active_snap = self._accounts.get(active_lbl)
            others = [(lbl, snap) for lbl, snap in self._accounts.items() if lbl != active_lbl]

        # Only remind about the other account's reset when the active account is low (< 20%)
        if active_snap is None:
            return
        active_5h = active_snap.get_bucket("gemini-5h")
        active_weekly = active_snap.get_bucket("gemini-weekly")
        active_low = (
            (active_5h is not None and active_5h.remaining_fraction < LOW_WARN_FRACTION)
            or (active_weekly is not None and active_weekly.remaining_fraction < LOW_WARN_FRACTION)
        )
        if not active_low:
            return

        for lbl, snap in others:
            for b in snap.buckets:
                if b.id not in ("gemini-5h", "gemini-weekly") or b.reset_ts is None:
                    continue
                if ref >= b.reset_ts and b.remaining_fraction < 0.98:
                    win_name = "5h" if b.window == "5h" else "周"
                    rt_key = b.reset_time or "none"
                    self._emit_once(
                        (lbl, b.id, rt_key, "other_reset"),
                        "waiting",
                        f"{lbl} · 已到重置时间",
                        f"另一个账号【{lbl}】的 Gemini {win_name} 额度已刷新，可以切回去啦！",
                    )
