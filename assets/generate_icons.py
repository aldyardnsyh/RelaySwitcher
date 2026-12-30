"""Generate crisp geometric Relay app icons (.ico, .svg, and live system-tray PIL images).

Design language:
- Symmetrical twin-track relay mark centered optically & mathematically at (32, 32)
- Authoritative Bright Navy Blue (#1B4298) container with crisp #133175 border
- Pure crisp white (#FFFFFF) primary track + soft sky-ice (#BFD4FA) return track
- True alpha cutout around the system-tray status indicator dot
- 8x supersampling for small icon sizes (<= 48px) and 4x for large sizes via LANCZOS
- Saves versioned `relay-navy.ico` to permanently bust Windows Explorer IconCache
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from PIL import Image, ImageChops, ImageDraw

TrayState = Literal["connected", "connecting", "error", "stopped"]

NAVY_BG = (27, 66, 152, 255)       # #1B4298 (bright assertive navy)
NAVY_BORDER = (19, 49, 117, 255)   # #133175 crisp edge
WHITE = (255, 255, 255, 255)       # #FFFFFF
ICE_BLUE = (191, 212, 250, 255)    # #BFD4FA subtle return track tint

STATE_DOT_COLOR: dict[TrayState, tuple[int, int, int, int]] = {
    "connected": (16, 185, 129, 255),   # #10B981
    "connecting": (245, 158, 11, 255),  # #F59E0B
    "error": (239, 68, 68, 255),        # #EF4444
    "stopped": (148, 163, 184, 255),    # #94A3B8
}

SVG_MARK = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none" role="img" aria-label="Relay">
  <rect x="2" y="2" width="60" height="60" rx="14.5" fill="#1B4298"/>
  <rect x="2.75" y="2.75" width="58.5" height="58.5" rx="13.75" stroke="#133175" stroke-width="1.5"/>
  <!-- Top outbound relay track (Gemini -> Antigravity) -->
  <rect x="14" y="15.75" width="11" height="11" rx="3" fill="#FFFFFF"/>
  <rect x="29" y="18.25" width="21" height="6" rx="3" fill="#FFFFFF"/>
  <!-- Bottom return relay track (Antigravity -> Gemini) -->
  <rect x="14" y="38.25" width="19" height="6" rx="3" fill="#BFD4FA"/>
  <circle cx="43" cy="41.25" r="5" stroke="#FFFFFF" stroke-width="4"/>
</svg>
"""


def render_relay_image(size: int = 256, tray_state: TrayState | None = None) -> Image.Image:
    """Render the Bright Navy Relay icon at `size` x `size` with optical crispness."""
    scale = 8 if size <= 48 else 4
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    def u(val: float) -> float:
        return val * (s / 64.0)

    is_small = size <= 24

    # 1. Squircle container (reads crisply on both light and dark Windows surfaces)
    pad = u(1.0 if is_small else 2.0)
    radius = u(14.0 if is_small else 14.5)
    border_w = max(scale if is_small else 1, int(round(u(1.8 if is_small else 1.5))))
    draw.rounded_rectangle(
        [pad, pad, s - pad, s - pad],
        radius=radius,
        fill=NAVY_BG,
        outline=NAVY_BORDER,
        width=border_w,
    )

    if is_small:
        # Optical hinting for 16px/24px so every track and ring hole stays sharp
        # Top track (cy = 21.25)
        draw.rounded_rectangle(
            [u(12.5), u(15.0), u(24.5), u(27.0)],
            radius=u(3.0),
            fill=WHITE,
        )
        draw.rounded_rectangle(
            [u(28.5), u(17.5), u(51.5), u(24.5)],
            radius=u(3.5),
            fill=WHITE,
        )

        # Bottom track (cy = 41.25)
        draw.rounded_rectangle(
            [u(12.5), u(37.75), u(33.0), u(44.75)],
            radius=u(3.5),
            fill=ICE_BLUE,
        )
        cx, cy = u(43.5), u(41.25)
        outer_r = u(7.8)
        inner_r = u(3.0)
        draw.ellipse([cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r], fill=WHITE)
        draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], fill=NAVY_BG)
    else:
        # 2. Top track: solid rounded square node (left) + crisp outbound bar (right)
        draw.rounded_rectangle(
            [u(14.0), u(15.75), u(25.0), u(26.75)],
            radius=u(3.0),
            fill=WHITE,
        )
        draw.rounded_rectangle(
            [u(29.0), u(18.25), u(50.0), u(24.25)],
            radius=u(3.0),
            fill=WHITE,
        )

        # 3. Bottom track: ice-blue return bar (left) + crisp hollow ring node (right)
        draw.rounded_rectangle(
            [u(14.0), u(38.25), u(33.0), u(44.25)],
            radius=u(3.0),
            fill=ICE_BLUE,
        )
        cx, cy = u(43.0), u(41.25)
        outer_r = u(7.0)
        inner_r = u(3.0)
        draw.ellipse([cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r], fill=WHITE)
        draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], fill=NAVY_BG)

    # 4. System tray live status indicator with crisp true-alpha cutout (top-right, clear of tracks)
    if tray_state is not None:
        dot_cx, dot_cy = u(53.0), u(11.0)
        cutout_r = u(9.8)
        dot_r = u(7.0)
        cut_mask = Image.new("L", (s, s), 255)
        cut_draw = ImageDraw.Draw(cut_mask)
        cut_draw.ellipse(
            [dot_cx - cutout_r, dot_cy - cutout_r, dot_cx + cutout_r, dot_cy + cutout_r],
            fill=0,
        )
        r, g, b, a = img.split()
        new_a = ImageChops.darker(a, cut_mask)
        img = Image.merge("RGBA", (r, g, b, new_a))
        draw = ImageDraw.Draw(img)
        draw.ellipse(
            [dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r],
            fill=STATE_DOT_COLOR[tray_state],
        )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def generate_all_assets(assets_dir: Path | None = None) -> tuple[Path, Path]:
    """Generate relay-navy.ico (multi-size), relay.ico, and relay.svg inside assets_dir.

    Returns `(navy_ico_path, svg_path)`.
    """
    out_dir = assets_dir or Path(__file__).parent
    out_dir.mkdir(parents=True, exist_ok=True)

    svg_path = out_dir / "relay.svg"
    svg_path.write_text(SVG_MARK, encoding="utf-8")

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

    # Keep relay.ico synced so favicon.ico and any legacy references also show Bright Navy
    legacy_ico_path.write_bytes(navy_ico_path.read_bytes())

    base_256.save(out_dir / "relay-256.png", format="PNG")
    render_relay_image(64, tray_state="connected").save(out_dir / "tray-preview-64.png", format="PNG")
    return navy_ico_path, svg_path


if __name__ == "__main__":
    ico, svg = generate_all_assets()
    print(f"Generated: {ico} and {svg}")
