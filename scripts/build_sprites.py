"""Process raw chroma-green mascot images into crisp transparent sprites & atlas.

Features:
- Excess-green chroma key + border flood fill + interior green-gap cleanup
- Smooth edge alpha matting and green-spill removal (zero green halo on dark UI)
- Bounding-box cropping, uniform scaling, and bottom-baseline alignment (256x256)
- Packs assets/spritesheet.png (7x1) and assets/manifest.json
"""

from __future__ import annotations

import json
import sys
from collections import deque
from pathlib import Path
from typing import Dict, List

import numpy as np
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from gemini_pet.config import (  # noqa: E402
    MANIFEST_PATH,
    RAW_SPRITES_DIR,
    SPRITE_CELL_SIZE,
    SPRITES_DIR,
    SPRITESHEET_PATH,
    STATE_ORDER,
    STATES,
)


def _sample_bg_color(rgb: np.ndarray) -> np.ndarray:
    """Estimate chroma background color from the four image corners."""
    h, w, _ = rgb.shape
    patch = max(8, min(h, w) // 32)
    samples = np.concatenate(
        [
            rgb[:patch, :patch].reshape(-1, 3),
            rgb[:patch, -patch:].reshape(-1, 3),
            rgb[-patch:, :patch].reshape(-1, 3),
            rgb[-patch:, -patch:].reshape(-1, 3),
        ],
        axis=0,
    )
    return np.median(samples, axis=0)


def _remove_chroma_green(img: Image.Image) -> Image.Image:
    """Remove solid #00FF00 background with soft edge matting and despill."""
    rgba = np.array(img.convert("RGBA"), dtype=np.float32)
    rgb = rgba[:, :, :3]
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]

    bg = _sample_bg_color(rgb)
    # Excess green metric: very strong on pure chroma green, near zero on white/blue/purple/pink/amber/red
    max_rb = np.maximum(r, b)
    excess_g = g - max_rb
    dist_bg = np.linalg.norm(rgb - bg[None, None, :], axis=2)

    # Definite background mask (tight enough to preserve outlines, generous enough to eat JPEG noise)
    is_bg_candidate = (excess_g > 38.0) | ((dist_bg < 95.0) & (excess_g > 20.0))

    # Border-connected flood fill keeps enclosed parts safe, while interior pure-green gaps are also cleared
    h, w = is_bg_candidate.shape
    visited = np.zeros((h, w), dtype=bool)
    queue: deque[tuple[int, int]] = deque()

    for x in range(w):
        if is_bg_candidate[0, x]:
            visited[0, x] = True
            queue.append((0, x))
        if is_bg_candidate[h - 1, x]:
            visited[h - 1, x] = True
            queue.append((h - 1, x))
    for y in range(h):
        if is_bg_candidate[y, 0] and not visited[y, 0]:
            visited[y, 0] = True
            queue.append((y, 0))
        if is_bg_candidate[y, w - 1] and not visited[y, w - 1]:
            visited[y, w - 1] = True
            queue.append((y, w - 1))

    while queue:
        cy, cx = queue.popleft()
        if cy > 0 and not visited[cy - 1, cx] and is_bg_candidate[cy - 1, cx]:
            visited[cy - 1, cx] = True
            queue.append((cy - 1, cx))
        if cy + 1 < h and not visited[cy + 1, cx] and is_bg_candidate[cy + 1, cx]:
            visited[cy + 1, cx] = True
            queue.append((cy + 1, cx))
        if cx > 0 and not visited[cy, cx - 1] and is_bg_candidate[cy, cx - 1]:
            visited[cy, cx - 1] = True
            queue.append((cy, cx - 1))
        if cx + 1 < w and not visited[cy, cx + 1] and is_bg_candidate[cy, cx + 1]:
            visited[cy, cx + 1] = True
            queue.append((cy, cx + 1))

    # Also knock out very obvious pure-green interior holes (between arms & body, etc.)
    interior_green = excess_g > 90.0
    bg_mask = visited | interior_green

    # Compute smooth alpha ramp around chroma boundary for crisp anti-aliased outlines
    alpha = np.ones((h, w), dtype=np.float32) * 255.0
    alpha[bg_mask] = 0.0

    # Soft transition band for semi-green edge pixels from JPEG compression / anti-aliasing
    soft_zone = (~bg_mask) & (excess_g > 10.0)
    # Linear fade: excess_g 10 -> 255, excess_g 65 -> 0
    soft_alpha = np.clip((65.0 - excess_g) / (65.0 - 10.0), 0.0, 1.0) * 255.0
    alpha[soft_zone] = np.minimum(alpha[soft_zone], soft_alpha[soft_zone])

    # Aggressive but natural green despill on pixels touching transparency
    out_r = r.copy()
    out_g = g.copy()
    out_b = b.copy()
    spill = excess_g > 4.0
    out_g[spill] = np.minimum(out_g[spill], max_rb[spill] + 2.0)

    # Darken faint bright-green fringe on semi-transparent outline pixels
    fringe = (alpha > 0) & (alpha < 220) & (excess_g > 12.0)
    out_g[fringe] = np.minimum(out_g[fringe], np.maximum(out_r[fringe], out_b[fringe]) * 0.92)
    out_r[fringe] *= 0.92
    out_b[fringe] *= 0.95

    result = np.stack([out_r, out_g, out_b, alpha], axis=2)
    result = np.clip(result, 0, 255).astype(np.uint8)
    return Image.fromarray(result, mode="RGBA")


