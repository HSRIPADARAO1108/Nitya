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
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat, features

# ---------------------------------------------------------------------------
# Paths & canvas
# ---------------------------------------------------------------------------
HERE = Path(__file__).parent
FONT_FILE = HERE / "NotoSansKannada.ttf"      # variable font: Weight 100-900
ART = HERE / "shrine.jpeg"


def find_watermark():
    """Uses watermark.png if present, otherwise any file named watermark*.png/jpg/jpeg/webp
    (so "watermark (1).png" or "watermark__1_.png" also works)."""
    exact = HERE / "watermark.png"
    if exact.exists():
        return exact
    for pat in ("watermark*.png", "watermark*.jpg", "watermark*.jpeg", "watermark*.webp"):
        found = sorted(HERE.glob(pat))
        if found:
            return found[0]
    return None


WATERMARK = find_watermark()

OY = 235
W, H = 1080, 1227 + OY
BG = (255, 246, 20)
YEL, NAVY = BG, (29, 42, 68)

# ---------------------------------------------------------------------------
# Text look  (tune here)
# ---------------------------------------------------------------------------
INK_COLOR = (0, 0, 0)
BLK = INK_COLOR
# Real variable-font weights (100..900). No fake stroke any more, so letters stay open and sharp.
TITLE_WEIGHT = 800
QUOTE_WEIGHT = 700
META_WEIGHT = 700

# ---------------------------------------------------------------------------
# Quote area  (tune here)
# ---------------------------------------------------------------------------
# (x, y, width, height) - sits inside the black frame, clear of both quote-mark icons.
QUOTE_BOX = (190, 600, 700, 520)
QUOTE_ALIGN = "center"        # "center", "left" or "right"
QUOTE_MAX_SIZE = 96           # size used for very short quotes
QUOTE_MIN_SIZE = 30           # smallest size before we stop shrinking
LINE_HEIGHT_MULT = 1.55       # room for Kannada vowel signs / ottaksharas
PARA_GAP_MULT = 0.45          # extra gap between paragraphs

# ---------------------------------------------------------------------------
# Fixed template copy & layout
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
WM_OPACITY = 0.16             # watermark strength (lower = fainter, text clearer)


# ---------------------------------------------------------------------------
# Pasted-text cleaning  (fixes "wrong words" after copy-paste)
# ---------------------------------------------------------------------------
# Invisible characters that confuse the text shaper. ZWJ/ZWNJ (200C/200D) are kept on
# purpose because Kannada uses them legitimately inside words.
_INVISIBLE = dict.fromkeys(
    map(ord, "\u200b\u2060\ufeff\u00ad\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufffc"),
    None,
)
_SPACES = dict.fromkeys(map(ord, "\u00a0\u2002\u2003\u2009\u202f\u3000\u1680\u2007\u2008\u200a"), " ")


def clean_text(text: str) -> tuple[str, int]:
    """Returns (clean_text, number_of_junk_characters_removed)."""
    t = unicodedata.normalize("NFC", text)
    t = t.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n")
    t = t.translate(_SPACES).translate(_INVISIBLE)
    # a ZWJ/ZWNJ sitting next to a space or at a line edge is always copy-paste junk
    t = re.sub(r"[\u200c\u200d]+(?=[ \n]|$)", "", t)
    t = re.sub(r"(?:(?<=[ \n])|^)[\u200c\u200d]+", "", t)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in t.split("\n")]
    t = "\n".join(lines).strip("\n")
    t = re.sub(r"\n{3,}", "\n\n", t)
    junk = sum(1 for ch in text if ch in "\u200b\u2060\ufeff\u00ad\u200e\u200f\ufffc")
    return t, junk


# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------
def has_raqm() -> bool:
    """Kannada needs HarfBuzz/Raqm shaping; without it conjuncts and vowel signs break."""
    return bool(features.check("raqm"))


