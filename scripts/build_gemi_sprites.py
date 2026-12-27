"""Build transparent high-res Gemi sprites from raw assets.

Supports:
- Chroma-green (#00FF00) sprites (generated via image-generator)
- Flat pastel-pink/solid sticker backgrounds (e.g. user-supplied sleeping sticker)
Automatically falls back to idle.png for any state lacking a dedicated pose,
while sprite_engine renders crisp animated state badges/props on top.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from gemini_pet.config import (  # noqa: E402
    MANIFEST_PATH,
    SPRITE_CELL_SIZE,
    SPRITES_DIR,
    SPRITESHEET_PATH,
    STATE_ORDER,
    STATES,
)
from scripts.build_sprites import (  # noqa: E402
    _cleanup_speckles,
    _fit_to_cell,
    _largest_component_bbox,
    _remove_chroma_green,
)

GEMI_RAW_DIR = PROJECT_ROOT / "assets" / "raw_gemi"
LEGACY_RAW_DIR = PROJECT_ROOT / "assets" / "raw_hajimi"


def _remove_flat_sticker_bg(img: Image.Image, tol: float = 48.0, strip_white_border: bool = True) -> Image.Image:
    rgba = np.array(img.convert("RGBA"), dtype=np.float32)
    rgb = rgba[:, :, :3]
    h, w, _ = rgb.shape
    corners = np.concatenate(
        [
            rgb[:12, :12].reshape(-1, 3),
            rgb[:12, -12:].reshape(-1, 3),
            rgb[-12:, :12].reshape(-1, 3),
            rgb[-12:, -12:].reshape(-1, 3),
        ],
        axis=0,
    )
    bg = np.median(corners, axis=0)
    dist = np.linalg.norm(rgb - bg[None, None, :], axis=2)
    is_bg = dist < tol

    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    is_white = (
        (r > 235)
        & (g > 235)
        & (b > 235)
        & (np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b) < 20)
    )
    walkable = is_bg | (is_white if strip_white_border else False)

    visited = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        if walkable[0, x]:
            visited[0, x] = True
            q.append((0, x))
        if walkable[h - 1, x]:
            visited[h - 1, x] = True
            q.append((h - 1, x))
    for y in range(h):
        if walkable[y, 0] and not visited[y, 0]:
            visited[y, 0] = True
            q.append((y, 0))
        if walkable[y, w - 1] and not visited[y, w - 1]:
            visited[y, w - 1] = True
            q.append((y, w - 1))

    while q:
        cy, cx = q.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and walkable[ny, nx]:
                visited[ny, nx] = True
                q.append((ny, nx))

    alpha = np.ones((h, w), dtype=np.float32) * 255.0
    alpha[visited] = 0.0

    # Soften 1px anti-aliased fringe touching transparency
    pad = np.pad(visited, 1, mode="constant", constant_values=True)
    edge_touch = (~visited) & (pad[:-2, 1:-1] | pad[2:, 1:-1] | pad[1:-1, :-2] | pad[1:-1, 2:])
    edge_soft = edge_touch & ((dist < tol * 1.4) | ((r > 218) & (g > 218) & (b > 218)))
    alpha[edge_soft] = np.minimum(alpha[edge_soft], 115.0)
    out = np.clip(np.dstack([rgb, alpha]), 0, 255).astype(np.uint8)
    return Image.fromarray(out, mode="RGBA")


def _is_green_screen(img: Image.Image) -> bool:
    rgb = np.array(img.convert("RGB"), dtype=np.float32)
    corner = rgb[:16, :16].reshape(-1, 3)
    med = np.median(corner, axis=0)
    return float(med[1] - max(med[0], med[2])) > 60.0


def build() -> int:
    SPRITES_DIR.mkdir(parents=True, exist_ok=True)
    raw_dir = GEMI_RAW_DIR if GEMI_RAW_DIR.exists() else LEGACY_RAW_DIR
    raw_dir.mkdir(parents=True, exist_ok=True)

    # Clear old sprite PNGs cleanly
    for old in SPRITES_DIR.glob("*.png"):
        old.unlink()

    processed: dict[str, Image.Image] = {}
    for st in STATE_ORDER:
        raw_file = None
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            cand = raw_dir / f"{st}{ext}"
            if cand.exists():
                raw_file = cand
                break
        if raw_file is None:
            continue

        print(f"[build_gemi] Processing {st} from {raw_file.name} ...")
        img = Image.open(raw_file)
        if _is_green_screen(img):
            clean = _remove_chroma_green(img)
        else:
            clean = _remove_flat_sticker_bg(img, tol=48.0, strip_white_border=True)
        clean = _cleanup_speckles(clean)
        bb = _largest_component_bbox(np.array(clean, dtype=np.uint8)[:, :, 3])
        target_ratio = 0.72 if st == "sleeping" else 0.88
        cell = _fit_to_cell(
            clean,
            SPRITE_CELL_SIZE,
            target_body_h=SPRITE_CELL_SIZE * target_ratio,
            raw_body_h=(bb[3] - bb[1]) if bb else None,
        )
        cell.save(SPRITES_DIR / f"{st}.png", format="PNG")
        processed[st] = cell

    idle_cell = processed.get("idle")
    if idle_cell is None:
        print("[build_gemi] ERROR: assets/raw_gemi/idle.* is required.", file=sys.stderr)
        return 1

    atlas = Image.new("RGBA", (SPRITE_CELL_SIZE * len(STATE_ORDER), SPRITE_CELL_SIZE), (0, 0, 0, 0))
    states_meta = {}
    for idx, st in enumerate(STATE_ORDER):
        has_dedicated = st in processed
        frame = processed[st] if has_dedicated else idle_cell
        atlas.paste(frame, (idx * SPRITE_CELL_SIZE, 0), frame)
        fname = st if has_dedicated else "idle"
        meta = STATES[st]
        states_meta[st] = {
            "index": idx,
            "file": f"sprites/{fname}.png",
            "dedicated": has_dedicated,
            "label": meta.label,
            "accent": meta.accent_hex,
            "priority": meta.priority,
        }

    atlas.save(SPRITESHEET_PATH, format="PNG")
    MANIFEST_PATH.write_text(
        json.dumps(
            {
                "name": "Gemi",
                "version": 2,
                "cellSize": SPRITE_CELL_SIZE,
                "columns": len(STATE_ORDER),
                "rows": 1,
                "spritesheet": SPRITESHEET_PATH.name,
                "states": states_meta,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[build_gemi] Wrote atlas: {SPRITESHEET_PATH} ({atlas.size[0]}x{atlas.size[1]})")
    print(f"[build_gemi] Dedicated poses: {', '.join(processed.keys())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
