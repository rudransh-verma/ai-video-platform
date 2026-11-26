"""Subtitle style: one dict that drives both the burned-in ASS captions and the live preview on the
Settings page, so what you see there is what the final video gets."""
import re

FONTS = ["DejaVu Sans", "Noto Sans", "Noto Serif", "Noto Sans Devanagari", "DejaVu Serif"]

# Sizes are in pixels of the 1080x1920 frame.
DEFAULTS = {
    "enabled": True,  # off = no text burned into the video at all
    "font": "DejaVu Sans",
    "size": 82,
    "bold": True,
    "uppercase": True,
    "words_per_line": 3,
    "text_color": "#FFFFFF",
    "highlight": True,
    "highlight_color": "#FFE500",
    "outline_color": "#000000",
    "outline": 6,
    "shadow": 2,
    "shadow_color": "#000000",
    "shadow_opacity": 0.6,
    "box": False,
    "box_color": "#000000",
    "box_opacity": 0.6,
    "box_padding": 18,
    "position": 27,  # % of the height from the bottom edge to the bottom of the text
    "side_margin": 80,
}

# name: (kind, min, max)
FIELDS = {
    "enabled": ("bool", None, None), "font": ("font", None, None), "size": ("int", 30, 180), "bold": ("bool", None, None),
    "uppercase": ("bool", None, None), "words_per_line": ("int", 1, 8), "text_color": ("color", None, None),
    "highlight": ("bool", None, None), "highlight_color": ("color", None, None),
    "outline_color": ("color", None, None), "outline": ("int", 0, 20), "shadow": ("int", 0, 20),
    "shadow_color": ("color", None, None), "shadow_opacity": ("float", 0, 1), "box": ("bool", None, None),
    "box_color": ("color", None, None), "box_opacity": ("float", 0, 1), "box_padding": ("int", 0, 60),
    "position": ("int", 3, 92), "side_margin": ("int", 0, 300),
}

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def clean(data: dict | None) -> dict:
    """Defaults merged with whatever valid values `data` has (bad values are ignored, numbers clamped)."""
    out = dict(DEFAULTS)
    for name, (kind, low, high) in FIELDS.items():
        if not data or name not in data:
            continue
        value = data[name]
        try:
            if kind == "bool":
                value = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "on", "yes")
            elif kind == "int":
                value = max(low, min(high, int(float(value))))
            elif kind == "float":
                value = max(low, min(high, float(value)))
            elif kind == "color":
                value = str(value).strip()
                if not _HEX.match(value):
                    continue
                value = value.upper()
            elif kind == "font":
                if value not in FONTS:
                    continue
        except (TypeError, ValueError):
            continue
        out[name] = value
    return out


def from_form(post) -> dict:
    """Read a style from submitted form fields (unticked checkboxes are absent, so they mean False)."""
    data = {name: post.get(name) for name in FIELDS if post.get(name) is not None}
    for name, (kind, _, _) in FIELDS.items():
        if kind == "bool":
            data[name] = post.get(name) in ("on", "true", "1", "True")
    return clean(data)


def ass_color(hex_color: str, opacity: float = 1.0) -> str:
    r, g, b = hex_color[1:3], hex_color[3:5], hex_color[5:7]
    alpha = round(255 * (1 - max(0.0, min(1.0, opacity))))
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def ass_style_lines(style: dict, width: int = 1080, height: int = 1920) -> list[str]:
    """The Caption style, plus a CaptionBox style when the box is on. The box is drawn by its own layer
    (with invisible text) so a highlighted word doesn't split it into separate boxes."""
    s = clean(style)
    margin_v = round(height * s["position"] / 100)
    text = ass_color(s["text_color"])
    shadow = ass_color(s["shadow_color"], s["shadow_opacity"])
    tail = f"2,{s['side_margin']},{s['side_margin']},{margin_v},1"
    bold = -1 if s["bold"] else 0
    if not s["box"]:
        return [f"Style: Caption,{s['font']},{s['size']},{text},{text},{ass_color(s['outline_color'])},{shadow},"
                f"{bold},0,0,0,100,100,0,0,1,{s['outline']},{s['shadow']},{tail}"]
    box = ass_color(s["box_color"], s["box_opacity"])
    return [
        f"Style: CaptionBox,{s['font']},{s['size']},&HFF000000,&HFF000000,{box},{shadow},"
        f"{bold},0,0,0,100,100,0,0,3,{s['box_padding']},{s['shadow']},{tail}",
        f"Style: Caption,{s['font']},{s['size']},{text},{text},&HFF000000,&HFF000000,"
        f"{bold},0,0,0,100,100,0,0,1,0,0,{tail}",
    ]


def ass_style_line(style: dict, width: int = 1080, height: int = 1920) -> str:
    return "\n".join(ass_style_lines(style, width, height))


def group_words(words: list, per_line: int) -> list[list]:
    return [words[i:i + per_line] for i in range(0, len(words), max(1, per_line))]


def _escape(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def dialogue_events(words: list, style: dict) -> list[tuple[float, float, str, str]]:
    """[(start, end, style_name, ass_text)]. words: [(start, end, word)].
    With highlight on, each group is shown once per word, with the spoken word coloured.
    With the box on, each group also gets one CaptionBox event underneath."""
    s = clean(style)
    hl = ass_color(s["highlight_color"])
    events = []
    for group in group_words(words, s["words_per_line"]):
        texts = [_escape(w[2].upper() if s["uppercase"] else w[2]) for w in group]
        g_start, g_end = group[0][0], group[-1][1]
        if s["box"]:
            events.append((g_start, g_end, "CaptionBox", " ".join(texts)))
        if not s["highlight"]:
            events.append((g_start, g_end, "Caption", " ".join(texts)))
            continue
        for i, w in enumerate(group):
            start = g_start if i == 0 else w[0]
            end = group[i + 1][0] if i + 1 < len(group) else g_end
            if end <= start:
                continue
            shown = " ".join(f"{{\\c{hl}}}{t}{{\\r}}" if j == i else t for j, t in enumerate(texts))
            events.append((start, end, "Caption", shown))
    return events


SAMPLES = {
    "english": "This is how your captions will look on every video",
    "hinglish": "Bhai ye fridge phir se band ho gaya kya",
    "devanagari": "भाई ये फ्रिज फिर से बंद हो गया क्या",
}


def sample_words(text: str, seconds_per_word: float = 0.35) -> list:
    return [(i * seconds_per_word, (i + 1) * seconds_per_word, w) for i, w in enumerate(text.split())]
