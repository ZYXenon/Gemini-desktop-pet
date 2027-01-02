"""Sprite loader + procedural 60 FPS animation & Gemini particle engine."""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from typing import Dict, List, Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

from gemini_pet.config import ASSETS_DIR, MANIFEST_PATH, SPRITE_CELL_SIZE, SPRITESHEET_PATH, SPRITES_DIR, STATE_ORDER, STATES
from gemini_pet.gemi_rig import GemiRig


@dataclass
class Particle:
    kind: str  # "sparkle", "dot", "z", "confetti"
    x: float
    y: float
    vx: float
    vy: float
    size: float
    age: float
    life: float
    color: QColor
    rotation: float = 0.0
    vrot: float = 0.0


TRANSITION_KEYS = ("idle_to_sleeping", "sleeping_to_idle")
REACTION_KEYS = ("pat_head", "poke_cheek", "dangle")


def draw_four_point_star(painter: QPainter, cx: float, cy: float, radius: float, color: QColor, rotation_deg: float = 0.0) -> None:
    """Draw a crisp Gemini-style 4-point star sparkle."""
    painter.save()
    painter.translate(cx, cy)
    if rotation_deg:
        painter.rotate(rotation_deg)
    inner = radius * 0.28
    path = QPainterPath()
    path.moveTo(0, -radius)
    path.quadTo(inner * 0.5, -inner * 0.5, radius, 0)
    path.quadTo(inner * 0.5, inner * 0.5, 0, radius)
    path.quadTo(-inner * 0.5, inner * 0.5, -radius, 0)
    path.quadTo(-inner * 0.5, -inner * 0.5, 0, -radius)
    path.closeSubpath()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(path)
    painter.restore()


