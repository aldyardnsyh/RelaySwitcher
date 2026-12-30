"""Generate crisp geometric RelaySwitcher app icons (.ico, .png, .svg, and live tray PIL images).

Matches `assets/relay-icon.svg`:
- Rounded squircle (`rx=15`) in Bright Navy gradient (`#1D4ED8` -> `#1E3A8A`) with subtle radial sheen
- Cross-routing bidirectional relay tracks: Track B (`#BFDBFE`) bottom-left -> top-right and
  Track A (`#FFFFFF`) top-left -> bottom-right with overpass cutout halo
- Active cyan relay pivot node (`#38BDF8`) with navy collar (`#1E3A8A`) and specular glint (`#E0F2FE`)
- True alpha cutout around the system-tray live status indicator dot
- 8x supersampling for small sizes (<= 48px) and 4x for larger sizes via LANCZOS
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Literal

from PIL import Image, ImageChops, ImageDraw

TrayState = Literal["connected", "connecting", "error", "stopped"]

BG_TOP = (29, 78, 216)        # #1D4ED8
BG_BOT = (30, 58, 138)        # #1E3A8A
HALO_COLOR = (30, 63, 159, 255)   # #1E3F9F
TRACK_A = (255, 255, 255, 255)    # #FFFFFF
TRACK_B = (191, 219, 254, 255)    # #BFDBFE
PIVOT_RING = (30, 58, 138, 255)   # #1E3A8A
PIVOT_CYAN = (56, 189, 248, 255)  # #38BDF8
PIVOT_GLINT = (224, 242, 254, 255)  # #E0F2FE

STATE_DOT_COLOR: dict[TrayState, tuple[int, int, int, int]] = {
    "connected": (16, 185, 129, 255),   # #10B981
    "connecting": (245, 158, 11, 255),  # #F59E0B
    "error": (239, 68, 68, 255),        # #EF4444
    "stopped": (148, 163, 184, 255),    # #94A3B8
}

SVG_MARK = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none" role="img" aria-label="RelaySwitcher">
  <defs>
    <linearGradient id="rs-bg" x1="8" y1="4" x2="56" y2="60" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#1D4ED8"/>
      <stop offset="100%" stop-color="#1E3A8A"/>
    </linearGradient>
    <radialGradient id="rs-sheen" cx="22%" cy="14%" r="72%">
      <stop offset="0%" stop-color="#60A5FA" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="#1E3A8A" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <!-- Squircle container -->
  <rect x="2" y="2" width="60" height="60" rx="15" fill="url(#rs-bg)"/>
  <rect x="2" y="2" width="60" height="60" rx="15" fill="url(#rs-sheen)"/>
  <rect x="2.75" y="2.75" width="58.5" height="58.5" rx="14.25" stroke="#FFFFFF" stroke-opacity="0.2" stroke-width="1.5"/>

  <!-- Cross-route track B (bottom-left to top-right) -->
  <path d="M13 43 H21 L43 21 H49.5" stroke="#BFDBFE" stroke-width="5.5" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M44.5 14.5 L51.5 21 L44.5 27.5" stroke="#BFDBFE" stroke-width="5.2" stroke-linecap="round" stroke-linejoin="round"/>

  <!-- Subtle overpass cutout halo for track A -->
  <path d="M21 21 L43 43" stroke="#1E3F9F" stroke-width="10" stroke-linecap="round"/>

  <!-- Cross-route track A (top-left to bottom-right) -->
  <path d="M13 21 H21 L43 43 H49.5" stroke="#FFFFFF" stroke-width="5.5" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M44.5 36.5 L51.5 43 L44.5 49.5" stroke="#FFFFFF" stroke-width="5.2" stroke-linecap="round" stroke-linejoin="round"/>

  <!-- Active cyan relay pivot node -->
  <circle cx="32" cy="32" r="7.5" fill="#1E3A8A"/>
  <circle cx="32" cy="32" r="5.25" fill="#38BDF8"/>
  <circle cx="30.8" cy="30.8" r="1.8" fill="#E0F2FE"/>
</svg>
"""


def _build_gradient_squircle(s: int) -> Image.Image:
    """Render the linear-gradient + radial-sheen rounded squircle on an s x s canvas."""
    # Render gradient at compact grid (max 128px) then smooth-upscale for speed & clean banding-free interpolation
    g = min(s, 128)
    grad = Image.new("RGBA", (g, g), (0, 0, 0, 255))
    px = grad.load()
    # Linear gradient vector from (8,4) -> (56,60) in 64-unit space
    x0, y0, x1, y1 = 8.0 / 64.0, 4.0 / 64.0, 56.0 / 64.0, 60.0 / 64.0
    dx, dy = x1 - x0, y1 - y0
    denom = dx * dx + dy * dy
    sx_c, sy_c, sr = 0.22, 0.14, 0.72

    for y in range(g):
        ny = (y + 0.5) / g
        for x in range(g):
            nx = (x + 0.5) / g
            t = max(0.0, min(1.0, ((nx - x0) * dx + (ny - y0) * dy) / denom))
            r = BG_TOP[0] + (BG_BOT[0] - BG_TOP[0]) * t
            gr = BG_TOP[1] + (BG_BOT[1] - BG_TOP[1]) * t
            b = BG_TOP[2] + (BG_BOT[2] - BG_TOP[2]) * t
            # Radial sheen #60A5FA at 28% opacity fading to 0
            dist = math.hypot(nx - sx_c, ny - sy_c) / sr
            if dist < 1.0:
                sa = 0.28 * (1.0 - dist)
                r = r * (1.0 - sa) + 96.0 * sa
                gr = gr * (1.0 - sa) + 165.0 * sa
                b = b * (1.0 - sa) + 250.0 * sa
            px[x, y] = (int(round(r)), int(round(gr)), int(round(b)), 255)

    grad_full = grad.resize((s, s), Image.Resampling.BILINEAR)
    pad = 2.0 * (s / 64.0)
    radius = 15.0 * (s / 64.0)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, s - pad, s - pad], radius=radius, fill=255)

    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    canvas.paste(grad_full, (0, 0), mask)

    # Crisp subtle white inner stroke
    border_img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    bd = ImageDraw.Draw(border_img)
    bp = 2.75 * (s / 64.0)
    br = 14.25 * (s / 64.0)
    bw = max(1, int(round(1.5 * (s / 64.0))))
    bd.rounded_rectangle([bp, bp, s - bp, s - bp], radius=br, outline=(255, 255, 255, 51), width=bw)
    return Image.alpha_composite(canvas, border_img)