@st.cache_resource
def load_font(size: int, weight: int) -> ImageFont.FreeTypeFont:
    engine = ImageFont.Layout.RAQM if has_raqm() else ImageFont.Layout.BASIC
    f = ImageFont.truetype(str(FONT_FILE), int(size), layout_engine=engine)
    try:
        coords = []
        for ax in f.get_variation_axes():
            # Pillow returns the axis name as BYTES (b"Weight"), so decode it first.
            name = ax.get("name", b"")
            name = name.decode("utf-8", "ignore") if isinstance(name, bytes) else str(name)
            if name.lower().startswith("weight"):
                coords.append(max(ax["minimum"], min(ax["maximum"], weight)))
            else:
                coords.append(ax["default"])
        f.set_variation_by_axes(coords)
    except Exception:
        pass
    return f


# ---------------------------------------------------------------------------
# Wrapping & auto-fit
# ---------------------------------------------------------------------------
def text_w(f: ImageFont.FreeTypeFont, s: str) -> float:
    return f.getlength(s) if s else 0.0


def break_long_word(f, word: str, max_w: float) -> list[str]:
    """Last resort for a single word wider than the box: split between aksharas, never inside one."""
    parts, cur = [], ""
    clusters = re.findall(r"[^\u0cbe-\u0ccd\u200c\u200d\u0c82\u0c83][\u0cbe-\u0ccd\u200c\u200d\u0c82\u0c83]*|.", word, flags=re.S)
    for c in clusters:
        if cur and text_w(f, cur + c) > max_w:
            parts.append(cur)
            cur = c
        else:
            cur += c
    if cur:
        parts.append(cur)
    return parts or [word]


def greedy_wrap(f, para: str, max_w: float) -> list[str]:
    lines, cur = [], ""
    for w in para.split(" "):
        if not w:
            continue
        cand = w if not cur else f"{cur} {w}"
        if text_w(f, cand) <= max_w:
            cur = cand
            continue
        if cur:
            lines.append(cur)
            cur = ""
        if text_w(f, w) <= max_w:
            cur = w
        else:
            pieces = break_long_word(f, w, max_w)
            lines.extend(pieces[:-1])
            cur = pieces[-1]
    if cur:
        lines.append(cur)
    return lines or [""]


def balanced_wrap(f, para: str, max_w: float) -> list[str]:
    """Same number of lines as greedy wrapping, but evenly filled (no tiny orphan last line)."""
    base = greedy_wrap(f, para, max_w)
    n = len(base)
    if n < 2:
        return base
    lo, hi = max_w * 0.45, max_w
    best = base
    for _ in range(14):
        mid = (lo + hi) / 2
        trial = greedy_wrap(f, para, mid)
        if len(trial) <= n:
            best, hi = trial, mid
        else:
            lo = mid
    return best


def layout(text: str, size: int, max_w: float, keep_breaks: bool):
    """Returns (font, rows, line_height). rows = [(line_text, paragraph_gap_before), ...]."""
    f = load_font(size, QUOTE_WEIGHT)
    rows = []
    first = True
    pending_gap = False
    for p in text.split("\n"):
        if not p.strip():
            pending_gap = True
            continue
        lines = greedy_wrap(f, p, max_w) if keep_breaks else balanced_wrap(f, p, max_w)
        for i, ln in enumerate(lines):
            rows.append((ln, pending_gap and i == 0 and not first))
        pending_gap = False
        first = False
    return f, rows, size * LINE_HEIGHT_MULT


def total_height(rows, lh: float) -> float:
    gaps = sum(1 for _, g in rows if g)
    return len(rows) * lh + gaps * lh * PARA_GAP_MULT


