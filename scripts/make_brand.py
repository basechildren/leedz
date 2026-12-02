"""Cut the logo mark, favicons and README lockup from documents/brand/leadpulse-logo.jpg.
Usage: make brand (needs Pillow, fetched by uv for this one command)
"""

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "documents" / "brand" / "leadpulse-logo.jpg"
OUT = ROOT / "console" / "public" / "brand"


def transparent(image: Image.Image) -> Image.Image:
    """White background to alpha; every visible pixel takes the one brand blue (no fringes)."""
    rgb = image.convert("RGB")
    pixels = rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata()
    blues = [p for p in pixels if p[2] > 140 and p[0] < 80]
    blues.sort(key=sum)
    color = blues[len(blues) // 2]
    alpha = rgb.convert("L").point(lambda v: 0 if v > 235 else min(255, int((235 - v) * 2.2)))
    out = Image.new("RGBA", rgb.size, (*color, 0))
    out.putalpha(alpha)
    return out


def crop(image: Image.Image, box: tuple[int, int, int, int], pad: int) -> Image.Image:
    region = image.crop(box)
    bbox = region.getchannel("A").point(lambda a: 255 if a > 60 else 0).getbbox()
    assert bbox
    left, top, right, bottom = bbox
    return region.crop((left - pad, top - pad, right + pad, bottom + pad))


def square(image: Image.Image, size: int) -> Image.Image:
    side = max(image.size)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
    return canvas.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    logo = transparent(Image.open(SOURCE))
    width, height = logo.size
    mark = crop(logo, (0, 0, width, int(height * 0.6)), pad=14)  # the house and roof only
    lockup = crop(logo, (0, 0, width, int(height * 0.95)), pad=16)
    mark.resize((round(56 * mark.width / mark.height), 56), Image.LANCZOS).save(
        OUT / "logo-mark.png"
    )  # 28 px tall at 2x
    lockup.resize((480, round(480 * lockup.height / lockup.width)), Image.LANCZOS).save(
        OUT / "logo.png"
    )
    for size in (32, 64):
        square(mark, size).save(OUT / f"favicon-{size}.png")
    touch = Image.new("RGBA", (180, 180), (255, 255, 255, 255))
    icon = square(mark, 140)
    touch.paste(icon, (20, 20), icon)
    touch.save(OUT / "apple-touch-icon.png")
    print("wrote", ", ".join(sorted(p.name for p in OUT.iterdir())))


if __name__ == "__main__":
    main()
