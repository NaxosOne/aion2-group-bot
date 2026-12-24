"""Draws the Manage queue panel as a picture: the seat chart.

One column per role with a pill for every seat, then the waitlist in calling
order. Pure drawing, no Discord dependency. Pillow is imported inside the
functions, so the bot starts without it and callers fall back to the text
card (see `views._queue_panel`).

Performance design:
  * Drawn directly at 1x display resolution (900 x H) rather than downsampling
    a 2.5 MP 2x canvas with Lanczos on every click.
  * Every curved vector primitive (rounded pills, rose selection ring, dotted
    open pills, avatar circles, hearts, role icons) is pre-rendered ONCE at 2x
    supersampling and BOX-downsampled into an `lru_cache` RGBA stamp, giving
    identical smooth anti-aliased edges with zero per-frame resize cost.
  * FreeType text renders natively anti-aliased at 1x; lossless 24-bit RGB PNG
    uses `compress_level=1` (~6x faster and smaller than `optimize=True` on
    2x-Lanczos output).
  * Rendered PNG bytes are LRU-cached by chart state so repeated clicks that
    do not alter the chart ("Change role", "Back", switching back to an
    already-viewed selection) return in ~0 ms.
"""

from __future__ import annotations

import functools
import io
import math
import unicodedata
from collections import OrderedDict
from pathlib import Path

from ..logic import ROLES, assign, role_slots, signup_priority

ICONS = Path(__file__).resolve().parent.parent.parent / "assets" / "emoji"

WIDTH = 900
SCALE = 2
PAD = 32
GAP = 12
PILL_H = 68
# Type sizes. Discord shows the picture at well under half its width (about
# 400 px in an embed, less on a phone), so these are large on purpose: a name
# drawn at 30 reads at roughly 13 px there.
T_TITLE, T_HEAD, T_NAME, T_NOTE, T_OPEN, T_INITIALS = 42, 32, 30, 26, 26, 24
# The waitlist and a party without role seats use two wide columns, which
# leaves room for the position, the name and the role icon.
WIDE_COLUMNS = 2
# Beyond these the picture stops being readable; callers use the text card.
MAX_PARTY = 24
MAX_WAITLIST = 12

BACKGROUND = "#FBEAF0"
INK = "#4B1528"
INK_SOFT = "#993556"
ROSE = "#D4537E"
ROSE_SOFT = "#ED93B1"
WHITE = "#FFFFFF"
# (circle, initials) pairs for the stand-in avatars.
AVATARS = (
    ("#F4C0D1", "#72243E"),
    ("#9FE1CB", "#085041"),
    ("#CECBF6", "#3C3489"),
    ("#FAC775", "#633806"),
    ("#B5D4F4", "#0C447C"),
    ("#F5C4B3", "#712B13"),
    ("#C0DD97", "#27500A"),
)

_PNG_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_PNG_CACHE_MAX = 64


def can_draw(compo: str, size: int, signups: list) -> bool:
    """Whether this queue fits the picture (a siege does not)."""
    party, _waitlist = assign(compo, size, signups)
    slots = role_slots(compo, size)
    seats = sum(slots.values()) if slots else size
    return max(len(party), seats) <= MAX_PARTY


@functools.lru_cache(maxsize=8)
def _font(size: int):
    """Scaled font (2x) kept for backwards compatibility with callers/tests."""
    from PIL import ImageFont

    return ImageFont.load_default(size=size * SCALE)


@functools.lru_cache(maxsize=16)
def _font_1x(size: int):
    """Display-resolution (1x) FreeType font."""
    from PIL import ImageFont

    return ImageFont.load_default(size=size)


@functools.lru_cache(maxsize=1)
def _missing_glyph_mask():
    mask = _font_1x(26).getmask("\ufffd")
    return mask.size, bytes(mask)


@functools.lru_cache(maxsize=4096)
def _drawable(char: str) -> bool:
    """Whether the font has a real glyph for `char` (not the empty box)."""
    if char == " ":
        return True
    missing_size, missing_bytes = _missing_glyph_mask()
    mask = _font_1x(26).getmask(char)
    return not (mask.size == missing_size and bytes(mask) == missing_bytes)


# Letters with no accent-free decomposition, spelled the usual way instead.
_PLAIN = str.maketrans(
    {"ø": "o", "Ø": "O", "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE"}
    | {"đ": "d", "Đ": "D", "ł": "l", "Ł": "L"}
)


