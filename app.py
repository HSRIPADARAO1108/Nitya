import base64
import datetime
import io
import math
import re
import unicodedata
from pathlib import Path
from urllib.parse import quote as urlquote

import streamlit as st
import streamlit.components.v1 as components
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, features

# ---------------------------------------------------------------------------
# Paths & Canvas Configuration
# ---------------------------------------------------------------------------
HERE = Path(__file__).parent
FONT_REGULAR = HERE / "NotoSansKannada.ttf"
FONT_BOLD = HERE / "NotoSansKannada-Bold.ttf"  # Optional static bold if present
ART = HERE / "shrine.jpeg"
WATERMARK = HERE / "watermark.png"

OY = 235
W, H = 1080, 1227 + OY
BG = (255, 246, 20)
YEL, NAVY = BG, (29, 42, 68)

# ---------------------------------------------------------------------------
# Bold & Darkness Tuning Controls (Adjust here to fine-tune)
# ---------------------------------------------------------------------------
INK_COLOR = (0, 0, 0)         # Deep pure black for maximum contrast on yellow
BLK = INK_COLOR               # Keep border/ornament ink matching deep black
TITLE_WEIGHT = 900            # Target weight for title (100..900)
QUOTE_WEIGHT = 850            # Target weight for main quote (100..900)
META_WEIGHT = 800             # Target weight for author & footer (100..900)
BOLD_STROKE_DIVISOR = 36      # Smaller = thicker stroke (e.g., 32–42); 0 disables scaling stroke
BOLD_EXTRA_STROKE = 1         # Extra px stroke (0 = none, 1 = bolder, 2 = heavy; keep small for loops)

# ---------------------------------------------------------------------------
# Adaptive Big / Small Text & Alignment Controls (Adjust here to fine-tune)
# ---------------------------------------------------------------------------
QUOTE_BOX = (180, 338 + OY, 720, 580)  # (x, y, width, height) inside frame
QUOTE_BOX_PAD_X = 10                   # Inner left/right margin inside QUOTE_BOX
QUOTE_BOX_PAD_Y = 10                   # Inner top/bottom margin inside QUOTE_BOX
QUOTE_OFFSET_X = 0                     # Fine horizontal shift in px (- is left, + is right)
QUOTE_OFFSET_Y = 0                     # Fine vertical shift in px (- is up, + is down)
QUOTE_ALIGN = "center"                 # "center", "left", or "right"

SMALL_TEXT_MAX_SIZE = 104              # Max font size for short/few-line quotes
BIG_TEXT_MAX_SIZE = 74                 # Starting font size when text has many/long lines
QUOTE_MIN_FONT_SIZE = 18               # Floor font size before wrapping long lines
QUOTE_LINE_HEIGHT_MULT = 1.62          # Vertical line spacing for Kannada matras/ottaksharas
STRICT_USER_LINES = True               # Keep user lines intact unless a line overflows width
PRESERVE_SPACES = True                 # Keep intentional multiple spaces inside a line

# ---------------------------------------------------------------------------
# Fixed Template Copy & Layout Coordinates
# ---------------------------------------------------------------------------
TITLE = "ನಿತ್ಯ ಸತ್ಯ"
AUTHOR = "ಕೆ. ಎಸ್. ಗುರುರಾಜ್"
FOOTER = ": ಲೋಕಾ ಸಮಸ್ತಾ ಸುಖಿನೋಭವಂತು :"

ART_OPACITY = 1.0
ART_CENTER = (540, 160)
ART_HEIGHT = 300

AUTHOR_Y = 1094 + OY
FOOTER_Y = 1160 + OY
CENTER_X = W / 2

WM_CENTER = (540, 625 + OY)
WM_HEIGHT = 560
WM_OPACITY = 0.24


# ---------------------------------------------------------------------------
# Font Loading, Shaping & Bold Support
# ---------------------------------------------------------------------------
def has_raqm() -> bool:
    """Check if Pillow was built with HarfBuzz/Raqm for proper Kannada shaping."""
    return bool(features.check("raqm"))


