"""Gemi's idle cutout rig. Joints and artwork use the original 1024 px canvas."""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QRadialGradient, QTransform

from gemini_pet.config import ASSETS_DIR


# Only bind the shipped character. Local frame overrides and replacement skins
# must keep their own animation even if the bundled rig is still installed.
_IDLE_SOURCES = {
    "b528fba29b89e120559dab31feb3672635d923dda8991c325b0cd83aaa1d7fb1",  # frame_000.png
    "8568a08fd91bb43d20329832d8edcdcff0832642a89725582fed7c17d50c4330",  # idle_anim.webp
}
_PARTS = """
    leg_l leg_r tail skirt body hand sleeve nape hair_l hair_r lock_l lock_r
    head ear_l ear_r tuft fringe white_l white_r iris_l iris_r lash_l lash_r
""".split()
_FORMAT = QImage.Format.Format_ARGB32_Premultiplied


def _limit(value: float, bound: float = 1.0) -> float:
    return max(-bound, min(bound, value))


@dataclass
class Spring:
    frequency: float
    damping: float
    value: float = 0.0
    speed: float = 0.0

    def follow(self, target: float, dt: float) -> None:
        # Bounded integration step keeps fast ear springs stable on a stalled GUI.
        dt = max(0.001, min(0.05, float(dt)))
        steps = max(1, math.ceil(dt * 120))
        h = dt / steps
        for _ in range(steps):
            force = self.frequency ** 2 * (target - self.value)
            self.speed += h * (force - 2 * self.damping * self.frequency * self.speed)
            self.value += h * self.speed


def _joint(parent: QTransform, x: float, y: float, angle: float = 0,
           dx: float = 0, dy: float = 0, height: float = 1, shear: float = 0) -> QTransform:
    local = QTransform().translate(x + dx, y + dy).rotate(angle)
    local.shear(shear, 0).scale(1, height).translate(-x, -y)
    return local * parent


@dataclass
class AttentionOutput:
    look_x: float
    look_y: float
    turn: float
    nod: float
    drowse: float = 0.0
    alert: float = 0.0
    startled: bool = False
    startle_dir: float = 0.0
    double_blink: bool = False