def fit_quote(text: str, box_w: float, box_h: float, keep_breaks: bool):
    """Largest font size (QUOTE_MAX_SIZE ... QUOTE_MIN_SIZE) whose wrapped text fits the box."""
    for size in range(QUOTE_MAX_SIZE, QUOTE_MIN_SIZE - 1, -2):
        f, rows, lh = layout(text, size, box_w, keep_breaks)
        widest = max((text_w(f, r[0]) for r in rows), default=0)
        if widest <= box_w and total_height(rows, lh) <= box_h:
            return f, rows, lh
    f, rows, lh = layout(text, QUOTE_MIN_SIZE, box_w, keep_breaks)
    need = total_height(rows, lh)
    if need > box_h:  # extremely long: tighten spacing rather than overflow the frame
        lh = max(QUOTE_MIN_SIZE * 1.25, lh * box_h / need)
    return f, rows, lh


def draw_line(d, f, text, x_left, x_right, baseline, align, fill=INK_COLOR):
    if align == "left":
        d.text((x_left, baseline), text, font=f, fill=fill, anchor="ls")
    elif align == "right":
        d.text((x_right, baseline), text, font=f, fill=fill, anchor="rs")
    else:
        d.text(((x_left + x_right) / 2, baseline), text, font=f, fill=fill, anchor="ms")


def draw_centered_text(d, center_xy, text, size, weight, fill=INK_COLOR):
    f = load_font(size, weight)
    asc, desc = f.getmetrics()
    baseline = center_xy[1] + (asc - desc) / 2
    d.text((center_xy[0], baseline), unicodedata.normalize("NFC", text), font=f, fill=fill, anchor="ms")


# ---------------------------------------------------------------------------
# Ornaments & image layers
# ---------------------------------------------------------------------------
def smooth(size, fn, scale=4):
    w, h = size
    big = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
    fn(ImageDraw.Draw(big), scale)
    return big.resize((w, h), Image.LANCZOS)


def comma(dr, S, cx, cy):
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


def quote_marks(img):
    lay = smooth((200, 130), lambda dr, S: (comma(dr, S, 60, 40), comma(dr, S, 138, 40)))
    img.paste(lay, (831, 235 + OY), lay)
    op = lay.rotate(180)
    img.paste(op, (49, 880 + OY), op)


def compass(img, cx, cy):
    def fn(dr, S):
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
def art_layer():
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
def watermark_layer():
    """Loads the logo. A logo on a white background is made transparent automatically and
    keeps its own colour (blue)."""
    src = Image.open(WATERMARK).convert("RGBA")
    if src.getchannel("A").getextrema()[0] < 250:      # already has real transparency
        wm = src
    else:                                              # white background -> transparent
        r, g, b = src.convert("RGB").split()
        darkest = ImageChops.darker(ImageChops.darker(r, g), b)
        alpha = ImageOps.invert(darkest).point(lambda v: 0 if v < 8 else min(255, int((v - 8) * 1.2)))
        strong = alpha.point(lambda v: 255 if v > 200 else 0)
        ink_rgb = tuple(
            int(ImageStat.Stat(ch, mask=strong).mean[0]) if strong.getbbox() else 0
            for ch in (r, g, b)
        )
        wm = Image.new("RGBA", src.size, (*ink_rgb, 255))
        wm.putalpha(alpha)
    box = wm.getchannel("A").point(lambda v: 255 if v > 10 else 0).getbbox()
    if box:
        wm = wm.crop(box)
    ratio = WM_HEIGHT / wm.height
    wm = wm.resize((int(wm.width * ratio), WM_HEIGHT), Image.LANCZOS)
    r, g, b, a = wm.split()
    a = a.point(lambda v: int(v * WM_OPACITY))
    return Image.merge("RGBA", (r, g, b, a))


