import base64
import datetime
import io
import math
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
# Quote Alignment, Line Balance & Spacing Controls (Adjust here to fine-tune)
# ---------------------------------------------------------------------------
QUOTE_BOX = (220, 345 + OY, 640, 560)  # (x, y, width, height) inside frame
QUOTE_BOX_PAD_X = 16                   # Left/right inner breathing room inside QUOTE_BOX
QUOTE_BOX_PAD_Y = 14                   # Top/bottom inner breathing room inside QUOTE_BOX
QUOTE_OFFSET_X = 0                     # Fine horizontal shift in px (- is left, + is right)
QUOTE_OFFSET_Y = -6                    # Fine vertical shift in px (- is up, + is down)
QUOTE_MAX_FONT_SIZE = 92               # Starting font size before auto-fitting
QUOTE_MIN_FONT_SIZE = 22               # Minimum font size before auto-fitting
QUOTE_LINE_HEIGHT_MULT = 1.66          # Vertical spacing multiplier for Kannada matras
BALANCE_LINES = True                   # Balance line widths instead of lopsided greedy breaks
PREVENT_SINGLE_WORD_ORPHANS = True     # Avoid leaving 1 word alone on a wrapped line
MIN_LAST_LINE_WORDS = 2                # Target minimum words on a wrapped trailing line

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
# Text Measurement, Balancing & Wrapping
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


def _greedy_wrap_words(
    draw: ImageDraw.ImageDraw,
    words: list[str],
    f: ImageFont.FreeTypeFont,
    max_w: float,
    stroke_w: int,
) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if measure_text_width(draw, candidate, f, stroke_w) <= max_w or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _rebalance_orphans(
    draw: ImageDraw.ImageDraw,
    para_lines: list[str],
    f: ImageFont.FreeTypeFont,
    max_w: float,
    stroke_w: int,
) -> list[str]:
    """Pulls a word from the preceding line when a wrapped line has only one word."""
    if not PREVENT_SINGLE_WORD_ORPHANS or len(para_lines) < 2:
        return para_lines

    lines = list(para_lines)
    for idx in range(1, len(lines)):
        curr_words = lines[idx].split()
        prev_words = lines[idx - 1].split()
        if len(curr_words) == 1 and len(prev_words) >= MIN_LAST_LINE_WORDS + 1:
            candidate_prev = " ".join(prev_words[:-1])
            candidate_curr = f"{prev_words[-1]} {lines[idx]}".strip()
            if (
                measure_text_width(draw, candidate_prev, f, stroke_w) <= max_w
                and measure_text_width(draw, candidate_curr, f, stroke_w) <= max_w
            ):
                lines[idx - 1] = candidate_prev
                lines[idx] = candidate_curr
    return lines