@st.cache_resource
def load_font_with_bold(size: int, weight: int = 850) -> tuple[ImageFont.FreeTypeFont, bool]:
    """
    Loads NotoSansKannada with strong bold support:
    1. Uses NotoSansKannada-Bold.ttf if present for bold weights.
    2. Otherwise loads NotoSansKannada.ttf and inspects its variable axes dynamically
       so single-axis ('wght') variable fonts apply the requested weight cleanly.
    Returns (font_object, is_true_bold_applied).
    """
    font_path = FONT_BOLD if (weight >= 650 and FONT_BOLD.exists()) else FONT_REGULAR
    layout_engine = ImageFont.Layout.RAQM if has_raqm() else ImageFont.Layout.BASIC
    f = ImageFont.truetype(str(font_path), int(size), layout_engine=layout_engine)

    if font_path == FONT_BOLD:
        return f, True

    true_bold = False
    try:
        axes = f.get_variation_axes()
        if axes:
            coords = []
            for ax in axes:
                tag = ax.get("tag") or ax.get("name", "")
                if tag in ("wght", "Weight"):
                    clamped = max(ax["minimum"], min(ax["maximum"], weight))
                    coords.append(clamped)
                    if clamped >= 700:
                        true_bold = True
                else:
                    coords.append(ax["default"])
            f.set_variation_by_axes(coords)
    except Exception:
        pass

    return f, true_bold


def get_stroke_width(requested_weight: int, true_bold: bool, font_size: int) -> int:
    """
    Computes stroke width so text stays unmistakably bold and dark without
    closing small Kannada loops/counters.
    """
    if requested_weight < 650:
        return 0

    scaled = round(font_size / BOLD_STROKE_DIVISOR) if BOLD_STROKE_DIVISOR > 0 else 0
    extra = max(0, BOLD_EXTRA_STROKE)

    if true_bold:
        return max(extra, scaled)
    return max(1 + extra, scaled + extra)


def normalize_kannada(text: str) -> str:
    """Normalize Unicode to NFC so split Kannada vowel signs combine cleanly."""
    return unicodedata.normalize("NFC", text)


# ---------------------------------------------------------------------------
# Text Measurement, Wrapping & Adaptive Sizing
# ---------------------------------------------------------------------------
def measure_text_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    f: ImageFont.FreeTypeFont,
    stroke_w: int = 0,
) -> float:
    if not text:
        return 0.0
    bbox = draw.textbbox((0, 0), text, font=f, stroke_width=stroke_w)
    return float(bbox[2] - bbox[0])


def _wrap_overflowing_line(
    draw: ImageDraw.ImageDraw,
    line_text: str,
    f: ImageFont.FreeTypeFont,
    max_w: float,
    stroke_w: int,
) -> list[str]:
    """Wraps a single line only when its measured width exceeds `max_w`."""
    if line_text == "" or measure_text_width(draw, line_text, f, stroke_w) <= max_w:
        return [line_text]

    if PRESERVE_SPACES:
        tokens = re.findall(r"\S+|\s+", line_text)
        out: list[str] = []
        cur = ""
        gap = ""
        for tok in tokens:
            if tok.isspace():
                if cur:
                    gap += tok
                continue
            cand = f"{cur}{gap}{tok}"
            if measure_text_width(draw, cand, f, stroke_w) <= max_w or not cur:
                cur = cand
                gap = ""
            else:
                out.append(cur.rstrip())
                cur = tok
                gap = ""
        if cur:
            out.append(cur.rstrip())
        return out or [line_text]

    words = line_text.split()
    out = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if measure_text_width(draw, cand, f, stroke_w) <= max_w or not cur:
            cur = cand
        else:
            out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    return out or [line_text]