class SpriteEngine:
    """Handles sprite loading, smooth state kinematics, cursor lean, and vector particles."""

    def __init__(self) -> None:
        self._pixmaps: Dict[str, QPixmap] = {}
        self._animations: Dict[str, List[QPixmap]] = {}
        self._anim_fps: Dict[str, float] = {}
        self._transitions: Dict[str, List[QPixmap]] = {}
        self._transition_fps: Dict[str, float] = {}
        self._reactions: Dict[str, List[QPixmap]] = {}
        self._reaction_fps: Dict[str, float] = {}

        # Physical animation state machine (zero-ghost return-to-neutral + bridge/reaction clips!)
        self._current_state: str = "idle"
        self._target_state: str = "idle"
        self._mode: str = "loop"  # "loop" | "unwind" | "bridge" | "reaction"
        self._unwind_dir: float = 1.0
        self._bridge_key: str = ""
        self._bridge_clock: float = 0.0
        self._reaction_key: str = ""
        self._reaction_clock: float = 0.0
        self._reaction_hold: bool = False
        self._reaction_release_pending: bool = False
        self._anim_clock: float = 0.0

        # Subtle fallback cross-fade only used if a bridge clip is unavailable
        self._prev_state: str = "idle"
        self._prev_clock: float = 0.0
        self._transition_age: float = 1.0
        self._transition_duration: float = 0.22

        self._display_accent: QColor = QColor(STATES["idle"].accent_hex)
        self._dedicated_states: set[str] = set()
        self._particles: List[Particle] = []
        self._spawn_acc = 0.0
        self._time = 0.0
        self._pat_timer = 0.0
        self._pat_duration = 0.55
        self._last_state = "idle"
        self._cursor_dx = 0.0  # -1..1 normalized offset from pet center
        self._cursor_dy = 0.0
        self._cursor_rel: Optional[tuple[float, float]] = None
        self._follow_cursor = True
        self._smooth_dx = 0.0
        self._smooth_dy = 0.0
        self._dangle_drag_x = 0.0
        self._dangle_angle = 0.0
        self._dangle_vel = 0.0
        self._dangle_lift = 0.0
        self._dangle_lift_vel = 0.0
        self._dangle_phase = "none"  # none | lift | hold | drop
        self._dangle_trans_age = 0.0
        self._dangle_trans_dur = 0.14
        self._dangle_prev_state = "idle"
        self._dangle_prev_clock = 0.0
        self._dangle_prev_bridge_key = ""
        self._dangle_prev_bridge_clock = 0.0
        self._dangle_land_age = 1.0
        self._dangle_land_dur = 0.24
        self._load_sprites()

    def _load_sprites(self) -> None:
        idle_source = None
        # 1. Load multi-frame PNG sequence when available (assets/frames/<state>/)
        frames_root = ASSETS_DIR / "frames"
        if frames_root.exists():
            for state in STATE_ORDER:
                sdir = frames_root / state
                if not sdir.is_dir():
                    continue
                files = sorted(sdir.glob("frame_*.png"))
                if not files:
                    continue
                frames: List[QPixmap] = []
                for fp in files:
                    pm = QPixmap(str(fp))
                    if not pm.isNull():
                        frames.append(pm)
                if frames:
                    if state == "idle":
                        idle_source = files[0]
                    self._animations[state] = frames
                    fps = 12.0
                    meta_path = sdir / "meta.json"
                    if meta_path.exists():
                        try:
                            meta = json.loads(meta_path.read_text(encoding="utf-8"))
                            fps = float(meta.get("fps", 12.0) or 12.0)
                        except Exception:
                            fps = 12.0
                    self._anim_fps[state] = max(4.0, min(60.0, fps))
                    self._pixmaps[state] = frames[0]
                    self._dedicated_states.add(state)

        # 2. Load portable animated transparent WebP loops (assets/sprites/<state>_anim.webp)
        #    so fresh git clones work out-of-the-box without committing raw videos or 400+ PNGs!
        for state in STATE_ORDER:
            if state in self._animations:
                continue
            webp_path = SPRITES_DIR / f"{state}_anim.webp"
            if not webp_path.exists():
                continue
            frames, fps = self._load_webp_frames(webp_path)
            if frames:
                if state == "idle":
                    idle_source = webp_path
                self._animations[state] = frames
                self._anim_fps[state] = fps
                self._pixmaps[state] = frames[0]
                self._dedicated_states.add(state)

        self.rig = GemiRig.load(idle_source)

        # 3. Prefer individual high-res PNGs, fall back to packed spritesheet atlas
        for state in STATE_ORDER:
            if state in self._pixmaps:
                continue
            path = SPRITES_DIR / f"{state}.png"
            if path.exists():
                pm = QPixmap(str(path))
                if not pm.isNull():
                    self._pixmaps[state] = pm
                    self._dedicated_states.add(state)

        if len(self._pixmaps) < len(STATE_ORDER) and SPRITESHEET_PATH.exists():
            sheet = QPixmap(str(SPRITESHEET_PATH))
            if not sheet.isNull():
                for idx, state in enumerate(STATE_ORDER):
                    if state not in self._pixmaps:
                        crop = sheet.copy(idx * SPRITE_CELL_SIZE, 0, SPRITE_CELL_SIZE, SPRITE_CELL_SIZE)
                        if not crop.isNull():
                            self._pixmaps[state] = crop

        # 4. Load one-shot physical bridge clips (idle_to_sleeping / sleeping_to_idle)
        for key in TRANSITION_KEYS:
            loaded_frames: List[QPixmap] = []
            loaded_fps = 12.0
            sdir = frames_root / key
            if sdir.is_dir():
                files = sorted(sdir.glob("frame_*.png"))
                for fp in files:
                    pm = QPixmap(str(fp))
                    if not pm.isNull():
                        loaded_frames.append(pm)
                meta_path = sdir / "meta.json"
                if meta_path.exists():
                    try:
                        loaded_fps = float(json.loads(meta_path.read_text(encoding="utf-8")).get("fps", 12.0) or 12.0)
                    except Exception:
                        loaded_fps = 12.0
            if not loaded_frames:
                webp_path = SPRITES_DIR / f"{key}_anim.webp"
                if webp_path.exists():
                    loaded_frames, loaded_fps = self._load_webp_frames(webp_path)
            if loaded_frames:
                self._transitions[key] = loaded_frames
                self._transition_fps[key] = max(4.0, min(60.0, loaded_fps))

        # 5. Load interactive reaction clips (pat_head / poke_cheek / dangle)
        for key in REACTION_KEYS:
            loaded_frames = []
            loaded_fps = 12.0
            sdir = frames_root / key
            if sdir.is_dir():
                files = sorted(sdir.glob("frame_*.png"))
                for fp in files:
                    pm = QPixmap(str(fp))
                    if not pm.isNull():
                        loaded_frames.append(pm)
                meta_path = sdir / "meta.json"
                if meta_path.exists():
                    try:
                        loaded_fps = float(json.loads(meta_path.read_text(encoding="utf-8")).get("fps", 12.0) or 12.0)
                    except Exception:
                        loaded_fps = 12.0
            if not loaded_frames:
                webp_path = SPRITES_DIR / f"{key}_anim.webp"
                if webp_path.exists():
                    loaded_frames, loaded_fps = self._load_webp_frames(webp_path)
            if loaded_frames:
                self._reactions[key] = loaded_frames
                self._reaction_fps[key] = max(4.0, min(60.0, loaded_fps))

    @staticmethod
    def _load_webp_frames(path) -> tuple[List[QPixmap], float]:
        frames: List[QPixmap] = []
        durations: List[int] = []
        try:
            from PIL import Image, ImageSequence

            with Image.open(path) as im:
                for frame in ImageSequence.Iterator(im):
                    rgba = frame.convert("RGBA")
                    data = rgba.tobytes("raw", "RGBA")
                    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888).copy()
                    pm = QPixmap.fromImage(qimg)
                    if not pm.isNull():
                        frames.append(pm)
                    dur = int(frame.info.get("duration") or im.info.get("duration") or 83)
                    durations.append(max(20, dur))
        except Exception:
            return [], 12.0
        if not frames:
            return [], 12.0
        avg_ms = sum(durations) / len(durations)
        fps = max(4.0, min(60.0, 1000.0 / avg_ms))
        return frames, fps

    def reload_sprites(self) -> None:
        self._pixmaps.clear()
        self._animations.clear()
        self._anim_fps.clear()
        self._transitions.clear()
        self._transition_fps.clear()
        self._reactions.clear()
        self._reaction_fps.clear()
        self._dedicated_states.clear()
        self._load_sprites()

    def set_cursor_offset(
        self,
        dx: float,
        dy: float,
        *,
        cursor_rel: Optional[tuple[float, float]] = None,
        follow_cursor: bool = True,
    ) -> None:
        self._cursor_dx = max(-1.0, min(1.0, dx))
        self._cursor_dy = max(-1.0, min(1.0, dy))
        self._cursor_rel = cursor_rel
        self._follow_cursor = bool(follow_cursor)

    def add_drag_impulse(self, dx: float) -> None:
        """Accumulate horizontal drag delta (logical px) for the dangle pendulum sway."""
        self._dangle_drag_x += float(dx)

    def has_reaction(self, key: str) -> bool:
        return bool(self._reactions.get(key))

    @property
    def idle_rig(self) -> Optional[GemiRig]:
        if self._mode == "loop" and self._current_state == "idle" and self._transition_age >= self._transition_duration:
            return self.rig
        return None

    @staticmethod
    def hit_zone(pos_x: float, pos_y: float, center_x: float, baseline_y: float, scale: float) -> str:
        """Map window-local pointer coordinates into normalized character zone: 'head' | 'cheek' | 'body'."""
        sprite_size = 196.0 * max(scale, 0.25)
        left = center_x - sprite_size / 2.0
        top = baseline_y - sprite_size + 14.0 * scale
        u = (pos_x - left) / sprite_size
        v = (pos_y - top) / sprite_size
        # Calibrated against idle_anim.webp bbox x=[0.206, 0.794], y=[0.068, 0.930]
        if 0.22 <= u <= 0.78 and 0.05 <= v <= 0.34:
            return "head"
        if 0.26 <= u <= 0.74 and 0.34 < v <= 0.52:
            return "cheek"
        return "body"

    def trigger_reaction(self, key: str, hold: bool = False) -> bool:
        """Play a real frame-by-frame reaction clip ('pat_head' / 'poke_cheek' / 'dangle').

        Returns True if the dedicated clip started; False if missing (caller falls back to trigger_pat).
        """
        frames = self._reactions.get(key)
        if not frames:
            return False
        # Do not interrupt sleeping with head-pat/poke; sleeping click wakes up naturally first
        if self._current_state == "sleeping" and key != "dangle":
            return False
        if self._mode == "reaction" and self._reaction_key == key and hold:
            self._reaction_hold = True
            self._reaction_release_pending = False
            if key == "dangle" and self._dangle_phase == "drop":
                # Caught mid-air before landing -> smoothly lift back up from current height/angle.
                self._dangle_phase = "lift"
                self._dangle_trans_age = 0.0
                self._dangle_trans_dur = 0.10
            return True

        prev_mode = self._mode
        prev_state = self._current_state
        prev_clock = self._anim_clock
        prev_bridge_key = self._bridge_key if prev_mode == "bridge" else ""
        prev_bridge_clock = self._bridge_clock if prev_mode == "bridge" else 0.0

        self._mode = "reaction"
        self._reaction_key = key
        self._reaction_clock = 0.0
        self._reaction_hold = bool(hold)
        self._reaction_release_pending = False
        if key == "dangle":
            self._dangle_drag_x = 0.0
            self._dangle_angle = 0.0
            self._dangle_vel = 0.0
            self._dangle_lift = 0.0
            self._dangle_lift_vel = 0.0
            self._dangle_phase = "lift"
            self._dangle_trans_age = 0.0
            self._dangle_trans_dur = 0.14
            self._dangle_prev_state = prev_state
            self._dangle_prev_clock = prev_clock
            self._dangle_prev_bridge_key = prev_bridge_key
            self._dangle_prev_bridge_clock = prev_bridge_clock
            self._dangle_land_age = 1.0

        if key == "pat_head":
            self._spawn_zone_sparkles(y_offset=-62.0, count=6, colors=["#FBBF24", "#F472B6", "#A78BFA"])
        elif key == "poke_cheek":
            self._spawn_zone_sparkles(y_offset=-36.0, count=4, colors=["#FB7185", "#F9A8D4", "#FDE68A"])
        return True

    def release_reaction(self, key: str = "") -> None:
        """Release a held reaction (e.g. drop from dangle) so the clip lands cleanly back on idle."""
        if self._mode != "reaction":
            return
        if key and self._reaction_key != key:
            return
        self._reaction_hold = False
        self._reaction_release_pending = True
        if self._reaction_key == "dangle" and self._dangle_phase != "drop":
            self._dangle_phase = "drop"
            self._dangle_trans_age = 0.0
            self._dangle_trans_dur = 0.18
            self._dangle_drop_start_lift = self._dangle_lift

    def _spawn_zone_sparkles(self, y_offset: float, count: int, colors: List[str]) -> None:
        qcols = [QColor(c) for c in colors]
        for _ in range(count):
            angle = random.uniform(-math.pi * 0.9, -math.pi * 0.1)
            speed = random.uniform(32, 68)
            self._particles.append(
                Particle(
                    kind="sparkle",
                    x=random.uniform(-26, 26),
                    y=y_offset + random.uniform(-10, 10),
                    vx=math.cos(angle) * speed,
                    vy=math.sin(angle) * speed,
                    size=random.uniform(4.5, 8.0),
                    age=0.0,
                    life=random.uniform(0.5, 0.85),
                    color=random.choice(qcols),
                    rotation=random.uniform(0, 90),
                    vrot=random.uniform(-110, 110),
                )
            )

    def trigger_pat(self) -> None:
        """Play a cheerful squish-and-bounce burst when user clicks/pats the pet."""
        self._pat_timer = self._pat_duration
        colors = [QColor("#4285F4"), QColor("#8B5CF6"), QColor("#EC4899"), QColor("#FBBF24")]
        for _ in range(7):
            angle = random.uniform(-math.pi * 0.9, -math.pi * 0.1)
            speed = random.uniform(42, 86)
            self._particles.append(
                Particle(
                    kind="sparkle",
                    x=random.uniform(-20, 20),
                    y=random.uniform(-35, -10),
                    vx=math.cos(angle) * speed,
                    vy=math.sin(angle) * speed,
                    size=random.uniform(5.0, 9.5),
                    age=0.0,
                    life=random.uniform(0.55, 0.95),
                    color=random.choice(colors),
                    rotation=random.uniform(0, 90),
                    vrot=random.uniform(-120, 120),
                )
            )

    def burst_celebration(self) -> None:
        colors = [QColor("#10B981"), QColor("#4285F4"), QColor("#8B5CF6"), QColor("#EC4899"), QColor("#FBBF24")]
        for _ in range(18):
            angle = random.uniform(-math.pi * 0.92, -math.pi * 0.08)
            speed = random.uniform(55, 130)
            self._particles.append(
                Particle(
                    kind=random.choice(["confetti", "sparkle"]),
                    x=random.uniform(-22, 22),
                    y=random.uniform(-42, -18),
                    vx=math.cos(angle) * speed,
                    vy=math.sin(angle) * speed - 20,
                    size=random.uniform(4.5, 8.0),
                    age=0.0,
                    life=random.uniform(0.9, 1.5),
                    color=random.choice(colors),
                    rotation=random.uniform(0, 360),
                    vrot=random.uniform(-260, 260),
                )
            )

    def _clip_duration(self, st_key: str) -> float:
        frames = self._animations.get(st_key)
        if not frames:
            return 0.0
        fps = self._anim_fps.get(st_key, 12.0)
        return len(frames) / max(fps, 1.0)

    def _begin_switch(self, target: str) -> None:
        """Route from self._current_state to target through real neutral/bridge frames."""
        curr = self._current_state
        if curr == target:
            self._mode = "loop"
            return

        # 1. Entering sleeping from any standing state
        if target == "sleeping" and curr != "sleeping":
            dur = self._clip_duration(curr)
            if curr == "idle" or dur <= 0.0:
                if "idle_to_sleeping" in self._transitions:
                    self._mode = "bridge"
                    self._bridge_key = "idle_to_sleeping"
                    self._bridge_clock = 0.0
                else:
                    self._start_fallback_fade(curr, target)
            else:
                # Unwind standing pose briskly back to idle.jpg before playing sleep bridge
                pos = self._anim_clock % dur
                self._mode = "unwind"
                self._unwind_dir = -1.0 if pos < dur * 0.5 else 1.0
            return

        # 2. Waking up from sleeping into any standing state
        if curr == "sleeping" and target != "sleeping":
            if "sleeping_to_idle" in self._transitions:
                self._mode = "bridge"
                self._bridge_key = "sleeping_to_idle"
                self._bridge_clock = 0.0
            else:
                self._start_fallback_fade(curr, target)
            return

        # 3. Switching between two standing states (all share neutral idle.jpg endpoints!)
        dur = self._clip_duration(curr)
        if dur <= 0.0 or curr == "idle":
            # Start immediately at frame 0 (neutral idle.jpg -> seamless!)
            self._current_state = target
            self._anim_clock = 0.0
            self._mode = "loop"
            if target == "completed":
                self.burst_celebration()
        else:
            pos = self._anim_clock % dur
            # Already right at neutral endpoint? Enter next clip instantly with zero hitch!
            if pos < 0.22 or (dur - pos) < 0.22:
                self._current_state = target
                self._anim_clock = 0.0
                self._mode = "loop"
                if target == "completed":
                    self.burst_celebration()
            else:
                # Unwind cleanly back to neutral idle.jpg along the shortest path
                self._mode = "unwind"
                self._unwind_dir = -1.0 if pos < dur * 0.5 else 1.0

    def _start_fallback_fade(self, prev_st: str, next_st: str) -> None:
        self._prev_state = prev_st
        self._prev_clock = self._anim_clock
        self._current_state = next_st
        self._anim_clock = 0.0
        self._transition_age = 0.0
        self._transition_duration = 0.22
        self._mode = "loop"

    def step(self, dt: float, state: str) -> None:
        dt = max(0.001, min(0.05, float(dt)))
        self._time += dt

        # Smoothly lerp halo accent color toward desired state
        target_accent = QColor(STATES.get(state, STATES["idle"]).accent_hex)
        c_lerp = min(1.0, dt * 7.0)
        self._display_accent = QColor(
            int(self._display_accent.red() + (target_accent.red() - self._display_accent.red()) * c_lerp),
            int(self._display_accent.green() + (target_accent.green() - self._display_accent.green()) * c_lerp),
            int(self._display_accent.blue() + (target_accent.blue() - self._display_accent.blue()) * c_lerp),
        )

        # Return to the neutral first frame before leaving the idle rig.
        # Urgent task notifications still enter the state machine immediately.
        rig = self.idle_rig
        if self.rig:
            self.rig.step(
                dt,
                self._cursor_dx,
                self._cursor_dy,
                bool(rig and state == "idle"),
                cursor_rel=self._cursor_rel,
                follow_cursor=self._follow_cursor,
            )
        settling = rig and rig.weight > 0 and state in ("thinking", "working", "sleeping")

        # Register new desired state
        if state != self._target_state:
            self._target_state = state
            if self._mode == "loop" and not settling:
                self._begin_switch(state)
            elif self._mode == "unwind" and state == self._current_state:
                # User/hook swung right back before unwind finished -> just resume smoothly!
                self._mode = "loop"
            elif self._mode == "reaction" and state in ("waiting", "error") and not self._reaction_hold:
                # Urgent alerts cut non-held reactions quickly once convenient
                self._reaction_release_pending = True
        elif self._mode == "loop" and self._current_state != self._target_state and not settling:
            self._begin_switch(self._target_state)

        # Advance physical state machine
        if self._dangle_land_age < self._dangle_land_dur:
            self._dangle_land_age = min(self._dangle_land_dur, self._dangle_land_age + dt)
        if self._mode != "reaction":
            self._dangle_drag_x = 0.0
            self._dangle_angle = 0.0
            self._dangle_vel = 0.0
            self._dangle_lift = 0.0
            self._dangle_lift_vel = 0.0
            self._dangle_phase = "none"
        if self._mode == "reaction":
            rframes = self._reactions.get(self._reaction_key, [])
            rfps = self._reaction_fps.get(self._reaction_key, 12.0)
            rdur = len(rframes) / max(rfps, 1.0) if rframes else 0.0
            if self._reaction_key == "dangle":
                vx = max(-1.0, min(1.0, self._dangle_drag_x / max(dt * 850.0, 1e-4)))
                self._dangle_drag_x = 0.0
                if self._dangle_phase == "drop":
                    self._dangle_trans_age += dt
                    t_drop = min(1.0, self._dangle_trans_age / max(self._dangle_trans_dur, 1e-4))
                    # Gravity-like ease-in descent back down to the ground baseline.
                    start_lift = getattr(self, "_dangle_drop_start_lift", self._dangle_lift)
                    self._dangle_lift = start_lift * (1.0 - t_drop * t_drop)
                    target_deg = 0.0
                else:
                    if self._dangle_phase == "lift":
                        self._dangle_trans_age += dt
                        if self._dangle_trans_age >= self._dangle_trans_dur:
                            self._dangle_phase = "hold"
                    # Lift Gemi clearly off the ground while scruff-carried (within top margin).
                    target_lift = 14.0
                    l_steps = max(1, math.ceil(dt * 120))
                    lh = dt / l_steps
                    for _ in range(l_steps):
                        l_acc = (18.0 ** 2) * (target_lift - self._dangle_lift) - 2.0 * 0.65 * 18.0 * self._dangle_lift_vel
                        self._dangle_lift_vel += lh * l_acc
                        self._dangle_lift += lh * self._dangle_lift_vel
                    # In Qt (+x right, +y down), positive clockwise rotation swings the bottom (below pivot) to the LEFT,
                    # so +vx (drag right) -> positive angle (lags left) and -vx (drag left) -> negative angle (lags right).
                    target_deg = max(-14.0, min(14.0, vx * 14.0))
                steps = max(1, math.ceil(dt * 120))
                h = dt / steps
                omega = 10.0
                zeta = 0.42 if self._dangle_phase == "drop" else 0.34
                for _ in range(steps):
                    acc = (omega ** 2) * (target_deg - self._dangle_angle) - 2.0 * zeta * omega * self._dangle_vel
                    self._dangle_vel += h * acc
                    self._dangle_angle += h * self._dangle_vel
            else:
                self._dangle_drag_x = 0.0
                self._dangle_angle = 0.0
                self._dangle_vel = 0.0
                self._dangle_lift = 0.0
                self._dangle_lift_vel = 0.0
                self._dangle_phase = "none"
            if not rframes or rdur <= 0.0:
                self._mode = "loop"
            else:
                self._reaction_clock += dt
                # While user actively drags Gemi, loop the full seamless scruff-dangle clip.
                if self._reaction_hold:
                    if self._reaction_key == "dangle":
                        self._reaction_clock = self._reaction_clock % rdur
                    else:
                        loop_start = rdur * 0.22
                        loop_end = rdur * 0.72
                        if self._reaction_clock >= loop_end and loop_end > loop_start:
                            span = loop_end - loop_start
                            self._reaction_clock = loop_start + ((self._reaction_clock - loop_start) % span)
                elif self._reaction_key == "dangle":
                    # Continue looping frames cleanly while descending, then trigger landing squash.
                    self._reaction_clock = self._reaction_clock % rdur
                    if self._dangle_phase == "drop" and self._dangle_trans_age >= self._dangle_trans_dur:
                        self._reaction_key = ""
                        self._reaction_clock = 0.0
                        self._reaction_release_pending = False
                        self._dangle_drag_x = 0.0
                        self._dangle_angle = 0.0
                        self._dangle_vel = 0.0
                        self._dangle_lift = 0.0
                        self._dangle_lift_vel = 0.0
                        self._dangle_phase = "none"
                        self._dangle_land_age = 0.0
                        self._current_state = self._target_state if self._target_state in self._animations else "idle"
                        self._anim_clock = 0.0
                        self._mode = "loop"
                        if self._target_state != self._current_state:
                            self._begin_switch(self._target_state)
                elif self._reaction_clock >= rdur:
                    # Clip ended cleanly -> resume target state seamlessly!
                    self._reaction_key = ""
                    self._reaction_clock = 0.0
                    self._reaction_release_pending = False
                    self._dangle_drag_x = 0.0
                    self._dangle_angle = 0.0
                    self._dangle_vel = 0.0
                    self._dangle_lift = 0.0
                    self._dangle_lift_vel = 0.0
                    self._dangle_phase = "none"
                    self._current_state = "idle"
                    self._anim_clock = 0.0
                    self._mode = "loop"
                    if self._target_state != "idle":
                        self._begin_switch(self._target_state)

        elif self._mode == "bridge":
            bframes = self._transitions.get(self._bridge_key, [])
            bfps = self._transition_fps.get(self._bridge_key, 12.0)
            bdur = len(bframes) / max(bfps, 1.0) if bframes else 0.0
            self._bridge_clock += dt
            if not bframes or self._bridge_clock >= bdur:
                # Bridge complete -> enter resting pose or continue directly into target clip!
                if self._bridge_key == "idle_to_sleeping":
                    self._current_state = "sleeping"
                    self._anim_clock = 0.0
                    self._mode = "loop"
                    if self._target_state != "sleeping":
                        self._begin_switch(self._target_state)
                else:
                    # sleeping_to_idle ended cleanly on neutral idle.jpg!
                    self._current_state = self._target_state if self._target_state != "sleeping" else "idle"
                    self._anim_clock = 0.0
                    self._mode = "loop"
                    if self._current_state == "completed":
                        self.burst_celebration()
                    if self._target_state == "sleeping":
                        self._begin_switch("sleeping")

        elif self._mode == "unwind":
            dur = self._clip_duration(self._current_state)
            if dur <= 0.0:
                self._mode = "loop"
                self._begin_switch(self._target_state)
            else:
                # Snappy 2.8x return-to-neutral speed (feels responsive yet physically continuous!)
                unwind_speed = 2.8
                pos = self._anim_clock % dur
                pos += self._unwind_dir * dt * unwind_speed
                if (self._unwind_dir < 0 and pos <= 0.0) or (self._unwind_dir > 0 and pos >= dur):
                    # Reached neutral idle.jpg! Seamlessly launch bridge or next state!
                    self._anim_clock = 0.0
                    if self._target_state == "sleeping" and "idle_to_sleeping" in self._transitions:
                        self._mode = "bridge"
                        self._bridge_key = "idle_to_sleeping"
                        self._bridge_clock = 0.0
                    elif self._target_state == "sleeping":
                        self._start_fallback_fade(self._current_state, "sleeping")
                    else:
                        self._current_state = self._target_state
                        self._mode = "loop"
                        if self._current_state == "completed":
                            self.burst_celebration()
                else:
                    self._anim_clock = pos

        else:
            self._anim_clock += dt

        self._last_state = self._current_state

        if self._transition_age < self._transition_duration:
            self._transition_age = min(self._transition_duration, self._transition_age + dt)
            self._prev_clock += dt

        if self._pat_timer > 0.0:
            self._pat_timer = max(0.0, self._pat_timer - dt)

        # Smoothly follow cursor
        lerp = min(1.0, dt * 6.5)
        self._smooth_dx += (self._cursor_dx - self._smooth_dx) * lerp
        self._smooth_dy += (self._cursor_dy - self._smooth_dy) * lerp

        # Spawn state-driven ambient particles
        self._spawn_acc += dt
        if state == "thinking" and self._spawn_acc >= 0.65:
            self._spawn_acc = 0.0
            self._particles.append(
                Particle(
                    kind="sparkle",
                    x=random.uniform(18, 42),
                    y=random.uniform(-48, -22),
                    vx=random.uniform(-8, 12),
                    vy=random.uniform(-26, -16),
                    size=random.uniform(5.0, 8.5),
                    age=0.0,
                    life=1.2,
                    color=random.choice([QColor("#8B5CF6"), QColor("#4285F4"), QColor("#C084FC")]),
                    vrot=65.0,
                )
            )
        elif state == "working" and self._spawn_acc >= 0.28:
            self._spawn_acc = 0.0
            self._particles.append(
                Particle(
                    kind="sparkle" if random.random() < 0.5 else "dot",
                    x=random.uniform(-40, 40),
                    y=random.uniform(-14, 18),
                    vx=random.uniform(-20, 20),
                    vy=random.uniform(-50, -28),
                    size=random.uniform(3.2, 6.2),
                    age=0.0,
                    life=0.68,
                    color=random.choice([QColor("#4285F4"), QColor("#60A5FA"), QColor("#8B5CF6"), QColor("#EC4899")]),
                    vrot=95.0,
                )
            )
        elif state == "sleeping" and self._spawn_acc >= 1.35:
            self._spawn_acc = 0.0
            self._particles.append(
                Particle(
                    kind="z",
                    x=random.uniform(18, 28),
                    y=-34,
                    vx=11.0,
                    vy=-20.0,
                    size=random.uniform(10.0, 14.0),
                    age=0.0,
                    life=2.1,
                    color=QColor("#93C5FD"),
                )
            )
        elif state == "idle" and self._spawn_acc >= 2.8:
            self._spawn_acc = 0.0
            self._particles.append(
                Particle(
                    kind="sparkle",
                    x=random.choice([-38, 38]) + random.uniform(-6, 6),
                    y=random.uniform(-34, -10),
                    vx=random.uniform(-4, 4),
                    vy=random.uniform(-14, -8),
                    size=random.uniform(4.5, 6.5),
                    age=0.0,
                    life=1.2,
                    color=random.choice([QColor("#818CF8"), QColor("#A78BFA"), QColor("#F472B6")]),
                    vrot=45.0,
                )
            )

        # Advance particles
        alive: List[Particle] = []
        for p in self._particles:
            p.age += dt
            if p.age >= p.life:
                continue
            if p.kind == "confetti":
                p.vy += 155.0 * dt
                p.vx *= 0.985
            elif p.kind == "sparkle" and p.vy < 0:
                p.vy += 18.0 * dt
            p.x += p.vx * dt
            p.y += p.vy * dt
            p.rotation += p.vrot * dt
            alive.append(p)
        self._particles = alive

    def _compute_transform(self, state: str, scale: float) -> tuple[float, float, float, float, float]:
        """Returns (offset_x, offset_y, scale_x, scale_y, rotation_deg)."""
        t = self._time
        ox = 0.0
        oy = 0.0
        sx = 1.0
        sy = 1.0
        rot = 0.0

        if state == "idle":
            bob = math.sin(t * 2.1)
            oy = bob * 3.0 * scale
            sx = 1.0 - bob * 0.015
            sy = 1.0 + bob * 0.018
            ox += self._smooth_dx * 5.0 * scale
            rot += self._smooth_dx * 3.5

        elif state == "sleeping":
            breath = math.sin(t * 1.15)
            oy = (3.5 + breath * 1.6) * scale
            sx = 1.03 - breath * 0.022
            sy = 0.96 + breath * 0.025
            rot = -2.0 + math.sin(t * 0.6) * 1.2

        elif state == "thinking":
            tilt = math.sin(t * 1.9)
            oy = math.sin(t * 2.6) * 2.8 * scale
            rot = tilt * 4.5 + self._smooth_dx * 3.0
            ox += self._smooth_dx * 4.0 * scale
            sx = 1.0 - math.sin(t * 2.6) * 0.012
            sy = 1.0 + math.sin(t * 2.6) * 0.014

        elif state == "working":
            beat = abs(math.sin(t * 7.2))
            oy = -beat * 4.5 * scale
            sx = 1.03 - beat * 0.045
            sy = 0.97 + beat * 0.045
            rot = math.sin(t * 7.2) * 2.6
            ox += self._smooth_dx * 3.0 * scale

        elif state == "waiting":
            pulse = math.sin(t * 6.0)
            oy = -abs(pulse) * 6.5 * scale
            rot = math.sin(t * 4.2) * 5.5
            sx = 1.0 + pulse * 0.028
            sy = 1.0 - pulse * 0.024

        elif state == "completed":
            hop = abs(math.sin(t * 5.4))
            oy = -hop * 12.0 * scale
            sx = 1.05 - hop * 0.075
            sy = 0.95 + hop * 0.085
            rot = math.sin(t * 5.4) * 5.0

        elif state == "error":
            shake = math.sin(t * 28.0) * max(0.0, math.sin(t * 2.2) ** 2)
            ox = shake * 4.5 * scale
            oy = math.sin(t * 4.0) * 1.6 * scale
            rot = shake * 4.0

        # Add playful pat bounce on top of any state
        if self._pat_timer > 0.0:
            p = 1.0 - (self._pat_timer / self._pat_duration)
            bounce = math.sin(p * math.pi * 2.0) * (1.0 - p)
            oy -= abs(math.sin(p * math.pi)) * 12.0 * scale
            sx *= 1.0 - bounce * 0.14
            sy *= 1.0 + bounce * 0.16

        return ox, oy, sx, sy, rot

    def paint(
        self,
        painter: QPainter,
        center_x: float,
        baseline_y: float,
        state: str,
        scale: float = 1.0,
        active_task_count: int = 0,
        is_hovered: bool = False,
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        ox, oy, sx, sy, rot = self._compute_transform(state, scale)
        accent = self._display_accent

        # 1. Soft ambient ground shadow (shrinks subtly as mascot hops or is lifted higher)
        is_dangle = self._mode == "reaction" and self._reaction_key == "dangle"
        lift_norm = max(0.0, min(1.0, self._dangle_lift / 14.0)) if is_dangle else 0.0
        hop_ratio = max(0.55, min(1.12, 1.0 + oy / (65.0 * max(scale, 0.5))))
        shadow_w = 88.0 * scale * hop_ratio
        if state in self._animations:
            # Keep shadow crisp and grounded under dedicated frame animations
            ox = self._smooth_dx * 3.0 * scale
            oy = 0.0
            shadow_w = 90.0 * scale
        if is_dangle:
            shadow_w *= 1.0 - 0.24 * lift_norm
        shadow_h = 16.0 * scale * hop_ratio * (1.0 - 0.22 * lift_norm)
        base_alpha = 62 if is_hovered else 46
        shadow_alpha = int(round(base_alpha * (1.0 - 0.35 * lift_norm)))
        shadow_color = QColor(15, 23, 42, shadow_alpha)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow_color)
        painter.drawEllipse(QRectF(center_x + ox * 0.35 - shadow_w / 2, baseline_y - shadow_h / 2, shadow_w, shadow_h))

        # 2. Subtle Gemini pulsing halo behind mascot for active states (delicate when real acting is playing)
        if state in ("waiting", "working", "thinking", "error", "completed"):
            pulse = 0.5 + 0.5 * math.sin(self._time * (5.2 if state == "waiting" else 3.0))
            ring_r = (64.0 + pulse * 8.0) * scale
            ring_color = QColor(accent)
            ring_color.setAlpha(int((20 if state in self._animations else 34) + pulse * (22 if state in self._animations else 36)))
            painter.setBrush(ring_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(center_x + ox, baseline_y - 82.0 * scale + oy * 0.5), ring_r, ring_r * 0.92)

        # 3. Orbiting Gemini sparkles when thinking
        if state == "thinking":
            orbit_cy = baseline_y - 84.0 * scale + oy * 0.6
            for i in range(3):
                ang = self._time * 2.4 + i * (math.tau / 3.0)
                px = center_x + math.cos(ang) * 58.0 * scale
                py = orbit_cy + math.sin(ang) * 16.0 * scale
                star_col = [QColor("#4285F4"), QColor("#8B5CF6"), QColor("#EC4899")][i]
                star_col.setAlpha(210 if math.sin(ang) >= 0 else 120)
                draw_four_point_star(painter, px, py, (7.5 if math.sin(ang) >= 0 else 5.2) * scale, star_col, ang * 25)

        # 4. Draw the mascot sprite (real bridge clip / unwind-to-neutral / crisp loop!)
        render_state = self._current_state
        sprite_size = 196.0 * scale
        target = QRectF(-sprite_size / 2, -sprite_size + 14.0 * scale, sprite_size, sprite_size)
        has_dedicated_loop = (render_state in self._animations) or (self._mode in ("bridge", "reaction"))

        if has_dedicated_loop:
            ox = self._smooth_dx * (1.2 if self._mode == "reaction" else 3.0) * scale
            oy = 0.0
            sx = 1.0
            sy = 1.0
            rot = self._smooth_dx * (0.6 if self._mode == "reaction" else 1.6)
            if self._pat_timer > 0.0 and self._mode != "reaction":
                p = 1.0 - (self._pat_timer / self._pat_duration)
                bounce = math.sin(p * math.pi * 2.0) * (1.0 - p)
                oy -= abs(math.sin(p * math.pi)) * 10.0 * scale
                sx *= 1.0 - bounce * 0.10
                sy *= 1.0 + bounce * 0.12
            if self._dangle_land_age < self._dangle_land_dur and self._mode != "reaction":
                # Soft damped squish-and-settle right as Gemi's feet touch the ground.
                lp = self._dangle_land_age / max(self._dangle_land_dur, 1e-4)
                squish = math.sin(lp * math.pi * 2.0) * ((1.0 - lp) ** 1.35)
                sy *= 1.0 - squish * 0.075
                sx *= 1.0 + squish * 0.055
        elif render_state in self._animations or ("idle" in self._animations and render_state != "sleeping"):
            if render_state == "idle":
                ox *= 0.35
                oy *= 0.18
                sx = 1.0
                sy = 1.0
                rot *= 0.35

        def _frame_for(st_key: str, clock_val: float) -> Optional[QPixmap]:
            akey = st_key if st_key in self._animations else ("idle" if "idle" in self._animations and st_key != "sleeping" else None)
            if akey is not None:
                frames = self._animations[akey]
                fps = self._anim_fps.get(akey, 12.0)
                idx = int(max(0.0, clock_val) * fps) % len(frames)
                return frames[idx]
            return self._pixmaps.get(st_key) or self._pixmaps.get("idle")

        painter.save()
        if is_dangle:
            # Lift off the ground and pendulum-swing around the collar pivot while scruff-carried.
            lift_px = self._dangle_lift * scale
            t_stretch = 0.0
            if self._dangle_phase == "lift":
                u = min(1.0, self._dangle_trans_age / max(self._dangle_trans_dur, 1e-4))
                t_stretch = math.sin(u * math.pi)
            pivot_y = -135.0 * scale
            painter.translate(center_x, baseline_y - lift_px + pivot_y)
            painter.rotate(self._dangle_angle)
            if t_stretch > 0.0:
                painter.scale(1.0 - 0.03 * t_stretch, 1.0 + 0.045 * t_stretch)
            painter.translate(0.0, -pivot_y)
        else:
            painter.translate(center_x + ox, baseline_y + oy)
            painter.rotate(rot)
            painter.scale(sx, sy)

        if self.idle_rig:
            self.idle_rig.paint(painter, target)
        elif self._mode == "reaction" and self._reaction_key in self._reactions:
            rframes = self._reactions[self._reaction_key]
            rfps = self._reaction_fps.get(self._reaction_key, 12.0)
            ridx = min(len(rframes) - 1, int(max(0.0, self._reaction_clock) * rfps))
            rpm = rframes[ridx]
            if is_dangle and self._dangle_phase in ("lift", "drop"):
                t_norm = max(0.0, min(1.0, self._dangle_trans_age / max(self._dangle_trans_dur, 1e-4)))
                blend = t_norm * t_norm * (3.0 - 2.0 * t_norm)
                if self._dangle_phase == "lift":
                    if self._dangle_prev_bridge_key and self._dangle_prev_bridge_key in self._transitions:
                        bframes = self._transitions[self._dangle_prev_bridge_key]
                        bfps = self._transition_fps.get(self._dangle_prev_bridge_key, 12.0)
                        bidx = min(len(bframes) - 1, int(max(0.0, self._dangle_prev_bridge_clock) * bfps))
                        from_pm = bframes[bidx]
                    else:
                        from_pm = _frame_for(self._dangle_prev_state, self._dangle_prev_clock)
                    to_pm = rpm
                else:
                    from_pm = rpm
                    to_pm = _frame_for(self._target_state, 0.0)
                # Keep one layer opaque at all times so overlapping silhouettes never turn gray/translucent.
                if from_pm is not None and not from_pm.isNull() and to_pm is not None and not to_pm.isNull():
                    if blend < 0.5:
                        painter.drawPixmap(target, from_pm, QRectF(from_pm.rect()))
                        painter.save()
                        painter.setOpacity(blend * 2.0)
                        painter.drawPixmap(target, to_pm, QRectF(to_pm.rect()))
                        painter.restore()
                    else:
                        painter.drawPixmap(target, to_pm, QRectF(to_pm.rect()))
                        painter.save()
                        painter.setOpacity((1.0 - blend) * 2.0)
                        painter.drawPixmap(target, from_pm, QRectF(from_pm.rect()))
                        painter.restore()
                elif to_pm is not None and not to_pm.isNull():
                    painter.drawPixmap(target, to_pm, QRectF(to_pm.rect()))
                elif from_pm is not None and not from_pm.isNull():
                    painter.drawPixmap(target, from_pm, QRectF(from_pm.rect()))
            elif rpm is not None and not rpm.isNull():
                painter.drawPixmap(target, rpm, QRectF(rpm.rect()))
        elif self._mode == "bridge" and self._bridge_key in self._transitions:
            bframes = self._transitions[self._bridge_key]
            bfps = self._transition_fps.get(self._bridge_key, 12.0)
            bidx = min(len(bframes) - 1, int(max(0.0, self._bridge_clock) * bfps))
            bpm = bframes[bidx]
            if bpm is not None and not bpm.isNull():
                painter.drawPixmap(target, bpm, QRectF(bpm.rect()))
        elif self._transition_age < self._transition_duration and self._prev_state != render_state:
            t_norm = max(0.0, min(1.0, self._transition_age / max(self._transition_duration, 1e-4)))
            blend = t_norm * t_norm * (3.0 - 2.0 * t_norm)
            prev_pm = _frame_for(self._prev_state, self._prev_clock)
            curr_pm = _frame_for(render_state, self._anim_clock)
            if prev_pm is not None and not prev_pm.isNull():
                painter.setOpacity(1.0 - blend)
                painter.drawPixmap(target, prev_pm, QRectF(prev_pm.rect()))
            if curr_pm is not None and not curr_pm.isNull():
                painter.setOpacity(blend)
                painter.drawPixmap(target, curr_pm, QRectF(curr_pm.rect()))
            painter.setOpacity(1.0)
        else:
            curr_pm = _frame_for(render_state, self._anim_clock)
            if curr_pm is not None and not curr_pm.isNull():
                painter.drawPixmap(target, curr_pm, QRectF(curr_pm.rect()))
            else:
                # Clean procedural fallback if sprites haven't been built yet
                grad = QLinearGradient(-35 * scale, -110 * scale, 35 * scale, -10 * scale)
                grad.setColorAt(0.0, QColor("#E0E7FF"))
                grad.setColorAt(1.0, QColor("#FFFFFF"))
                painter.setBrush(grad)
                painter.setPen(QPen(QColor("#312E81"), 3.0 * scale))
                painter.drawEllipse(QRectF(-44 * scale, -108 * scale, 88 * scale, 96 * scale))
                draw_four_point_star(painter, 0, -86 * scale, 12 * scale, QColor("#8B5CF6"))
        painter.restore()

        # 5. Floating vector particles (scaled relative to pet center)
        p_origin_x = center_x
        p_origin_y = baseline_y - 72.0 * scale
        for p in self._particles:
            ratio = p.age / p.life
            alpha = int(255 * (1.0 - ratio ** 1.6))
            col = QColor(p.color)
            col.setAlpha(max(0, min(255, alpha)))
            px = p_origin_x + p.x * scale
            py = p_origin_y + p.y * scale
            if p.kind == "sparkle":
                draw_four_point_star(painter, px, py, p.size * scale * (1.0 - 0.35 * ratio), col, p.rotation)
            elif p.kind == "dot":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(col)
                r = p.size * scale * 0.65
                painter.drawEllipse(QPointF(px, py), r, r)
            elif p.kind == "confetti":
                painter.save()
                painter.translate(px, py)
                painter.rotate(p.rotation)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(col)
                w = p.size * scale * 1.1
                h = p.size * scale * 0.55
                painter.drawRoundedRect(QRectF(-w / 2, -h / 2, w, h), 1.5, 1.5)
                painter.restore()
            elif p.kind == "z":
                painter.save()
                font = QFont("Segoe UI", max(8, int(p.size * scale)), QFont.Weight.Bold)
                painter.setFont(font)
                painter.setPen(col)
                painter.drawText(QPointF(px, py), "Z")
                painter.restore()

        # 5b. Crisp anime state indicator badges ONLY when a state lacks its own dedicated animation/pose
        if state not in self._dedicated_states and state not in self._animations and state != "idle":
            self._paint_state_badge(painter, center_x + ox, baseline_y + oy, state, scale)

        # 6. Multi-task count pill on top-left so it never collides with right-side state badges
        if active_task_count >= 2:
            pill_w = 24.0 * scale
            pill_h = 20.0 * scale
            pill_x = center_x - 74.0 * scale
            pill_y = baseline_y - 152.0 * scale
            painter.setPen(QPen(QColor("#FFFFFF"), 1.6 * scale))
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(pill_x, pill_y, pill_w, pill_h), pill_h / 2, pill_h / 2)
            font = QFont("Segoe UI", max(8, int(9 * scale)), QFont.Weight.Bold)
            painter.setFont(font)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(QRectF(pill_x, pill_y, pill_w, pill_h), Qt.AlignmentFlag.AlignCenter, str(active_task_count))

    def _paint_state_badge(
        self,
        painter: QPainter,
        cx: float,
        by: float,
        state: str,
        scale: float,
    ) -> None:
        """Draw crisp pure-vector anime badges for states sharing the base Gemi sprite."""
        t = self._time
        if state in ("waiting", "error"):
            is_err = state == "error"
            motion = math.sin(t * 24.0) * 2.4 * scale if is_err else math.sin(t * 7.5) * 4.0 * scale
            bx = cx + 62.0 * scale + (motion if is_err else 0.0)
            by_pos = by - 148.0 * scale + (0.0 if is_err else motion)
            r = 15.0 * scale
            painter.save()
            painter.setPen(QPen(QColor("#312E81"), 2.2 * scale))
            painter.setBrush(QColor("#F87171") if is_err else QColor("#FBBF24"))
            painter.drawEllipse(QPointF(bx, by_pos), r, r)
            # Vector "!" glyph
            painter.setPen(QPen(QColor("#FFFFFF"), 3.0 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(bx, by_pos - 6.5 * scale), QPointF(bx, by_pos + 1.5 * scale))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(QPointF(bx, by_pos + 6.5 * scale), 1.9 * scale, 1.9 * scale)
            if is_err:
                sx_drop = cx - 54.0 * scale
                sy_drop = by - 128.0 * scale + math.sin(t * 5.0) * 3.0 * scale
                drop = QPainterPath()
                drop.moveTo(sx_drop, sy_drop - 11.0 * scale)
                drop.quadTo(sx_drop + 8.0 * scale, sy_drop + 4.0 * scale, sx_drop, sy_drop + 9.0 * scale)
                drop.quadTo(sx_drop - 8.0 * scale, sy_drop + 4.0 * scale, sx_drop, sy_drop - 11.0 * scale)
                painter.setBrush(QColor("#60A5FA"))
                painter.setPen(QPen(QColor("#312E81"), 1.6 * scale))
                painter.drawPath(drop)
            painter.restore()
        elif state == "thinking":
            float_y = math.sin(t * 3.2) * 3.5 * scale
            bx, by_pos = cx + 62.0 * scale, by - 148.0 * scale + float_y
            r = 15.0 * scale
            painter.save()
            painter.setPen(QPen(QColor("#312E81"), 2.1 * scale))
            painter.setBrush(QColor("#A78BFA"))
            painter.drawEllipse(QPointF(bx, by_pos), r, r)
            # Vector "?" glyph
            qpath = QPainterPath()
            qpath.moveTo(bx - 4.0 * scale, by_pos - 4.0 * scale)
            qpath.quadTo(bx - 4.0 * scale, by_pos - 8.5 * scale, bx + 0.5 * scale, by_pos - 8.2 * scale)
            qpath.quadTo(bx + 5.0 * scale, by_pos - 7.8 * scale, bx + 4.2 * scale, by_pos - 3.2 * scale)
            qpath.quadTo(bx + 3.8 * scale, by_pos - 0.5 * scale, bx, by_pos + 1.2 * scale)
            qpath.lineTo(bx, by_pos + 2.8 * scale)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#FFFFFF"), 2.6 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(qpath)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(QPointF(bx, by_pos + 7.2 * scale), 1.8 * scale, 1.8 * scale)
            painter.restore()
        elif state == "working":
            float_y = math.sin(t * 7.2) * 2.2 * scale
            pw, ph = 38.0 * scale, 22.0 * scale
            px, py = cx + 44.0 * scale, by - 156.0 * scale + float_y
            mid_y = py + ph / 2.0
            mcx = px + pw / 2.0
            painter.save()
            painter.setPen(QPen(QColor("#312E81"), 2.0 * scale))
            painter.setBrush(QColor("#3B82F6"))
            painter.drawRoundedRect(QRectF(px, py, pw, ph), 8.0 * scale, 8.0 * scale)
            # Vector "</>" glyph
            painter.setPen(QPen(QColor("#FFFFFF"), 2.1 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(mcx - 7.5 * scale, mid_y - 4.0 * scale), QPointF(mcx - 11.5 * scale, mid_y))
            painter.drawLine(QPointF(mcx - 11.5 * scale, mid_y), QPointF(mcx - 7.5 * scale, mid_y + 4.0 * scale))
            painter.drawLine(QPointF(mcx + 2.2 * scale, mid_y - 4.5 * scale), QPointF(mcx - 2.2 * scale, mid_y + 4.5 * scale))
            painter.drawLine(QPointF(mcx + 7.5 * scale, mid_y - 4.0 * scale), QPointF(mcx + 11.5 * scale, mid_y))
            painter.drawLine(QPointF(mcx + 11.5 * scale, mid_y), QPointF(mcx + 7.5 * scale, mid_y + 4.0 * scale))
            painter.restore()
        elif state == "completed":
            bounce = abs(math.sin(t * 5.4)) * 5.0 * scale
            bx, by_pos = cx + 62.0 * scale, by - 148.0 * scale - bounce
            r = 15.0 * scale
            painter.save()
            painter.setPen(QPen(QColor("#312E81"), 2.1 * scale))
            painter.setBrush(QColor("#10B981"))
            painter.drawEllipse(QPointF(bx, by_pos), r, r)
            # Vector checkmark glyph
            painter.setPen(QPen(QColor("#FFFFFF"), 2.8 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(bx - 5.8 * scale, by_pos + 0.5 * scale), QPointF(bx - 1.5 * scale, by_pos + 5.0 * scale))
            painter.drawLine(QPointF(bx - 1.5 * scale, by_pos + 5.0 * scale), QPointF(bx + 6.5 * scale, by_pos - 4.5 * scale))
            painter.restore()