def _balance_paragraph_lines(
    draw: ImageDraw.ImageDraw,
    words: list[str],
    f: ImageFont.FreeTypeFont,
    max_w: float,
    stroke_w: int,
) -> list[str]:
    """
    Balances wrapped lines for a single paragraph/line so adjacent lines have
    more even visual widths and fewer awkward single-word or lopsided splits.
    """
    greedy = _rebalance_orphans(
        draw,
        _greedy_wrap_words(draw, words, f, max_w, stroke_w),
        f,
        max_w,
        stroke_w,
    )
    if not BALANCE_LINES or len(words) <= 2:
        return greedy

    widths = [measure_text_width(draw, w, f, stroke_w) for w in words]
    if any(w > max_w for w in widths):
        return greedy

    target_lines = len(greedy)
    best_lines = greedy
    best_score = float("inf")

    # Search line counts from target_lines up to target_lines + 1 to find even widths
    for k in range(target_lines, min(len(words), target_lines + 1) + 1):
        avg_w = sum(widths) / k
        # Dynamic programming over word indices for k lines
        n = len(words)
        dp = [[float("inf")] * (n + 1) for _ in range(k + 1)]
        parent: list[list[int | None]] = [[None] * (n + 1) for _ in range(k + 1)]
        dp[0][0] = 0.0

        for line_idx in range(1, k + 1):
            for end_idx in range(line_idx, n + 1):
                for start_idx in range(line_idx - 1, end_idx):
                    if dp[line_idx - 1][start_idx] == float("inf"):
                        continue
                    seg_text = " ".join(words[start_idx:end_idx])
                    seg_w = measure_text_width(draw, seg_text, f, stroke_w)
                    if seg_w > max_w:
                        continue

                    diff_penalty = ((seg_w - avg_w) / max(avg_w, 1.0)) ** 2
                    seg_words = end_idx - start_idx
                    orphan_penalty = 0.0
                    if PREVENT_SINGLE_WORD_ORPHANS and seg_words == 1 and n > k:
                        orphan_penalty = 2.5

                    cost = dp[line_idx - 1][start_idx] + diff_penalty + orphan_penalty
                    if cost < dp[line_idx][end_idx]:
                        dp[line_idx][end_idx] = cost
                        parent[line_idx][end_idx] = start_idx

        if dp[k][n] < float("inf"):
            reconstructed: list[str] = []
            curr_end = n
            for line_idx in range(k, 0, -1):
                start = parent[line_idx][curr_end]
                if start is None:
                    reconstructed = []
                    break
                reconstructed.append(" ".join(words[start:curr_end]))
                curr_end = start

            if reconstructed and curr_end == 0:
                reconstructed.reverse()
                reconstructed = _rebalance_orphans(draw, reconstructed, f, max_w, stroke_w)
                # Slight preference for fewer lines if width variance is very close
                score = dp[k][n] + (0.15 * max(0, k - target_lines))
                if score < best_score:
                    best_score = score
                    best_lines = reconstructed

    return best_lines


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    f: ImageFont.FreeTypeFont,
    max_w: float,
    stroke_w: int = 0,
) -> list[str]:
    """Wrap text using bounding-box width measurement and balanced line breaks."""
    all_lines: list[str] = []
    for para in text.split("\n"):
        words = para.split()
        if not words:
            all_lines.append("")
            continue
        all_lines.extend(_balance_paragraph_lines(draw, words, f, max_w, stroke_w))
    return all_lines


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

    # Auto-fitted, balanced, and centered Daily Quote
    d = ImageDraw.Draw(img)
    bx, by, bw, bh = QUOTE_BOX
    inner_x = bx + QUOTE_BOX_PAD_X + QUOTE_OFFSET_X
    inner_y = by + QUOTE_BOX_PAD_Y + QUOTE_OFFSET_Y
    usable_w = max(120.0, bw - (2 * QUOTE_BOX_PAD_X))
    usable_h = max(120.0, bh - (2 * QUOTE_BOX_PAD_Y))
    box_center_x = inner_x + (usable_w / 2.0)

    clean_quote = normalize_kannada(quote.strip())

    if clean_quote:
        chosen_font = None
        chosen_lines: list[str] = []
        chosen_lh = 0.0
        chosen_sw = 0

        for size in range(QUOTE_MAX_FONT_SIZE, QUOTE_MIN_FONT_SIZE - 1, -2):
            f, is_bold = load_font_with_bold(size, QUOTE_WEIGHT)
            sw = get_stroke_width(QUOTE_WEIGHT, is_bold, size)
            lh = size * QUOTE_LINE_HEIGHT_MULT
            lines = wrap_text(d, clean_quote, f, usable_w, stroke_w=sw)

            widest = max((measure_text_width(d, ln, f, sw) for ln in lines), default=0)
            if len(lines) * lh <= usable_h and widest <= usable_w:
                chosen_font = f
                chosen_lines = lines
                chosen_lh = lh
                chosen_sw = sw
                break

        if chosen_font is None:
            chosen_font, is_bold = load_font_with_bold(QUOTE_MIN_FONT_SIZE, QUOTE_WEIGHT)
            chosen_sw = get_stroke_width(QUOTE_WEIGHT, is_bold, QUOTE_MIN_FONT_SIZE)
            chosen_lh = QUOTE_MIN_FONT_SIZE * QUOTE_LINE_HEIGHT_MULT
            chosen_lines = wrap_text(d, clean_quote, chosen_font, usable_w, stroke_w=chosen_sw)

        total_h = len(chosen_lines) * chosen_lh
        y_cursor = inner_y + max(0.0, (usable_h - total_h) / 2.0)

        for ln in chosen_lines:
            if ln:
                bbox = d.textbbox((0, 0), ln, font=chosen_font, stroke_width=chosen_sw)
                lw = bbox[2] - bbox[0]
                lh_actual = bbox[3] - bbox[1]
                x = box_center_x - (lw / 2.0) - bbox[0]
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