def extract_user_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    f: ImageFont.FreeTypeFont,
    max_w: float,
    stroke_w: int = 0,
    wrap_if_overflow: bool = False,
) -> list[str]:
    """
    Preserves explicit `\n` lines from the user. During size search (`wrap_if_overflow=False`),
    lines are kept intact so long lines scale down first; if `wrap_if_overflow=True` (used
    when even `QUOTE_MIN_FONT_SIZE` is wider than `max_w`), overflowing lines wrap cleanly
    so nothing is ever clipped off the side.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")

    lines: list[str] = []
    for raw in raw_lines:
        clean_line = raw.rstrip(" \t")
        if not PRESERVE_SPACES and clean_line:
            clean_line = " ".join(clean_line.split())
        if wrap_if_overflow or not STRICT_USER_LINES:
            lines.extend(_wrap_overflowing_line(draw, clean_line, f, max_w, stroke_w))
        else:
            lines.append(clean_line)
    return lines


def _pick_starting_font_size(text: str) -> int:
    """
    Adapts starting font size for small/short text vs. big/long text:
    - Short text (1–2 lines, concise length) can scale up to `SMALL_TEXT_MAX_SIZE`.
    - Longer or multi-line text starts at `BIG_TEXT_MAX_SIZE` so it fits comfortably.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    max_len = max((len(ln) for ln in non_empty), default=0)

    if len(non_empty) <= 2 and max_len <= 28:
        return SMALL_TEXT_MAX_SIZE
    if len(non_empty) <= 3 and max_len <= 18:
        return max(BIG_TEXT_MAX_SIZE, min(SMALL_TEXT_MAX_SIZE, 88))
    return BIG_TEXT_MAX_SIZE


def fit_quote_lines(
    draw: ImageDraw.ImageDraw,
    clean_quote: str,
    usable_w: float,
    usable_h: float,
) -> tuple[ImageFont.FreeTypeFont, list[str], float, int]:
    """
    Finds the largest font size that fits `clean_quote` within `(usable_w, usable_h)`.
    If even `QUOTE_MIN_FONT_SIZE` overflows horizontally or vertically, wraps any
    wide line and scales down until it fits without clipping.
    """
    start_size = max(_pick_starting_font_size(clean_quote), QUOTE_MIN_FONT_SIZE)

    # Pass 1: Keep explicit user lines intact while scaling down to fit
    for size in range(start_size, QUOTE_MIN_FONT_SIZE - 1, -2):
        f, is_bold = load_font_with_bold(size, QUOTE_WEIGHT)
        sw = get_stroke_width(QUOTE_WEIGHT, is_bold, size)
        lh = size * QUOTE_LINE_HEIGHT_MULT
        lines = extract_user_lines(draw, clean_quote, f, usable_w, stroke_w=sw, wrap_if_overflow=False)

        widest = max((measure_text_width(draw, ln, f, sw) for ln in lines), default=0.0)
        total_h = len(lines) * lh
        if total_h <= usable_h and widest <= usable_w:
            return f, lines, lh, sw

    # Pass 2: Allow wrapping lines that exceed `usable_w` at `QUOTE_MIN_FONT_SIZE`
    f_min, is_bold_min = load_font_with_bold(QUOTE_MIN_FONT_SIZE, QUOTE_WEIGHT)
    sw_min = get_stroke_width(QUOTE_WEIGHT, is_bold_min, QUOTE_MIN_FONT_SIZE)
    lh_min = QUOTE_MIN_FONT_SIZE * QUOTE_LINE_HEIGHT_MULT
    wrapped_lines = extract_user_lines(
        draw, clean_quote, f_min, usable_w, stroke_w=sw_min, wrap_if_overflow=True
    )

    # If wrapped lines still exceed `usable_h`, tighten line height slightly down to 1.35x
    for mult in (QUOTE_LINE_HEIGHT_MULT, 1.50, 1.40, 1.35):
        lh_try = QUOTE_MIN_FONT_SIZE * mult
        if len(wrapped_lines) * lh_try <= usable_h:
            return f_min, wrapped_lines, lh_try, sw_min

    return f_min, wrapped_lines, lh_min, sw_min


def compute_line_x(
    align: str,
    inner_x: float,
    usable_w: float,
    lw: float,
    bbox_left: float,
) -> float:
    """Computes exact X origin so `textbbox` left/center/right matches `inner_x`..`inner_x + usable_w`."""
    mode = (align or "center").lower().strip()
    if mode == "left":
        target_left = inner_x
    elif mode == "right":
        target_left = inner_x + usable_w - lw
    else:
        target_left = inner_x + (usable_w - lw) / 2.0
    return target_left - bbox_left


