"""Convert a green-screen .mp4 video clip into a seamless transparent frame loop.

Pipeline:
1. Extract frames with ffmpeg at target FPS (default 12 fps -> ~60 frames for 5s).
2. Run chroma-key green removal + despilling + speckle cleanup on every frame.
3. Compute ONE union bounding box across all frames so feet/body stay rock-steady
   with zero frame-to-frame jitter.
4. Center & baseline-align into SPRITE_CELL_SIZE x SPRITE_CELL_SIZE RGBA frames.
5. Save assets/frames/<state>/frame_XXX.png and assets/sprites/<state>_anim.webp.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from gemini_pet.config import SPRITE_CELL_SIZE, SPRITES_DIR  # noqa: E402
from scripts.build_sprites import _cleanup_speckles, _remove_chroma_green  # noqa: E402

FRAMES_ROOT = PROJECT_ROOT / "assets" / "frames"


def _find_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    winget_glob = list(Path.home().glob("AppData/Local/Microsoft/WinGet/Packages/*FFmpeg*/**/ffmpeg.exe"))
    if winget_glob:
        return str(winget_glob[0])
    raise FileNotFoundError("ffmpeg not found in PATH or WinGet packages.")


def _extract_frames(video_path: Path, out_dir: Path, fps: float) -> list[Path]:
    ffmpeg = _find_ffmpeg()
    pattern = str(out_dir / "raw_%04d.png")
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path),
        "-vf",
        f"fps={fps}",
        "-an",
        pattern,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return sorted(out_dir.glob("raw_*.png"))


def _remove_green_fast(img: Image.Image) -> Image.Image:
    """Fast vectorized chroma-key + despilling (border flood fill via scipy-free BFS fallback)."""
    # Reuse the battle-tested chroma keyer from build_sprites.py, downscaling huge 1080p frames
    # to 640px first so 60 frames process in just a few seconds while keeping >1.6x supersampling.
    w, h = img.size
    if max(w, h) > 640:
        scale = 640.0 / max(w, h)
        img = img.resize((int(round(w * scale)), int(round(h * scale))), Image.Resampling.LANCZOS)
    clean = _remove_chroma_green(img)
    return _cleanup_speckles(clean)


def process_video(
    video_path: Path,
    state: str,
    fps: float = 12.0,
    ping_pong: bool = False,
    fixed_canvas: bool = True,
) -> int:
    if not video_path.exists():
        print(f"[build_video] ERROR: video not found: {video_path}", file=sys.stderr)
        return 1

    print(f"[build_video] Extracting {fps} fps from {video_path.name} ...")
    with tempfile.TemporaryDirectory(prefix="gemini_pet_frames_") as tmp:
        raw_frames = _extract_frames(video_path, Path(tmp), fps=fps)
        if not raw_frames:
            print("[build_video] ERROR: no frames extracted.", file=sys.stderr)
            return 1
        print(f"[build_video] Extracted {len(raw_frames)} frames. Chroma-keying ...")

        cleaned_frames: list[Image.Image] = []
        union_x0, union_y0, union_x1, union_y1 = 10**9, 10**9, -1, -1

        for idx, rf in enumerate(raw_frames):
            im = Image.open(rf)
            rgba = _remove_green_fast(im)
            arr = np.array(rgba, dtype=np.uint8)
            ys, xs = np.where(arr[:, :, 3] > 32)
            if len(xs) > 0 and len(ys) > 0:
                union_x0 = min(union_x0, int(xs.min()))
                union_y0 = min(union_y0, int(ys.min()))
                union_x1 = max(union_x1, int(xs.max()) + 1)
                union_y1 = max(union_y1, int(ys.max()) + 1)
            cleaned_frames.append(rgba)
            if (idx + 1) % 15 == 0 or idx + 1 == len(raw_frames):
                print(f"[build_video]   Keyed {idx + 1}/{len(raw_frames)}")

    if union_x1 <= union_x0 or union_y1 <= union_y0:
        print("[build_video] ERROR: all frames became transparent!", file=sys.stderr)
        return 1

    cw_src, ch_src = cleaned_frames[0].size
    if fixed_canvas:
        # Uniform full-canvas mapping: guarantees 0.00px size pop across ALL clips sharing a camera frame!
        ux0, uy0, ux1, uy1 = 0, 0, cw_src, ch_src
        scale = min(SPRITE_CELL_SIZE / max(cw_src, 1), SPRITE_CELL_SIZE / max(ch_src, 1))
        out_w = max(1, int(round(cw_src * scale)))
        out_h = max(1, int(round(ch_src * scale)))
        paste_x = (SPRITE_CELL_SIZE - out_w) // 2
        paste_y = (SPRITE_CELL_SIZE - out_h) // 2
    else:
        # Add tiny padding around union crop
        pad = 4
        ux0 = max(0, union_x0 - pad)
        uy0 = max(0, union_y0 - pad)
        ux1 = min(cw_src, union_x1 + pad)
        uy1 = min(ch_src, union_y1 + pad)
        crop_w = ux1 - ux0
        crop_h = uy1 - uy0

        # Fit union box uniformly into SPRITE_CELL_SIZE cell (zero jitter across frames!)
        safe_margin = int(SPRITE_CELL_SIZE * 0.04)
        target_w = SPRITE_CELL_SIZE - safe_margin * 2
        target_h = SPRITE_CELL_SIZE - safe_margin * 2
        scale = min(target_w / max(crop_w, 1), target_h / max(crop_h, 1))
        out_w = max(1, int(round(crop_w * scale)))
        out_h = max(1, int(round(crop_h * scale)))
        paste_x = (SPRITE_CELL_SIZE - out_w) // 2
        baseline_margin = int(SPRITE_CELL_SIZE * 0.07)
        paste_y = SPRITE_CELL_SIZE - baseline_margin - out_h
        paste_y = max(safe_margin, min(paste_y, SPRITE_CELL_SIZE - safe_margin - out_h))

    if ping_pong and len(cleaned_frames) > 2:
        cleaned_frames = cleaned_frames + cleaned_frames[-2:0:-1]

    state_dir = FRAMES_ROOT / state
    if state_dir.exists():
        shutil.rmtree(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)

    final_frames: list[Image.Image] = []
    for idx, rgba in enumerate(cleaned_frames):
        cropped = rgba.crop((ux0, uy0, ux1, uy1))
        resized = cropped.resize((out_w, out_h), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (SPRITE_CELL_SIZE, SPRITE_CELL_SIZE), (0, 0, 0, 0))
        canvas.paste(resized, (paste_x, paste_y), resized)
        frame_path = state_dir / f"frame_{idx:03d}.png"
        canvas.save(frame_path, format="PNG")
        final_frames.append(canvas)

    # Write sequence metadata for SpriteEngine
    meta = {
        "state": state,
        "fps": fps,
        "frameCount": len(final_frames),
        "cellSize": SPRITE_CELL_SIZE,
        "pingPong": ping_pong,
        "sourceVideo": video_path.name,
    }
    (state_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # Also save crisp animated transparent WebP preview / portable asset
    webp_path = SPRITES_DIR / f"{state}_anim.webp"
    duration_ms = max(20, int(round(1000.0 / fps)))
    final_frames[0].save(
        webp_path,
        format="WEBP",
        save_all=True,
        append_images=final_frames[1:],
        duration=duration_ms,
        loop=0,
        lossless=False,
        quality=86,
        method=4,
    )
    print(f"[build_video] Saved {len(final_frames)} frames -> {state_dir}")
    print(f"[build_video] Saved animated WebP -> {webp_path} ({webp_path.stat().st_size // 1024} KB)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert green-screen mp4 to transparent sprite frames")
    parser.add_argument("video", help="Path to source .mp4 video")
    parser.add_argument("--state", default="idle", help="Target state key (idle/working/waiting/...)")
    parser.add_argument("--fps", type=float, default=12.0, help="Frames per second (default: 12)")
    parser.add_argument("--ping-pong", action="store_true", help="Mirror playback for guaranteed loop continuity")
    parser.add_argument("--crop-tight", action="store_true", help="Crop per-clip union bbox instead of uniform full-canvas scaling")
    args = parser.parse_args()
    return process_video(Path(args.video), args.state, fps=args.fps, ping_pong=args.ping_pong, fixed_canvas=not args.crop_tight)


if __name__ == "__main__":
    raise SystemExit(main())