# ---------------------------------------------------------------------------
# Card composition
# ---------------------------------------------------------------------------
def make_image(quote: str, keep_breaks: bool = False) -> Image.Image:
    img = Image.new("RGB", (W, H), BG)

    if ART.exists():
        a = art_layer()
        img.paste(a, (ART_CENTER[0] - a.width // 2, ART_CENTER[1] - a.height // 2), a)
    if WATERMARK is not None:
        wm = watermark_layer()
        img.paste(wm, (WM_CENTER[0] - wm.width // 2, WM_CENTER[1] - wm.height // 2), wm)

    d = ImageDraw.Draw(img)
    draw_centered_text(d, (CENTER_X, 148 + OY), TITLE, 68, TITLE_WEIGHT)
    draw_centered_text(d, (CENTER_X, AUTHOR_Y), AUTHOR, 50, META_WEIGHT)
    draw_centered_text(d, (CENTER_X, FOOTER_Y), FOOTER, 44, META_WEIGHT)

    for x0, y0, x1, y1 in [
        (138, 222, 802, 245), (138, 222, 160, 882), (920, 368, 942, 945),
        (278, 1005, 820, 1027), (844, 1005, 942, 1027), (920, 968, 942, 1027),
    ]:
        d.rectangle((x0, y0 + OY, x1, y1 + OY), fill=BLK)

    quote_marks(img)
    compass(img, 1008, FOOTER_Y)

    d = ImageDraw.Draw(img)
    bx, by, bw, bh = QUOTE_BOX
    text, _ = clean_text(quote)
    if text.strip():
        f, rows, lh = fit_quote(text, bw, bh, keep_breaks)
        asc, desc = f.getmetrics()
        y = by + max(0.0, (bh - total_height(rows, lh)) / 2.0)   # vertically centred in the frame
        for line, gap_before in rows:
            if gap_before:
                y += lh * PARA_GAP_MULT
            baseline = y + (lh - (asc + desc)) / 2.0 + asc
            if line:
                draw_line(d, f, line, bx, bx + bw, baseline, QUOTE_ALIGN)
            y += lh
    return img


# ---------------------------------------------------------------------------
# Streamlit UI (mobile-friendly)
# ---------------------------------------------------------------------------
st.set_page_config(page_title="ನಿತ್ಯ ಸತ್ಯ", page_icon="🟡", layout="centered", initial_sidebar_state="collapsed")

st.markdown(
    """
<style>
#MainMenu, footer, header [data-testid="stToolbar"] {visibility:hidden;}
[data-testid="stHeader"] {display:none;}
.block-container {padding:0.6rem 0.8rem 2rem 0.8rem; max-width:640px;}
textarea {font-size:20px !important; line-height:1.6 !important;}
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
        "⚠️ Kannada text shaping (`libraqm`) is not active here, so letters will look broken. "
        "Make sure `packages.txt` has libraqm0, libharfbuzz0b, libfribidi0 and reboot the app."
    )

if "quote" not in st.session_state:
    st.session_state.quote = ""
    st.session_state.removed = 0

with st.form("f", clear_on_submit=False):
    text = st.text_area(
        "ಇಂದಿನ ಸುವಿಚಾರ",
        value=st.session_state.quote,
        height=190,
        placeholder="ಇಲ್ಲಿ ಪೇಸ್ಟ್ ಮಾಡಿ ಅಥವಾ ಬರೆಯಿರಿ…",
        label_visibility="collapsed",
    )
    keep_breaks = st.toggle(
        "ನನ್ನ ಸಾಲುಗಳನ್ನೇ ಬಳಸಿ (Keep my own line breaks)",
        value=False,
        help="Off = lines are wrapped and balanced automatically. "
             "On = every Enter you typed stays a new line.",
    )
    ok = st.form_submit_button("✔ Make image")

if ok:
    cleaned, removed = clean_text(text)
    st.session_state.quote = cleaned
    st.session_state.removed = removed

if st.session_state.get("removed"):
    st.caption(f"🧹 Removed {st.session_state.removed} hidden characters from the pasted text.")

img = make_image(st.session_state.quote, keep_breaks)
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
    components.html(html, height=90)


share_button(png, fname)

if st.session_state.quote.strip():
    wa = "https://wa.me/?text=" + urlquote(f"{TITLE}\n\n{st.session_state.quote.strip()}\n\n{FOOTER}")
    st.link_button("💬 Share text on WhatsApp", wa, use_container_width=True)

st.caption("Phone: Share image opens WhatsApp, Instagram and more. If it doesn't, long-press the image → Save to Photos.")
