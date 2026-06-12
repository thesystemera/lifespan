"""Generate PWA icons and iOS splash screens from source PNGs.

Defaults read from raw_png_images/ relative to this script.
"""

import argparse
import shutil
import sys
from pathlib import Path

from PIL import Image

BG_COLOR = (13, 11, 7)  # #0d0b07 — warm earth-black


def resolve(path: str, script_dir: Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (script_dir / p).resolve()


def validate(path: Path, label: str) -> Image.Image:
    if not path.exists():
        print(f"Error: {label} not found: {path}")
        sys.exit(1)
    img = Image.open(path).convert("RGBA")
    if img.width < 1024 or img.height < 1024:
        print(f"Warning: {label} is {img.width}x{img.height}, recommend at least 1024x1024")
    return img


def resize(img: Image.Image, size: int) -> Image.Image:
    return img.resize((size, size), Image.LANCZOS)


def maskable(img: Image.Image, size: int) -> Image.Image:
    """Icon centred at 75% scale on BG_COLOR — 25% safe-zone padding."""
    canvas = Image.new("RGBA", (size, size), BG_COLOR + (255,))
    icon_size = int(size * 0.75)
    icon = img.resize((icon_size, icon_size), Image.LANCZOS)
    offset = (size - icon_size) // 2
    canvas.paste(icon, (offset, offset), icon)
    return canvas


def splash(bg_img: Image.Image, width: int, height: int) -> Image.Image:
    """Scale splash source to cover target resolution, centre-cropped."""
    scale = max(width / bg_img.width, height / bg_img.height)
    scaled_w = int(bg_img.width * scale)
    scaled_h = int(bg_img.height * scale)
    scaled = bg_img.resize((scaled_w, scaled_h), Image.LANCZOS)
    offset_x = (scaled_w - width) // 2
    offset_y = (scaled_h - height) // 2
    return scaled.crop((offset_x, offset_y, offset_x + width, offset_y + height))


def save(img: Image.Image, out_dir: Path, name: str) -> Path:
    path = out_dir / name
    img.save(path, "PNG", optimize=True)
    return path


def main():
    script_dir = Path(__file__).resolve().parent
    raw_dir = script_dir / "raw_png_images"

    parser = argparse.ArgumentParser(description="Generate PWA icons and splash screens")
    parser.add_argument("--icon", default=str(raw_dir / "icon.png"),
                        help="Path to icon source PNG (default: raw_png_images/icon.png)")
    parser.add_argument("--splash", default=str(raw_dir / "splashscreen.png"),
                        help="Path to splash source PNG (default: raw_png_images/splashscreen.png)")
    parser.add_argument("--out", default=str((script_dir / "../../frontend/public/icons").resolve()),
                        help="Output directory (default: frontend/public/icons)")
    args = parser.parse_args()

    icon_path = resolve(args.icon, script_dir)
    splash_path = resolve(args.splash, script_dir)
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    icon_src = validate(icon_path, "Icon source")
    splash_src = validate(splash_path, "Splash source")
    created = []

    # PWA manifest icons
    for size in (192, 512):
        p = save(resize(icon_src, size), out_dir, f"icon-{size}x{size}.png")
        created.append((p, f"{size}x{size}"))
        mp = save(maskable(icon_src, size), out_dir, f"maskable-{size}x{size}.png")
        created.append((mp, f"{size}x{size} maskable"))

    # Apple touch icons
    for size in (180, 120, 152, 167):
        name = "apple-touch-icon.png" if size == 180 else f"apple-touch-icon-{size}.png"
        p = save(resize(icon_src, size), out_dir, name)
        created.append((p, f"{size}x{size}"))

    # Favicons
    for size in (16, 32):
        p = save(resize(icon_src, size), out_dir, f"favicon-{size}x{size}.png")
        created.append((p, f"{size}x{size}"))
    favicon_48 = save(resize(icon_src, 48), out_dir, "favicon-48x48.png")
    created.append((favicon_48, "48x48"))

    # favicon.ico — Pillow can write multi-res .ico
    ico_path = out_dir / "favicon.ico"
    ico_img = icon_src.resize((48, 48), Image.LANCZOS)
    try:
        ico_img.save(ico_path, "ICO", sizes=[(16, 16), (32, 32), (48, 48)])
        created.append((ico_path, "multi-res .ico (16/32/48)"))
    except (OSError, ValueError, RuntimeError):
        favicon_32 = out_dir / "favicon-32x32.png"
        shutil.copy(favicon_32, ico_path)
        created.append((ico_path, "copy of 32x32 (replace with proper .ico before production)"))

    # Windows tile
    p = save(resize(icon_src, 150), out_dir, "mstile-150x150.png")
    created.append((p, "150x150"))

    # iOS splash screens
    splash_specs = [
        ("splash-iphone5-320x568.png", 640, 1136),
        ("splash-iphone6-375x667.png", 750, 1334),
        ("splash-iphone6p-414x736.png", 1242, 2208),
        ("splash-iphonex-375x812.png", 1125, 2436),
        ("splash-iphonexr-414x828.png", 828, 1792),
        ("splash-iphonexmax-414x896.png", 1242, 2688),
        ("splash-ipad-768x1024.png", 1536, 2048),
        ("splash-ipadpro-834x1112.png", 1668, 2224),
        ("splash-ipadpro3-834x1194.png", 1668, 2388),
        ("splash-ipadpro4-1024x1366.png", 2048, 2732),
    ]
    for filename, w, h in splash_specs:
        p = save(splash(splash_src, w, h), out_dir, filename)
        created.append((p, f"{w}x{h} splash"))

    print(f"\nGenerated {len(created)} assets in {out_dir}/\n")
    for path, desc in created:
        size_kb = path.stat().st_size / 1024
        print(f"  {path.name:<38} {desc:<28} {size_kb:>7.1f} KB")


if __name__ == "__main__":
    main()