def _cleanup_speckles(img: Image.Image, min_alpha: int = 24) -> Image.Image:
    """Zero out tiny noise speckles left after JPEG chroma keying."""
    arr = np.array(img, dtype=np.uint8)
    arr[arr[:, :, 3] < min_alpha, 3] = 0
    # Drop tiny isolated foreground islands (< 12 pixels) using fast BFS on low-res mask
    alpha = arr[:, :, 3] > 0
    h, w = alpha.shape
    seen = np.zeros((h, w), dtype=bool)
    for y in range(h):
        for x in range(w):
            if not alpha[y, x] or seen[y, x]:
                continue
            stack = [(y, x)]
            seen[y, x] = True
            comp: List[tuple[int, int]] = []
            while stack:
                cy, cx = stack.pop()
                comp.append((cy, cx))
                if cy > 0 and alpha[cy - 1, cx] and not seen[cy - 1, cx]:
                    seen[cy - 1, cx] = True
                    stack.append((cy - 1, cx))
                if cy + 1 < h and alpha[cy + 1, cx] and not seen[cy + 1, cx]:
                    seen[cy + 1, cx] = True
                    stack.append((cy + 1, cx))
                if cx > 0 and alpha[cy, cx - 1] and not seen[cy, cx - 1]:
                    seen[cy, cx - 1] = True
                    stack.append((cy, cx - 1))
                if cx + 1 < w and alpha[cy, cx + 1] and not seen[cy, cx + 1]:
                    seen[cy, cx + 1] = True
                    stack.append((cy, cx + 1))
            if len(comp) < 40:
                for cy, cx in comp:
                    arr[cy, cx, 3] = 0
    return Image.fromarray(arr, mode="RGBA")


def _largest_component_bbox(alpha: np.ndarray) -> tuple[int, int, int, int] | None:
    """Return (x0, y0, x1, y1) of the largest connected opaque component (the character body)."""
    mask = alpha > 32
    h, w = mask.shape
    seen = np.zeros((h, w), dtype=bool)
    best_count = 0
    best_bbox: tuple[int, int, int, int] | None = None

    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if not mask[y, x] or seen[y, x]:
                continue
            stack = [(y, x)]
            seen[y, x] = True
            count = 0
            min_x = max_x = x
            min_y = max_y = y
            while stack:
                cy, cx = stack.pop()
                count += 1
                if cx < min_x:
                    min_x = cx
                elif cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                elif cy > max_y:
                    max_y = cy
                for ny, nx in ((cy - 2, cx), (cy + 2, cx), (cy, cx - 2), (cy, cx + 2)):
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
            if count > best_count:
                best_count = count
                best_bbox = (min_x, min_y, max_x + 2, max_y + 2)
    return best_bbox