def _draw_thick_polyline(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    width: float,
    color: tuple[int, int, int, int],
) -> None:
    """Draw a smooth rounded-cap, rounded-join polyline in Pillow."""
    w_int = max(1, int(round(width)))
    r = width / 2.0
    for i in range(len(pts) - 1):
        draw.line([pts[i], pts[i + 1]], fill=color, width=w_int)
    for x, y in pts:
        draw.ellipse([x - r, y - r, x + r, y + r], fill=color)


def render_relay_image(size: int = 256, tray_state: TrayState | None = None) -> Image.Image:
    """Render the RelaySwitcher logo at `size` x `size` with optical crispness."""
    scale = 8 if size <= 48 else 4
    s = size * scale
    img = _build_gradient_squircle(s)
    draw = ImageDraw.Draw(img)

    def u(val: float) -> float:
        return val * (s / 64.0)

    def pt(x: float, y: float) -> tuple[float, float]:
        return (u(x), u(y))

    is_small = size <= 24
    track_w = u(6.2 if is_small else 5.5)
    arrow_w = u(5.8 if is_small else 5.2)

    # Track B (bottom-left -> top-right, ice blue #BFDBFE)
    _draw_thick_polyline(draw, [pt(13, 43), pt(21, 43), pt(43, 21), pt(49.5, 21)], track_w, TRACK_B)
    _draw_thick_polyline(draw, [pt(44.5, 14.5), pt(51.5, 21), pt(44.5, 27.5)], arrow_w, TRACK_B)

    # Overpass cutout halo for Track A diagonal crossing
    _draw_thick_polyline(draw, [pt(21, 21), pt(43, 43)], u(10.0), HALO_COLOR)

    # Track A (top-left -> bottom-right, pure white #FFFFFF)
    _draw_thick_polyline(draw, [pt(13, 21), pt(21, 21), pt(43, 43), pt(49.5, 43)], track_w, TRACK_A)
    _draw_thick_polyline(draw, [pt(44.5, 36.5), pt(51.5, 43), pt(44.5, 49.5)], arrow_w, TRACK_A)

    # Active cyan relay pivot node at (32, 32)
    cx, cy = u(32), u(32)
    rr = u(7.8 if is_small else 7.5)
    cr = u(5.6 if is_small else 5.25)
    draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=PIVOT_RING)
    draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=PIVOT_CYAN)
    gx, gy, gr = u(30.8), u(30.8), u(1.8)
    draw.ellipse([gx - gr, gy - gr, gx + gr, gy + gr], fill=PIVOT_GLINT)

    # Live system-tray status indicator dot (top-right, true-alpha cutout)
    if tray_state is not None:
        dot_cx, dot_cy = u(53.0), u(11.0)
        cutout_r = u(9.8)
        dot_r = u(7.0)
        cut_mask = Image.new("L", (s, s), 255)
        ImageDraw.Draw(cut_mask).ellipse(
            [dot_cx - cutout_r, dot_cy - cutout_r, dot_cx + cutout_r, dot_cy + cutout_r],
            fill=0,
        )
        r, g, b, a = img.split()
        img = Image.merge("RGBA", (r, g, b, ImageChops.darker(a, cut_mask)))
        ImageDraw.Draw(img).ellipse(
            [dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r],
            fill=STATE_DOT_COLOR[tray_state],
        )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def generate_all_assets(assets_dir: Path | None = None) -> tuple[Path, Path]:
    """Generate relay-navy.ico, relay.ico, relay-icon.png (512px), relay-256.png, and relay-icon.svg."""
    out_dir = assets_dir or Path(__file__).parent
    out_dir.mkdir(parents=True, exist_ok=True)

    icon_svg_path = out_dir / "relay-icon.svg"
    if not icon_svg_path.is_file():
        icon_svg_path.write_text(SVG_MARK, encoding="utf-8")
    (out_dir / "relay.svg").write_text(icon_svg_path.read_text(encoding="utf-8"), encoding="utf-8")

    navy_ico_path = out_dir / "relay-navy.ico"
    legacy_ico_path = out_dir / "relay.ico"
    sizes = [16, 24, 32, 48, 64, 128, 256]
    base_256 = render_relay_image(256)
    variants = [render_relay_image(sz) for sz in sizes[:-1]]
    base_256.save(
        navy_ico_path,
        format="ICO",
        sizes=[(sz, sz) for sz in sizes],
        append_images=variants,
    )
    legacy_ico_path.write_bytes(navy_ico_path.read_bytes())

    base_512 = render_relay_image(512)
    base_512.save(out_dir / "relay-icon.png", format="PNG")
    base_256.save(out_dir / "relay-256.png", format="PNG")
    render_relay_image(64, tray_state="connected").save(out_dir / "tray-preview-64.png", format="PNG")
    return navy_ico_path, icon_svg_path


if __name__ == "__main__":
    ico, svg = generate_all_assets()
    print(f"Generated: {ico} and {svg}")
