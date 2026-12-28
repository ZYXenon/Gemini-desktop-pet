"""Create a Windows Desktop shortcut (.lnk) pointing directly to this repo.

Because the shortcut targets the repo's own main.py / start.bat in place,
any future code or animation updates take effect automatically when launched.

Usage:
    python scripts/create_desktop_shortcut.py
    python scripts/create_desktop_shortcut.py --name "Gemi"
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ICON_PATH = PROJECT_ROOT / "assets" / "gemi_star.ico"


def _build_icon() -> Path:
    """Render a crisp minimalist Gemini 4-point star icon (256px supersampled)."""
    size = 512
    # Rounded-square deep navy badge so the star pops cleanly on light & dark desktops
    base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(base)
    pad = 24
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=116,
        fill=(18, 22, 42, 255),
        outline=(99, 102, 241, 140),
        width=6,
    )

    # Smooth Gemini 4-point concave star mask via superellipse curve: |x|^p + |y|^p <= r^p
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    nx = (xx - cx) / 168.0
    ny = (yy - cy) / 168.0
    p = 0.56
    dist = np.abs(nx) ** p + np.abs(ny) ** p
    # Anti-aliased edge
    alpha = np.clip((1.0 - dist) / 0.045, 0.0, 1.0) * 255.0

    # Smooth diagonal Gemini gradient: royal blue -> violet -> soft magenta-pink
    t = np.clip((nx + 0.75) * 0.52 + (ny + 0.75) * 0.25, 0.0, 1.0)
    c0 = np.array([66.0, 133.0, 244.0])   # #4285F4 blue
    c1 = np.array([139.0, 92.0, 246.0])   # #8B5CF6 violet
    c2 = np.array([236.0, 72.0, 153.0])   # #EC4899 pink
    rgb = np.where(
        t[:, :, None] < 0.5,
        c0 + (c1 - c0) * (t[:, :, None] * 2.0),
        c1 + (c2 - c1) * ((t[:, :, None] - 0.5) * 2.0),
    )
    star_arr = np.clip(np.dstack([rgb, alpha]), 0, 255).astype(np.uint8)
    star = Image.fromarray(star_arr, mode="RGBA")
    base.alpha_composite(star)

    # Save multi-resolution Windows ICO
    sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    master = base.resize((256, 256), Image.Resampling.LANCZOS)
    master.save(ICON_PATH, format="ICO", sizes=sizes)
    return ICON_PATH


def _find_pythonw() -> str:
    sibling = Path(sys.executable).with_name("pythonw.exe")
    if sibling.exists():
        return str(sibling)
    found = shutil.which("pythonw")
    if found:
        return found
    return sys.executable


def create_shortcut(name: str = "Gemi") -> int:
    if os.name != "nt":
        print("[shortcut] Desktop .lnk creation is Windows-only.", file=sys.stderr)
        return 1

    icon_path = _build_icon()
    pyw = _find_pythonw()
    main_py = PROJECT_ROOT / "main.py"
    icon_loc = f"{icon_path},0" if icon_path and icon_path.exists() else ""

    ps_script = f"""
$desktop = [Environment]::GetFolderPath('Desktop')
$lnkPath = Join-Path $desktop '{name}.lnk'
$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut($lnkPath)
$sc.TargetPath = '{pyw}'
$sc.Arguments = '"{main_py}"'
$sc.WorkingDirectory = '{PROJECT_ROOT}'
$sc.Description = 'Gemi - Gemini / Antigravity Desktop Pet'
if ('{icon_loc}' -ne '') {{ $sc.IconLocation = '{icon_loc}' }}
$sc.Save()
Write-Output $lnkPath
"""
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        capture_output=True,
        text=True,
        check=True,
    )
    lnk = proc.stdout.strip()
    print(f"[shortcut] Created: {lnk}")
    print(f"[shortcut] Target : {pyw} \"{main_py}\"")
    if icon_path:
        print(f"[shortcut] Icon   : {icon_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a Windows Desktop shortcut for Gemi")
    parser.add_argument("--name", default="Gemi", help="Shortcut filename (without .lnk)")
    args = parser.parse_args()
    return create_shortcut(args.name)


if __name__ == "__main__":
    raise SystemExit(main())