@functools.lru_cache(maxsize=2048)
def _clean(text: str) -> str:
    """`text` reduced to what the font can draw, with tidy spacing."""
    folded = unicodedata.normalize("NFKC", text or "").translate(_PLAIN)
    kept = []
    for char in folded:
        if _drawable(char):
            kept.append(char)
            continue
        base = unicodedata.normalize("NFKD", char)
        kept.extend(c for c in base if not unicodedata.combining(c) and _drawable(c))
    return " ".join("".join(kept).split()).strip(" |-_·")


def _fit(text: str, font, max_width: float) -> str:
    """`text`, shortened with an ellipsis until it fits `max_width`."""
    if font.getlength(text) <= max_width:
        return text
    # Binary search finds the longest prefix + ellipsis in O(log L) font calls.
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.getlength(text[:mid] + "…") <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip(" |-_·") + "…"


def _initials(name: str) -> str:
    letters = [c for c in name if c.isalnum()]
    return (
        (letters[0].upper() + (letters[1].lower() if len(letters) > 1 else ""))
        if letters
        else ""
    )


def _heart_polygon(cx: float, cy: float, size: float) -> list[tuple[float, float]]:
    points = []
    scale = size / 32.0
    for step in range(60):
        t = step / 60 * 2 * math.pi
        x = 16 * math.sin(t) ** 3
        y = (
            13 * math.cos(t)
            - 5 * math.cos(2 * t)
            - 2 * math.cos(3 * t)
            - math.cos(4 * t)
        )
        points.append((cx + x * scale, cy - y * scale))
    return points


@functools.lru_cache(maxsize=16)
def _icon(role: str, size: int):
    from PIL import Image

    icon = Image.open(ICONS / f"{role}.png").convert("RGBA")
    return icon.resize((size, size), Image.LANCZOS)


@functools.lru_cache(maxsize=16)
def _stamp_pill(width: int, height: int, picked: bool):
    """Pre-rendered 2x-supersampled white seat pill (with optional rose ring)."""
    from PIL import Image, ImageDraw

    w2, h2 = width * SCALE, height * SCALE
    im = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, w2 - 1, h2 - 1), radius=h2 / 2, fill=WHITE)
    if picked:
        d.rounded_rectangle(
            (0, 0, w2 - 1, h2 - 1), radius=h2 / 2, outline=ROSE, width=4 * SCALE
        )
    return im.resize((width, height), Image.BOX)


