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

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
IDLE_SPRITE = PROJECT_ROOT / "assets" / "sprites" / "idle.png"
ICON_PATH = PROJECT_ROOT / "assets" / "gemi.ico"


def _build_icon() -> Path | None:
    if not IDLE_SPRITE.exists():
        return None
    img = Image.open(IDLE_SPRITE).convert("RGBA")
    # Crop slightly tighter around head/upper body so Gemi looks super crisp at small icon sizes
    w, h = img.size
    crop = img.crop((int(w * 0.08), int(h * 0.02), int(w * 0.92), int(h * 0.86)))
    side = max(crop.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(crop, ((side - crop.width) // 2, (side - crop.height) // 2), crop)
    sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    square.save(ICON_PATH, format="ICO", sizes=sizes)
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