def _fit_to_cell(
    img: Image.Image,
    cell_size: int = SPRITE_CELL_SIZE,
    target_body_h: float | None = None,
    raw_body_h: int | None = None,
) -> Image.Image:
    """Crop tightly around opaque pixels, normalize body scale across states, and baseline-align."""
    arr = np.array(img, dtype=np.uint8)
    ys, xs = np.where(arr[:, :, 3] > 32)
    if len(xs) == 0 or len(ys) == 0:
        return Image.new("RGBA", (cell_size, cell_size), (0, 0, 0, 0))

    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    cropped = img.crop((x0, y0, x1, y1))

    # Leave crisp padding so props/ears/sparkles never clip during animations
    safe_margin = int(cell_size * 0.04)
    max_w = cell_size - safe_margin * 2
    max_h = cell_size - safe_margin * 2
    cw, ch = cropped.size
    fit_scale = min(max_w / max(cw, 1), max_h / max(ch, 1))

    if target_body_h is not None and raw_body_h and raw_body_h > 0:
        desired_scale = target_body_h / float(raw_body_h)
        scale = min(desired_scale, fit_scale)
    else:
        scale = min(int(cell_size * 0.84) / max(cw, 1), int(cell_size * 0.82) / max(ch, 1))

    nw = max(1, int(round(cw * scale)))
    nh = max(1, int(round(ch * scale)))
    resized = cropped.resize((nw, nh), Image.Resampling.LANCZOS)

    # Center horizontally on the character body (not dragged sideways by a floating badge)
    body_bbox = _largest_component_bbox(np.array(resized, dtype=np.uint8)[:, :, 3])
    canvas = Image.new("RGBA", (cell_size, cell_size), (0, 0, 0, 0))
    baseline_margin = int(cell_size * 0.07)

    if body_bbox is not None:
        bx0, by0, bx1, by1 = body_bbox
        body_cx = (bx0 + bx1) / 2.0
        paste_x = int(round(cell_size / 2.0 - body_cx))
        paste_x = max(safe_margin, min(paste_x, cell_size - safe_margin - nw))
        paste_y = cell_size - baseline_margin - by1
        paste_y = max(safe_margin, min(paste_y, cell_size - safe_margin - nh))
    else:
        paste_x = (cell_size - nw) // 2
        paste_y = cell_size - baseline_margin - nh

    canvas.paste(resized, (paste_x, paste_y), resized)
    return canvas


def _find_raw_file(state: str) -> Path | None:
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        candidate = RAW_SPRITES_DIR / f"{state}{ext}"
        if candidate.exists():
            return candidate
    return None


def build() -> int:
    SPRITES_DIR.mkdir(parents=True, exist_ok=True)
    cleaned_map: Dict[str, Image.Image] = {}
    body_heights: Dict[str, int] = {}
    missing: List[str] = []

    for state in STATE_ORDER:
        raw_path = _find_raw_file(state)
        if raw_path is None:
            missing.append(state)
            continue
        print(f"[build_sprites] Processing {state} from {raw_path.name} ...")
        img = Image.open(raw_path)
        clean = _remove_chroma_green(img)
        clean = _cleanup_speckles(clean)
        cleaned_map[state] = clean
        bb = _largest_component_bbox(np.array(clean, dtype=np.uint8)[:, :, 3])
        if bb is not None:
            body_heights[state] = bb[3] - bb[1]

    # Normalize standing pose body height to match idle (~74% of cell height)
    target_h = SPRITE_CELL_SIZE * 0.74
    processed: Dict[str, Image.Image] = {}
    for state, clean in cleaned_map.items():
        # Sleeping is seated/cozy so slightly shorter is natural
        st_target = SPRITE_CELL_SIZE * 0.66 if state == "sleeping" else target_h
        cell = _fit_to_cell(clean, SPRITE_CELL_SIZE, target_body_h=st_target, raw_body_h=body_heights.get(state))
        out_path = SPRITES_DIR / f"{state}.png"
        cell.save(out_path, format="PNG")
        processed[state] = cell

    if missing:
        print(f"[build_sprites] WARNING: Missing raw sprites for: {', '.join(missing)}")

    # Pack horizontal spritesheet atlas
    atlas = Image.new("RGBA", (SPRITE_CELL_SIZE * len(STATE_ORDER), SPRITE_CELL_SIZE), (0, 0, 0, 0))
    states_meta = {}
    for idx, state in enumerate(STATE_ORDER):
        frame = processed.get(state)
        if frame is not None:
            atlas.paste(frame, (idx * SPRITE_CELL_SIZE, 0), frame)
        meta = STATES[state]
        states_meta[state] = {
            "index": idx,
            "file": f"sprites/{state}.png",
            "label": meta.label,
            "accent": meta.accent_hex,
            "priority": meta.priority,
        }

    atlas.save(SPRITESHEET_PATH, format="PNG")
    manifest = {
        "name": "Gemi",
        "version": 1,
        "cellSize": SPRITE_CELL_SIZE,
        "columns": len(STATE_ORDER),
        "rows": 1,
        "spritesheet": SPRITESHEET_PATH.name,
        "states": states_meta,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[build_sprites] Wrote atlas: {SPRITESHEET_PATH} ({atlas.size[0]}x{atlas.size[1]})")
    print(f"[build_sprites] Wrote manifest: {MANIFEST_PATH}")
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(build())