@functools.lru_cache(maxsize=16)
def _stamp_dotted_pill(width: int, height: int, colour: str):
    """Pre-rendered 2x-supersampled dotted outline pill for open seats."""
    from PIL import Image, ImageDraw

    pad = 4
    tw, th = width + pad * 2, height + pad * 2
    im = Image.new("RGBA", (tw * SCALE, th * SCALE), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    x0, y0, x1, y1 = float(pad), float(pad), float(pad + width), float(pad + height)
    r = (y1 - y0) / 2
    straight = (x1 - r) - (x0 + r)
    arc = math.pi * r
    count = round((2 * straight + 2 * arc) / 12)
    for index in range(count):
        dist = index / count * (2 * straight + 2 * arc)
        if dist < straight:
            px, py = x0 + r + dist, y0
        elif dist < straight + arc:
            a = (dist - straight) / r
            px, py = x1 - r + r * math.sin(a), y0 + r - r * math.cos(a)
        elif dist < 2 * straight + arc:
            px, py = x1 - r - (dist - straight - arc), y1
        else:
            a = (dist - 2 * straight - arc) / r
            px, py = x0 + r - r * math.sin(a), y0 + r + r * math.cos(a)
        d.ellipse(
            (
                (px - 2) * SCALE,
                (py - 2) * SCALE,
                (px + 2) * SCALE,
                (py + 2) * SCALE,
            ),
            fill=colour,
        )
    return im.resize((tw, th), Image.BOX), pad


@functools.lru_cache(maxsize=16)
def _stamp_avatar(colour: str, radius: int):
    """Pre-rendered 2x-supersampled avatar circle."""
    from PIL import Image, ImageDraw

    diam = radius * 2 + 2
    im = Image.new("RGBA", (diam * SCALE, diam * SCALE), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((SCALE, SCALE, (diam - 1) * SCALE, (diam - 1) * SCALE), fill=colour)
    return im.resize((diam, diam), Image.BOX)


@functools.lru_cache(maxsize=32)
def _stamp_heart(size: int, fill: str):
    """Pre-rendered 2x-supersampled heart glyph."""
    from PIL import Image, ImageDraw

    box_sz = size + 6
    im = Image.new("RGBA", (box_sz * SCALE, box_sz * SCALE), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    center = box_sz * SCALE / 2.0
    d.polygon(_heart_polygon(center, center, size * SCALE), fill=fill)
    return im.resize((box_sz, box_sz), Image.BOX)


class _Canvas:
    """1x RGB drawing surface backed by 2x-supersampled RGBA stamps."""

    def __init__(self, height: int):
        from PIL import Image, ImageDraw

        self.image = Image.new("RGB", (WIDTH, height), BACKGROUND)
        self.draw = ImageDraw.Draw(self.image)

    def text(self, xy, text, size, fill, anchor="lm", bold=False):
        self.draw.text(
            (xy[0], xy[1]),
            text,
            font=_font_1x(size),
            fill=fill,
            anchor=anchor,
            stroke_width=1 if bold else 0,
            stroke_fill=fill,
        )

    def width(self, text, size) -> float:
        return _font_1x(size).getlength(text)

    def pill(self, box, *, picked: bool = False):
        x0, y0, x1, y1 = box
        w, h = round(x1 - x0), round(y1 - y0)
        stamp = _stamp_pill(w, h, picked)
        self.image.paste(stamp, (round(x0), round(y0)), stamp)

    def dotted_pill(self, box, colour):
        x0, y0, x1, y1 = box
        w, h = round(x1 - x0), round(y1 - y0)
        stamp, pad = _stamp_dotted_pill(w, h, colour)
        self.image.paste(stamp, (round(x0) - pad, round(y0) - pad), stamp)

    def circle(self, cx, cy, r, fill):
        rad = round(r)
        stamp = _stamp_avatar(fill, rad)
        self.image.paste(
            stamp, (round(cx - stamp.width / 2), round(cy - stamp.height / 2)), stamp
        )

    def heart(self, cx, cy, size, fill):
        stamp = _stamp_heart(round(size), fill)
        self.image.paste(
            stamp, (round(cx - stamp.width / 2), round(cy - stamp.height / 2)), stamp
        )

    def icon(self, role, cx, cy, size):
        icon = _icon(role, round(size))
        self.image.paste(icon, (round(cx - size / 2), round(cy - size / 2)), icon)

    def png(self) -> bytes:
        out = io.BytesIO()
        self.image.save(out, format="PNG", compress_level=1)
        return out.getvalue()


def _seat(canvas, box, signup, picked: bool, prefix: str = "", role_icon=None):
    """One taken seat: stand-in avatar, name, and a ring when picked."""
    x0, y0, x1, y1 = box
    canvas.pill(box, picked=picked)
    cy = (y0 + y1) / 2
    name = _clean(signup["display_name"]) or "?"
    circle, ink = AVATARS[signup["user_id"] % len(AVATARS)]
    canvas.circle(x0 + PILL_H / 2, cy, PILL_H / 2 - 6, circle)
    initials = _initials(name)
    if initials:
        canvas.text(
            (x0 + PILL_H / 2, cy), initials, T_INITIALS, ink, anchor="mm", bold=True
        )
    else:
        canvas.heart(x0 + PILL_H / 2, cy + 1, 26, ink)
    right = x1 - 18
    if role_icon:
        canvas.icon(role_icon, x1 - 34, cy, 36)
        right = x1 - 60
    left = x0 + PILL_H + 2
    label = _fit(prefix + name, _font_1x(T_NAME), right - left)
    canvas.text((left, cy), label, T_NAME, INK, bold=picked)


def _open_seat(canvas, box, label: str):
    x0, y0, x1, y1 = box
    canvas.dotted_pill(box, ROSE_SOFT)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    width = canvas.width(label, T_OPEN)
    canvas.heart(cx - width / 2 - 16, cy + 1, 22, ROSE_SOFT)
    canvas.text((cx - width / 2 + 2, cy), label, T_OPEN, INK_SOFT)


def _cache_key(
    title: str,
    compo: str,
    size: int,
    signups: list,
    selected: int | None,
    labels: dict,
) -> tuple:
    return (
        title,
        compo,
        size,
        selected,
        tuple(sorted(labels.items())),
        tuple(
            (s["user_id"], s["role"], s["display_name"], signup_priority(s))
            for s in signups
        ),
    )


def render(
    title: str,
    compo: str,
    size: int,
    signups: list,
    selected: int | None,
    labels: dict,
) -> bytes:
    """The seat chart as PNG bytes."""
    key = _cache_key(title, compo, size, signups, selected, labels)
    cached = _PNG_CACHE.get(key)
    if cached is not None:
        _PNG_CACHE.move_to_end(key)
        return cached

    party, waitlist = assign(compo, size, signups)
    slots = role_slots(compo, size)
    inner = WIDTH - 2 * PAD
    step = PILL_H + 10

    if slots is not None:
        party_rows = max(slots.values())
        seats = sum(slots.values())
    else:
        shown_seats = max(len(party), min(size, MAX_PARTY))
        party_rows = math.ceil(shown_seats / WIDE_COLUMNS)
        seats = size
    shown_wait = waitlist[:MAX_WAITLIST]
    wait_rows = math.ceil(len(shown_wait) / WIDE_COLUMNS)

    header_h = 84
    column_head = 64
    height = PAD + header_h + column_head + party_rows * step + PAD - 10
    if waitlist:
        height += 70 + wait_rows * step + (40 if len(waitlist) > MAX_WAITLIST else 0)
    canvas = _Canvas(int(height))

    # ----- Title -----
    y = PAD + 30
    canvas.heart(PAD + 18, y + 1, 34, ROSE)
    seated = labels["seated"].format(n=len(party), size=seats)
    seated_w = canvas.width(seated, T_NOTE)
    name = _fit(_clean(title) or "…", _font_1x(T_TITLE), inner - 50 - seated_w - 24)
    canvas.text((PAD + 46, y), name, T_TITLE, INK, bold=True)
    canvas.text((WIDTH - PAD, y + 4), seated, T_NOTE, INK_SOFT, anchor="rm")
    top = PAD + header_h

    def box(col: int, row: int, base: float, columns: int = 3):
        width = (inner - (columns - 1) * GAP) / columns
        x0 = PAD + col * (width + GAP)
        y0 = base + row * step
        return (x0, y0, x0 + width, y0 + PILL_H)

    # ----- The party -----
    if slots is not None:
        col_w = (inner - 2 * GAP) / 3
        by_role: dict[str, list] = {role: [] for role in ROLES}
        for s in party:
            by_role[s["role"]].append(s)
        for col, role in enumerate(ROLES):
            members = by_role[role]
            cx = PAD + col * (col_w + GAP) + col_w / 2
            head = f"{labels[role]} {len(members)}/{slots[role]}"
            head_w = canvas.width(head, T_HEAD)
            canvas.icon(role, cx - head_w / 2 - 22, top + 24, 38)
            canvas.text((cx - head_w / 2 + 4, top + 24), head, T_HEAD, INK, bold=True)
            for row in range(slots[role]):
                seat = box(col, row, top + column_head)
                if row < len(members):
                    s = members[row]
                    _seat(canvas, seat, s, s["user_id"] == selected)
                else:
                    _open_seat(canvas, seat, labels["open"])
    else:
        head = f"{labels['party']} {len(party)}/{size}"
        canvas.text((PAD, top + 24), head, T_HEAD, INK, bold=True)
        for index in range(party_rows * WIDE_COLUMNS):
            seat = box(
                index % WIDE_COLUMNS,
                index // WIDE_COLUMNS,
                top + column_head,
                WIDE_COLUMNS,
            )
            if index < len(party):
                s = party[index]
                _seat(canvas, seat, s, s["user_id"] == selected, role_icon=s["role"])
            elif index < min(size, MAX_PARTY):
                _open_seat(canvas, seat, labels["open"])

    # ----- The waitlist -----
    if waitlist:
        base = top + column_head + party_rows * step + 16
        canvas.text(
            (PAD, base + 22),
            f"{labels['waiting']} {len(waitlist)}",
            T_HEAD,
            INK,
            bold=True,
        )
        for index, s in enumerate(shown_wait):
            seat = box(
                index % WIDE_COLUMNS, index // WIDE_COLUMNS, base + 54, WIDE_COLUMNS
            )
            _seat(
                canvas,
                seat,
                s,
                s["user_id"] == selected,
                prefix=f"{index + 1} · ",
                role_icon=s["role"],
            )
        if len(waitlist) > MAX_WAITLIST:
            more = labels["more"].format(n=len(waitlist) - MAX_WAITLIST)
            canvas.text(
                (PAD, base + 54 + wait_rows * step + 14), more, T_NOTE, INK_SOFT
            )

    png_bytes = canvas.png()
    _PNG_CACHE[key] = png_bytes
    if len(_PNG_CACHE) > _PNG_CACHE_MAX:
        _PNG_CACHE.popitem(last=False)
    return png_bytes