class AttentionController:
    """Decouples eyes & head, relaxes stale stares, drifts idly, and triggers startles."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self.mode = "follow"  # follow | drift | peek | startle
        self.time = 0.0
        self.still_time = 0.0
        self._prev_sample: tuple[float, float] | None = None
        self._recent_dists: deque[tuple[float, float]] = deque()
        self._cooldown = 0.0
        self._startle_age = 99.0
        self._startle_dir = 0.0
        self._idle_at = 0.0
        self._drift_until = 0.0
        self._drift_eye = (0.0, 0.0)
        self._drift_head = (0.0, 0.0)
        self._head_delay_until = 0.0
        self._head_active = (0.0, 0.0)
        self._drowse = 0.0
        self._alert = 0.0
        self._double_blink_cd = self._rng.uniform(7.0, 14.0)

    def interrupt(self) -> None:
        """Yield immediately when the user clicks, pets, or drags Gemi."""
        self._startle_age = 99.0
        self._alert = 0.0
        self._drowse = 0.0
        self.still_time = 0.0
        self.mode = "follow"

    def _pick_drift_target(self, dx: float, dy: float, follow_cursor: bool, dist: float | None) -> None:
        # Occasionally sneak a brief glance back toward the resting cursor.
        if follow_cursor and (dist is None or dist < 1150.0) and self._rng.random() < 0.28:
            self.mode = "peek"
            self._drift_eye = (_limit(dx * 0.92), _limit(dy * 0.85))
            self._drift_head = (_limit(dx * 0.16), _limit(dy * 0.10))
            self._drift_until = self.time + self._rng.uniform(0.55, 0.90)
            self._head_delay_until = self.time + 0.12
            return

        self.mode = "drift"
        # Pick a subtle natural gaze point (upper daydream, desk/down, side glance, near center).
        choice = self._rng.random()
        if choice < 0.30:
            ex = self._rng.uniform(-0.18, 0.18)
            ey = self._rng.uniform(-0.14, 0.10)
        elif choice < 0.58:
            ex = self._rng.choice([-1.0, 1.0]) * self._rng.uniform(0.28, 0.62)
            ey = self._rng.uniform(-0.42, -0.10)
        elif choice < 0.82:
            ex = self._rng.choice([-1.0, 1.0]) * self._rng.uniform(0.24, 0.55)
            ey = self._rng.uniform(0.08, 0.34)
        else:
            ex = self._rng.uniform(-0.45, 0.45)
            ey = self._rng.uniform(-0.30, 0.25)

        self._drift_eye = (ex, ey)
        self._drift_head = (ex * 0.45, ey * 0.40)
        self._head_delay_until = self.time + self._rng.uniform(0.18, 0.30)
        self._drift_until = self.time + self._rng.uniform(2.4, 5.2)

    def step(
        self,
        dt: float,
        dx: float,
        dy: float,
        active: bool,
        *,
        cursor_rel: tuple[float, float] | None = None,
        follow_cursor: bool = True,
        busy: bool = False,
    ) -> AttentionOutput:
        self.time += dt
        if self._cooldown > 0.0:
            self._cooldown = max(0.0, self._cooldown - dt)
        if self._startle_age < 99.0:
            self._startle_age += dt
        if self._double_blink_cd > 0.0:
            self._double_blink_cd = max(0.0, self._double_blink_cd - dt)

        # No deadzone: any coordinate change resets still_time immediately.
        sample = cursor_rel if cursor_rel is not None else (dx, dy)
        prev_still = self.still_time
        moved = self._prev_sample is not None and sample != self._prev_sample
        self._prev_sample = sample
        if moved:
            self.still_time = 0.0
        else:
            self.still_time += dt

        dist: float | None = None
        dist_gain = 1.0
        if cursor_rel is not None:
            dist = math.hypot(cursor_rel[0], cursor_rel[1])
            # Gently soften attention when the cursor rests far away (e.g. second monitor corner).
            if dist > 280.0:
                t_far = min(1.0, (dist - 280.0) / 620.0)
                dist_gain = 1.0 - 0.55 * t_far
            self._recent_dists.append((self.time, dist))
            while self._recent_dists and self.time - self._recent_dists[0][0] > 0.18:
                self._recent_dists.popleft()
        else:
            self._recent_dists.clear()

        startled = False
        double_blink = False

        if not active:
            self._recent_dists.clear()
            self._startle_age = 99.0
            self._alert = 0.0
            return AttentionOutput(dx, dy, dx, dy, 0.0, 0.0, False, 0.0, False)

        # Detect sudden radial rush toward Gemi's face/body while she is not tightly tracking.
        if (
            follow_cursor
            and not busy
            and dist is not None
            and self._cooldown <= 0.0
            and len(self._recent_dists) >= 2
            and dist < 118.0
        ):
            peak_t, peak_d = max(self._recent_dists, key=lambda item: item[1])
            span = self.time - peak_t
            relaxed = self.mode in ("drift", "peek") or prev_still >= 1.2 or peak_d >= 180.0
            if relaxed and peak_d >= 175.0 and span >= 0.01:
                approach_speed = (peak_d - dist) / max(0.04, span)
                if approach_speed >= 620.0:
                    startled = True
                    self.mode = "startle"
                    self._startle_age = 0.0
                    self._startle_dir = -1.0 if (cursor_rel[0] >= 0.0) else 1.0
                    self._cooldown = self._rng.uniform(9.0, 14.0)
                    self._recent_dists.clear()

        if busy:
            self.mode = "follow"
            target_lx, target_ly = dx * dist_gain, dy * dist_gain
            target_tx, target_ty = target_lx * 0.85, target_ly * 0.80
            drowse_target, alert_target = 0.0, 0.0
        elif self.mode == "startle" and self._startle_age < 1.35:
            if self._startle_age < 0.65:
                target_lx, target_ly = _limit(dx), _limit(dy)
                target_tx, target_ty = _limit(dx * 0.55), _limit(dy * 0.45)
                alert_target = max(0.0, 1.0 - self._startle_age / 0.65)
            else:
                blend = (self._startle_age - 0.65) / 0.70
                fx, fy = dx * dist_gain, dy * dist_gain
                target_lx = _limit(dx) * (1.0 - blend) + fx * blend
                target_ly = _limit(dy) * (1.0 - blend) + fy * blend
                target_tx = _limit(dx * 0.55) * (1.0 - blend) + fx * 0.85 * blend
                target_ty = _limit(dy * 0.45) * (1.0 - blend) + fy * 0.80 * blend
                alert_target = 0.0
            drowse_target = 0.0
        elif follow_cursor and self.still_time < 7.0:
            self.mode = "follow"
            fx, fy = dx * dist_gain, dy * dist_gain
            if self.still_time < 3.0:
                eye_fade = 1.0
                head_fade = 1.0
                drowse_target = 0.0
            else:
                # Relax the head back first while the eyes still linger on the cursor.
                u = (self.still_time - 3.0) / 4.0
                eye_fade = max(0.0, 1.0 - u)
                head_fade = max(0.0, 1.0 - u / 0.65)
                drowse_target = 0.45 * u
            target_lx = fx * eye_fade
            target_ly = fy * eye_fade
            target_tx = fx * 0.85 * head_fade
            target_ty = fy * 0.80 * head_fade
            alert_target = 0.0
        else:
            if self.mode not in ("drift", "peek") or self.time >= self._drift_until:
                self._pick_drift_target(dx, dy, follow_cursor, dist)
            if self.time >= self._head_delay_until:
                self._head_active = self._drift_head
            target_lx, target_ly = self._drift_eye
            target_tx, target_ty = self._head_active
            drowse_target = 1.0 if self.mode == "drift" else 0.35
            alert_target = 0.0
            if self.mode == "drift" and self._double_blink_cd <= 0.0:
                double_blink = True
                self._double_blink_cd = self._rng.uniform(10.0, 20.0)

        self._drowse += (drowse_target - self._drowse) * min(1.0, dt * 2.2)
        self._alert += (alert_target - self._alert) * min(1.0, dt * (18.0 if alert_target > self._alert else 4.0))

        return AttentionOutput(
            look_x=_limit(target_lx),
            look_y=_limit(target_ly),
            turn=_limit(target_tx),
            nod=_limit(target_ty),
            drowse=self._drowse,
            alert=self._alert,
            startled=startled,
            startle_dir=self._startle_dir,
            double_blink=double_blink,
        )


class GemiRig:
    @classmethod
    def load(cls, source: Path | None) -> GemiRig | None:
        if source is None:
            return None
        try:
            if hashlib.sha256(source.read_bytes()).hexdigest() not in _IDLE_SOURCES:
                return None
            return cls(ASSETS_DIR / "rig")
        except (OSError, KeyError, ValueError, TypeError, OverflowError):
            return None

    def __init__(self, path: Path) -> None:
        layout = json.loads((path / "layout.json").read_text(encoding="utf-8"))
        self.parts = {}
        for name in _PARTS:
            x, y = layout[name]
            image = QImage(str(path / f"{name}.png")).convertToFormat(_FORMAT)
            if image.isNull() or not (0 <= x <= 1024 - image.width() and 0 <= y <= 1024 - image.height()):
                raise ValueError(f"Invalid rig layer {name}")
            self.parts[name] = (QPointF(x, y), image)

        # Supersample small details before the final reduction to desktop size.
        self.canvas = QImage(512, 512, _FORMAT)
        self.hits: list[tuple[str, QTransform]] = []
        self.time = 0.0
        self.breath_phase = 0.0
        self.tail_phase = 0.0
        self.blink_at = random.uniform(1.8, 3.8)
        self._second_blink_at: float | None = None
        self.attention = AttentionController()
        self.look_x = Spring(31, 0.88)
        self.look_y = Spring(31, 0.88)
        self.turn = Spring(13, 0.77)
        self.nod = Spring(13, 0.78)
        self.ears = {"l": Spring(30, 0.40), "r": Spring(32, 0.42)}
        self.ear_perk = Spring(28, 0.32)
        self.startle_squash = Spring(24, 0.34)
        self.startle_recoil = Spring(21, 0.42)
        self.hair = Spring(12, 0.43)
        self.strands = {"l": Spring(21, 0.46), "r": Spring(21, 0.46)}
        self.skirt = Spring(17, 0.46)
        self.lift = Spring(14, 0.46)
        self.tail = Spring(14, 0.36)
        self.drag_x = self.drag_y = 0.0
        self.held = ""
        self.touch = ""
        self.touch_age = 0.0
        self.expression = 0.0
        self.rub = 0.0
        self.weight = 0.0
        self._drowse = 0.0
        self._startle_blush = 0.0
        self._startle_dir = 0.0

    def hit(self, pos: QPointF) -> str:
        # Match the topmost visible paint, including after a tilt or ear fold.
        for name, inverse in reversed(self.hits):
            p = inverse.map(pos)
            origin, image = self.parts[name]
            x, y = math.floor(p.x() - origin.x()), math.floor(p.y() - origin.y())
            if not image.valid(x, y) or image.pixelColor(x, y).alpha() < 90:
                continue
            if name == "head":
                if p.x() < 355 or p.x() > 676:
                    return "hair_l" if p.x() < 355 else "hair_r"
                if 390 < p.x() < 633 and p.y() > 385:
                    return "cheek_l" if p.x() < 511 else "cheek_r"
                return "head"
            if name in ("tuft", "fringe"):
                return "head"
            if name.startswith("lock_"):
                return "hair_" + name[-1]
            if name.startswith("leg_"):
                return ""
            return name
        return ""

    def press(self, zone: str) -> None:
        self.held = zone
        self.touch = zone
        self.touch_age = 0.0
        self.expression = 0.0
        self.rub = 0.0
        self._startle_blush = 0.0
        self._second_blink_at = None
        self.attention.interrupt()

    def release(self, dragged: bool = False) -> None:
        if dragged:
            self.touch = ""
        elif self.held == "tail":
            self.tail.speed = -210
        elif self.held == "skirt":
            self.skirt.speed = -155
        self.held = ""

    def stroke(self, dx: float) -> None:
        self.rub = _limit(dx / 10)

    def drag(self, dx: float, dy: float) -> None:
        # Accumulate logical pixels, independent of mouse event frequency.
        self.drag_x += dx
        self.drag_y += dy

    def step(
        self,
        dt: float,
        dx: float,
        dy: float,
        active: bool,
        *,
        cursor_rel: tuple[float, float] | None = None,
        follow_cursor: bool = True,
    ) -> None:
        dt = max(0.001, min(0.05, float(dt)))
        self.time += dt
        if self.time > self.blink_at + 0.22:
            if self._second_blink_at is not None:
                self.blink_at = self._second_blink_at
                self._second_blink_at = None
            else:
                self.blink_at = self.time + random.uniform(2.1, 5.2)
        if not active:
            self.release(dragged=True)
        self.weight = max(0.0, min(1.0, self.weight + (dt if active else -dt) * 9))
        self.touch_age += dt
        if self.held or self.touch_age < 0.25:
            self.expression = min(1.0, self.expression + dt * 13)
        else:
            self.expression = max(0.0, self.expression - dt * 4.5)
        if not self.held and self.touch_age > 0.6 and not self.expression:
            self.touch = ""

        busy = bool(self.held or self.touch)
        att = self.attention.step(
            dt,
            dx,
            dy,
            bool(active),
            cursor_rel=cursor_rel,
            follow_cursor=follow_cursor,
            busy=busy,
        )
        self._drowse = att.drowse
        self.breath_phase += dt * (2.25 - 0.35 * att.drowse + 1.1 * att.alert)
        self.tail_phase += dt * (2.8 - 0.55 * att.drowse + 0.8 * att.alert)

        if att.startled:
            # Pure rig spring impulses: quick squish/rebound, perked ears, flicked tail & hair.
            self._startle_dir = att.startle_dir
            self._startle_blush = 1.0
            self.startle_squash.speed = -1.65
            self.startle_recoil.speed = 6.2
            self.ear_perk.speed = 13.5
            self.tail.speed += -240.0
            self.hair.speed += -att.startle_dir * 95.0
            self.skirt.speed += -att.startle_dir * 75.0
            self.lift.speed += 120.0
            # Hold blink briefly in surprise, then give a crisp double blink when recovering.
            self.blink_at = self.time + 0.50
            self._second_blink_at = self.time + 0.74
        elif att.double_blink and self.time < self.blink_at - 0.35:
            self.blink_at = self.time + 0.04
            self._second_blink_at = self.time + 0.28

        if self._startle_blush > 0.0:
            self._startle_blush = max(0.0, self._startle_blush - dt * 0.75)

        self.startle_squash.follow(0.0, dt)
        self.startle_recoil.follow(0.0, dt)
        self.ear_perk.follow(0.0, dt)
        self.look_x.follow(att.look_x, dt)
        self.look_y.follow(att.look_y, dt)
        self.turn.follow(att.turn, dt)
        self.nod.follow(att.nod, dt)
        vx = _limit(self.drag_x / (dt * 880))
        vy = _limit(self.drag_y / (dt * 880))
        self.drag_x = self.drag_y = 0.0
        self.hair.follow(vx * 9 + self.turn.speed * 0.34, dt)
        for side, strand in self.strands.items():
            angle = 0.0
            if self.touch == "hair_" + side and (self.held or self.touch_age < 0.12):
                # Fan out on tap, then let a horizontal stroke steer the tips.
                outward = 5 if side == "l" else -5
                angle = outward * (1 - abs(self.rub)) - 8 * self.rub
            strand.follow(angle, dt)
        self.skirt.follow(vx * 8, dt)
        self.lift.follow(-vy * 20, dt)
        self.tail.follow(-vy * 13 + vx * 5, dt)
        for side, ear in self.ears.items():
            pressure = 0.0
            if self.touch in ("head", "ear_" + side) and (self.held or self.touch_age < 0.14):
                pressure = min(1.0, 0.65 + self.touch_age * 1.5)
            if self.touch == "head":
                pressure *= 1 + self.rub * (-0.35 if side == "l" else 0.35)
            ear.follow(pressure, dt)

    def paint(self, painter: QPainter, target: QRectF) -> None:
        self.canvas.fill(Qt.GlobalColor.transparent)
        self.hits.clear()
        to_window = QTransform().translate(target.x(), target.y())
        to_window.scale(target.width() / 1024, target.height() / 1024)
        to_window *= painter.worldTransform()
        to_canvas = QTransform.fromScale(0.5, 0.5)

        with QPainter(self.canvas) as brush:
            brush.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing)

            def draw(name: str, bone: QTransform) -> None:
                origin, image = self.parts[name]
                brush.setTransform(bone * to_canvas)
                brush.drawImage(origin, image)
                inverse, ok = (bone * to_window).inverted()
                if ok:
                    self.hits.append((name, inverse))

            t, w = self.time, self.weight
            breath = math.sin(self.breath_phase) * w
            turn, nod = _limit(self.turn.value) * w, _limit(self.nod.value) * w
            swing = _limit(self.hair.value, 10) * w
            lift = _limit(self.lift.value, 20) * w
            squash = _limit(self.startle_squash.value, 0.06) * w
            recoil = _limit(self.startle_recoil.value, 1.0) * w
            perk = _limit(self.ear_perk.value, 1.0) * w
            response = w * self.expression
            poke = response * {"cheek_l": 1, "cheek_r": -1}.get(self.touch, 0)
            pat = response if self.touch == "head" else 0
            root = QTransform()
            body = _joint(root, 510, 706, 1.1 * turn + self._startle_dir * 2.2 * recoil,
                          height=1 + breath * 0.019 - pat * 0.028 + squash)
            neck = _joint(body, 515, 513,
                          3.9 * turn + 5 * poke + (4 * self.rub - 3) * pat + self._startle_dir * 3.8 * recoil,
                          8 * turn + 9 * poke + self._startle_dir * 10 * recoil,
                          7 * nod + 9 * pat - 6 * recoil)
            hair = _joint(neck, 514, 396, swing * 0.36, height=1 + lift / 370,
                          shear=-swing * 0.012)
            tail_amp = 6.0 - 1.8 * self._drowse
            wag = tail_amp * math.sin(self.tail_phase) + _limit(self.tail.value, 18)
            if self.touch == "tail":
                wag -= 17 * response * math.sin(19 * self.touch_age)
            draw("tail", _joint(root, 578, 744, wag * w))
            for side, x, direction in (("l", 467, -1), ("r", 538, 1)):
                draw("leg_" + side, root)
                wave = 2.8 * math.sin(2.9 * t + direction) * w
                bend = _limit(self.strands[side].value, 9) * w
                draw("hair_" + side, _joint(hair, x, 400, wave + bend))
            draw("nape", neck)
            draw("body", body)
            wave = -response * (21 + 10 * math.sin(18 * self.touch_age)) if self.touch == "sleeve" else 0
            draw("sleeve", _joint(body, 592, 579, wave + breath * 1.4 - 0.4 * swing))
            draw("skirt", _joint(body, 500, 642, height=1 + lift / 380,
                                 shear=-0.018 * _limit(self.skirt.value, 10) * w + breath * 0.014))
            for side, x, direction in (("l", 360, -1), ("r", 659, 1)):
                fold = _limit(self.ears[side].value) * w
                flick = max(0, math.cos(t * 1.4 + direction)) ** 36 * w
                draw("ear_" + side, _joint(neck, x, 260, direction * (fold * 29 - perk * 13 + flick * 7),
                                           height=1 - 0.35 * fold + 0.07 * perk))
                curl = _limit(self.strands[side].value, 9) * w
                draw("lock_" + side, _joint(neck, x, 427, swing * 0.6 + breath * direction * 2 + curl))
            draw("head", neck)
            draw("tuft", _joint(neck, 420, 190, 3 * breath + 1.2 * swing))
            self._eyes(brush, neck * to_canvas, pat, poke)
            draw("fringe", _joint(neck, 497, 302, 0.22 * swing, dx=turn * 2))
            tap = 9 * math.sin(22 * self.touch_age) * response if self.touch == "hand" else 0
            draw("hand", _joint(body, 391, 561, tap + 3 * turn + 4 * poke, dy=nod * 3))

        painter.drawImage(target, self.canvas)

    def _eyes(self, brush: QPainter, head: QTransform, pat: float, poke: float) -> None:
        blink = max(0, 1 - abs(self.time - self.blink_at - 0.09) / 0.09)
        soft_blush = self._startle_blush * 0.36 * self.weight
        for side, cx, cy, direction in (("l", 441, 428, 1), ("r", 582, 416, -1)):
            closed = max(blink * self.weight, pat, poke * direction)
            brush.setTransform(head)
            blush_strength = max(pat, abs(poke), soft_blush)
            if blush_strength > 0.01:
                center = QPointF(cx - 8 * direction, cy + 40)
                blush = QRadialGradient(center, 43)
                blush.setColorAt(0, QColor(255, 94, 132, int(125 * blush_strength)))
                blush.setColorAt(1, Qt.GlobalColor.transparent)
                brush.setBrush(blush)
                brush.setPen(Qt.PenStyle.NoPen)
                brush.drawEllipse(center, 43, 26)
            if closed >= 0.82:
                lid = QPainterPath(QPointF(cx - 33, cy + 5))
                lid.quadTo(cx, cy - 15, cx + 32, cy + 3)
                brush.setPen(QPen(QColor("#48203f"), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                brush.setBrush(Qt.BrushStyle.NoBrush)
                brush.drawPath(lid)
                continue

            origin, white = self.parts["white_" + side]
            iris_pos, iris = self.parts["iris_" + side]
            eye = white.copy()
            # The pink iris is painted a little to the right in the neutral pose.
            gaze = QPointF(11 * _limit(self.look_x.value) - 3 * direction, 7 * _limit(self.look_y.value))
            with QPainter(eye) as mask:
                mask.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
                mask.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                mask.drawImage(iris_pos - origin + gaze * self.weight, iris)
            brush.setTransform(_joint(head, cx, cy, height=1 - closed))
            brush.drawImage(origin, eye)
            brush.drawImage(*self.parts["lash_" + side])