def draw_centered_text(
    draw: ImageDraw.ImageDraw,
    center_xy: tuple[float, float],
    text: str,
    size: int,
    weight: int = 850,
    fill: tuple[int, int, int] = INK_COLOR,
) -> None:
    """Draw single-line text centered cleanly via textbbox without clipping Kannada matras."""
    clean = normalize_kannada(text)
    f, is_bold = load_font_with_bold(size, weight)
    sw = get_stroke_width(weight, is_bold, size)

    bbox = draw.textbbox((0, 0), clean, font=f, stroke_width=sw)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    x = center_xy[0] - (tw / 2) - bbox[0]
    y = center_xy[1] - (th / 2) - bbox[1]

    draw.text((x, y), clean, font=f, fill=fill, stroke_width=sw, stroke_fill=fill)


# ---------------------------------------------------------------------------
# Vector Ornaments & Image Layers
# ---------------------------------------------------------------------------
def smooth(size: tuple[int, int], fn, scale: int = 4) -> Image.Image:
    w, h = size
    big = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
    fn(ImageDraw.Draw(big), scale)
    return big.resize((w, h), Image.LANCZOS)


def comma(dr: ImageDraw.ImageDraw, S: int, cx: float, cy: float) -> None:
    r = 31
    dr.ellipse(((cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S), fill=BLK)
    pts = []
    for t in range(21):
        u = t / 20
        x = (1 - u) ** 2 * (cx + r) + 2 * (1 - u) * u * (cx + 26) + u ** 2 * (cx - 30)
        y = (1 - u) ** 2 * (cy + 4) + 2 * (1 - u) * u * (cy + 50) + u ** 2 * (cy + 68)
        pts.append((x * S, y * S))
    for t in range(21):
        u = t / 20
        x = (1 - u) ** 2 * (cx - 30) + 2 * (1 - u) * u * (cx - 8) + u ** 2 * (cx - r)
        y = (1 - u) ** 2 * (cy + 68) + 2 * (1 - u) * u * (cy + 28) + u ** 2 * (cy + 4)
        pts.append((x * S, y * S))
    dr.polygon(pts, fill=BLK)


def quote_marks(img: Image.Image) -> None:
    lay = smooth((200, 130), lambda dr, S: (comma(dr, S, 60, 40), comma(dr, S, 138, 40)))
    img.paste(lay, (831, 235 + OY), lay)
    op = lay.rotate(180)
    img.paste(op, (49, 880 + OY), op)


def compass(img: Image.Image, cx: int, cy: int) -> None:
    def fn(dr: ImageDraw.ImageDraw, S: int) -> None:
        c = 55
        dr.ellipse(((c - 37) * S, (c - 37) * S, (c + 37) * S, (c + 37) * S), outline=NAVY, width=3 * S)
        dr.ellipse(((c - 31) * S, (c - 31) * S, (c + 31) * S, (c + 31) * S), outline=NAVY, width=2 * S)
        pts = []
        for i in range(16):
            ang = math.radians(i * 22.5 - 90)
            rad = 29 if i % 4 == 0 else (17 if i % 4 == 2 else 6)
            pts.append(((c + rad * math.cos(ang)) * S, (c + rad * math.sin(ang)) * S))
        dr.polygon(pts, fill=NAVY)
        dr.ellipse(((c - 4) * S, (c - 4) * S, (c + 4) * S, (c + 4) * S), fill=YEL)

    lay = smooth((110, 110), fn)
    img.paste(lay, (cx - 55, cy - 55), lay)


@st.cache_resource
def art_layer() -> Image.Image:
    g = ImageOps.grayscale(Image.open(ART))
    g = ImageOps.autocontrast(g, cutoff=1)
    g = g.point(lambda v: 255 if v > 215 else int(255 * (v / 215) ** 1.3))
    ink = ImageOps.invert(g)
    box = ink.point(lambda v: 255 if v > 40 else 0).getbbox()
    if box:
        ink = ink.crop(box)
    ratio = ART_HEIGHT / ink.height
    ink = ink.resize((int(ink.width * ratio), ART_HEIGHT), Image.LANCZOS)
    ink = ink.filter(ImageFilter.UnsharpMask(radius=1.2, percent=140, threshold=2))
    ink = ink.point(lambda v: min(255, int(v * 1.25 * ART_OPACITY)))
    layer = Image.new("RGBA", ink.size, (*INK_COLOR, 0))
    layer.putalpha(ink)
    return layer


@st.cache_resource
def watermark_layer() -> Image.Image:
    wm = Image.open(WATERMARK).convert("RGBA")
    box = wm.getchannel("A").point(lambda v: 255 if v > 10 else 0).getbbox()
    if box:
        wm = wm.crop(box)
    ratio = WM_HEIGHT / wm.height
    wm = wm.resize((int(wm.width * ratio), WM_HEIGHT), Image.LANCZOS)
    r, g, b, a = wm.split()
    a = a.point(lambda v: int(v * WM_OPACITY))
    return Image.merge("RGBA", (r, g, b, a))


# ---------------------------------------------------------------------------
# Main Card Composition
# ---------------------------------------------------------------------------
def make_image(quote: str) -> Image.Image:
    img = Image.new("RGB", (W, H), BG)

    if ART.exists():
        a = art_layer()
        img.paste(a, (ART_CENTER[0] - a.width // 2, ART_CENTER[1] - a.height // 2), a)

    if WATERMARK.exists():
        wm = watermark_layer()
        img.paste(wm, (WM_CENTER[0] - wm.width // 2, WM_CENTER[1] - wm.height // 2), wm)

    d = ImageDraw.Draw(img)

    # Header, Author & Footer with bold weight & deep black ink
    draw_centered_text(d, (CENTER_X, 148 + OY), TITLE, size=68, weight=TITLE_WEIGHT, fill=INK_COLOR)
    draw_centered_text(d, (CENTER_X, AUTHOR_Y), AUTHOR, size=50, weight=META_WEIGHT, fill=INK_COLOR)
    draw_centered_text(d, (CENTER_X, FOOTER_Y), FOOTER, size=44, weight=META_WEIGHT, fill=INK_COLOR)

    # Decorative Border Bars
    for x0, y0, x1, y1 in [
        (138, 222, 802, 245),
        (138, 222, 160, 882),
        (920, 368, 942, 945),
        (278, 1005, 820, 1027),
        (844, 1005, 942, 1027),
        (920, 968, 942, 1027),
    ]:
        d.rectangle((x0, y0 + OY, x1, y1 + OY), fill=BLK)

    quote_marks(img)
    compass(img, 1008, FOOTER_Y)

    # Render quote with adaptive big/small sizing and safe overflow wrapping
    d = ImageDraw.Draw(img)
    bx, by, bw, bh = QUOTE_BOX
    inner_x = bx + QUOTE_BOX_PAD_X + QUOTE_OFFSET_X
    inner_y = by + QUOTE_BOX_PAD_Y + QUOTE_OFFSET_Y
    usable_w = max(120.0, bw - (2 * QUOTE_BOX_PAD_X))
    usable_h = max(120.0, bh - (2 * QUOTE_BOX_PAD_Y))

    clean_quote = normalize_kannada(quote.strip("\r\n"))

    if clean_quote.strip():
        chosen_font, chosen_lines, chosen_lh, chosen_sw = fit_quote_lines(
            d, clean_quote, usable_w, usable_h
        )

        total_h = len(chosen_lines) * chosen_lh
        y_cursor = inner_y + max(0.0, (usable_h - total_h) / 2.0)

        for ln in chosen_lines:
            if ln:
                bbox = d.textbbox((0, 0), ln, font=chosen_font, stroke_width=chosen_sw)
                lw = bbox[2] - bbox[0]
                lh_actual = bbox[3] - bbox[1]
                x = compute_line_x(QUOTE_ALIGN, inner_x, usable_w, lw, bbox[0])
                y = y_cursor + (chosen_lh - lh_actual) / 2.0 - bbox[1]
                d.text(
                    (x, y),
                    ln,
                    font=chosen_font,
                    fill=INK_COLOR,
                    stroke_width=chosen_sw,
                    stroke_fill=INK_COLOR,
                )
            y_cursor += chosen_lh

    return img


# ---------------------------------------------------------------------------
# Streamlit UI (Mobile-Optimized)
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="ನಿತ್ಯ ಸತ್ಯ",
    page_icon="🟡",
    layout="centered",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
<style>
#MainMenu, footer, header [data-testid="stToolbar"] {visibility:hidden;}
[data-testid="stHeader"] {display:none;}
.block-container {padding:0.6rem 0.8rem 2rem 0.8rem; max-width:640px;}
textarea {font-size:20px !important; line-height:1.5 !important;}
.stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] > button {
  width:100%; padding:0.8rem 1rem; font-size:18px; font-weight:700; border-radius:10px;
}
[data-testid="stFormSubmitButton"] > button {background:#e6bd00; color:#111; border:0;}
.stDownloadButton > button {background:#111; color:#fff; border:0;}
.stLinkButton > a {
  width:100%; padding:0.8rem 1rem; font-size:18px; font-weight:700; border-radius:10px;
  background:#25D366; color:#111 !important; border:0; text-align:center;
}
img {border-radius:10px;}
</style>
""",
    unsafe_allow_html=True,
)

st.markdown("### 🟡 ನಿತ್ಯ ಸತ್ಯ")

if not has_raqm():
    st.warning(
        "⚠️ Kannada text shaping (`libraqm`) is not active in this environment. "
        "Add `libraqm0`, `libharfbuzz0b`, and `libfribidi0` to `packages.txt` and reboot the app."
    )

if "quote" not in st.session_state:
    st.session_state.quote = ""

with st.form("f", clear_on_submit=False):
    text = st.text_area(
        "ಇಂದಿನ ಸುವಿಚಾರ",
        value=st.session_state.quote,
        height=170,
        placeholder="ಇಲ್ಲಿ ಬರೆಯಿರಿ…",
        label_visibility="collapsed",
    )
    ok = st.form_submit_button("✔ Make image")

if ok:
    st.session_state.quote = text

img = make_image(st.session_state.quote)
st.image(img)

buf = io.BytesIO()
img.save(buf, format="PNG")
png = buf.getvalue()
fname = f"nitya-satya-{datetime.date.today()}.png"

st.download_button("⬇ Download image", png, file_name=fname, mime="image/png")


def share_button(png_bytes: bytes, filename: str) -> None:
    b64 = base64.b64encode(png_bytes).decode()
    html = f"""
<style>
  body{{margin:0;font-family:sans-serif}}
  button{{width:100%;padding:0.8rem 1rem;font-size:18px;font-weight:700;border:0;
         border-radius:10px;background:#e6bd00;color:#111;cursor:pointer}}
  #m{{font-size:13px;color:#555;margin-top:6px;text-align:center}}
</style>
<button id="b">📤 Share image</button><div id="m"></div>
<script>
const b64="{b64}", name="{filename}";
document.getElementById("b").onclick = async () => {{
  const m = document.getElementById("m");
  try {{
    const bin = atob(b64), arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const file = new File([arr], name, {{type: "image/png"}});
    if (navigator.canShare && navigator.canShare({{files: [file]}})) {{
      await navigator.share({{files: [file], title: "ನಿತ್ಯ ಸತ್ಯ"}});
    }} else {{
      m.textContent = "Sharing is not supported here. Use Download, then share from your gallery.";
    }}
  }} catch (e) {{
    if (e.name !== "AbortError") m.textContent = "Could not open share. Use Download instead.";
  }}
}};
</script>"""
    if hasattr(st, "iframe"):
        st.iframe(html, height=90)
    else:
        components.html(html, height=90)


share_button(png, fname)

if st.session_state.quote.strip():
    wa = "https://wa.me/?text=" + urlquote(f"{TITLE}\n\n{st.session_state.quote.strip()}\n\n{FOOTER}")
    st.link_button("💬 Share text on WhatsApp", wa, use_container_width=True)

st.caption("Phone: Share image opens WhatsApp, Instagram and more. If it doesn't, long-press the image above → Save to Photos.")
