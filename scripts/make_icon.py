"""Rebuild assets/icon.ico and assets/icon.png from assets/logo-drawing.png.

Small sizes (taskbar, title bars, lists: 16-64 px) use the cat's solid lines, thickened
so they stay readable. Large sizes (128/256 px: Start menu, desktop) use the 48x48
halftone dot version that matches the app.

    python scripts/make_icon.py
"""

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
N = 48                                     # dots across for the halftone sizes
SOLID = {16: 25, 20: 21, 24: 19, 32: 15, 40: 11, 48: 9, 64: 7}   # size -> stroke thickening


def drawing_square():
    """The drawing's white lines as a square grayscale mask with a little margin."""
    im = Image.open(ASSETS / "logo-drawing.png").convert("RGBA")
    a = np.array(im).astype(float)
    lum = a[..., :3].mean(-1) * (a[..., 3] / 255)
    ys, xs = np.where(lum > 128)
    crop = lum[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = crop.shape
    side = max(h, w) + 40
    sq = np.zeros((side, side))
    sq[(side - h) // 2:(side - h) // 2 + h, (side - w) // 2:(side - w) // 2 + w] = crop
    return Image.fromarray(sq.astype(np.uint8))


def tile(S):
    bg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(bg).rounded_rectangle([0, 0, S - 1, S - 1], radius=S // 6, fill=(0, 0, 0, 255))
    return bg


def solid(sq, n, grow):
    S = 512
    bg = tile(S)
    m = sq.filter(ImageFilter.MaxFilter(grow)) if grow > 1 else sq
    m = m.resize((int(S * 0.88),) * 2, Image.LANCZOS)
    off = int(S * 0.06)
    bg.paste(Image.new("RGBA", m.size, (255, 255, 255, 255)), (off, off), m)
    return bg.resize((n, n), Image.LANCZOS)


def dots(sq, size):
    v = np.clip(np.array(sq.resize((N, N), Image.BOX)).astype(float) / 255 * 2.2, 0, 1)
    S = size * 4
    img = tile(S)
    d = ImageDraw.Draw(img)
    pad, pitch = S * 0.06, (S - 2 * S * 0.06) / N
    for r in range(N):
        for c in range(N):
            val = min(1, v[r, c] * 1.3) if v[r, c] >= 2 / 9 else 0
            rad = pitch * 0.5 * (0.15 + 0.85 * val) if val else pitch * 0.08
            g = int(60 + 195 * val) if val else 30
            cx, cy = pad + (c + .5) * pitch, pad + (r + .5) * pitch
            d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(g, g, g, 255))
    return img.resize((size, size), Image.LANCZOS)


def main():
    sq = drawing_square()
    imgs = [solid(sq, n, g) for n, g in SOLID.items()] + [dots(sq, 128), dots(sq, 256)]
    imgs[-1].save(ASSETS / "icon.png")
    imgs[-1].save(ASSETS / "icon.ico", format="ICO", sizes=[i.size for i in imgs], append_images=imgs[:-1])
    print("wrote", ASSETS / "icon.ico", [i.size[0] for i in imgs])


if __name__ == "__main__":
    main()
