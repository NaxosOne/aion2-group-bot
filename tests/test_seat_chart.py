"""The Manage queue seat chart: the picture itself and how the panel sends it.
Run: pytest
"""

import asyncio
import io

import pytest
from PIL import Image

from bot import i18n, views
from bot.logic import COMPO_OPEN, COMPO_STANDARD, COMPO_SUPPORT
from bot.utils import seatchart
from bot.views import QueueManageView, _queue_reply

LABELS = {
    "tank": "Tank",
    "heal": "Heal",
    "dps": "DPS",
    "party": "Party",
    "waiting": "Waitlist",
    "open": "open",
    "seated": "{n} of {size} seated",
    "more": "+{n} more waiting",
}
ROSE = (212, 83, 126)  # the ring around the picked player
BACKGROUND = (251, 234, 240)


def s(user_id, role, name=None):
    return {
        "user_id": user_id,
        "role": role,
        "display_name": name if name is not None else f"m{user_id}",
        "char_name": None,
    }


TRIO = [s(10, "tank", "Seia"), s(11, "tank", "Wiz"), s(12, "dps", "Sushi")]


def draw(compo=COMPO_STANDARD, size=5, signups=TRIO, selected=None, title="Krao run"):
    png = seatchart.render(title, compo, size, signups, selected, LABELS)
    return Image.open(io.BytesIO(png)).convert("RGB")


def count(image, colour) -> int:
    """Pixels close to `colour`: edges are smoothed, so few match exactly."""
    raw = image.tobytes()
    red, green, blue = colour
    return sum(
        1
        for r, g, b in zip(raw[0::3], raw[1::3], raw[2::3], strict=True)
        if abs(r - red) <= 24 and abs(g - green) <= 24 and abs(b - blue) <= 24
    )


# ----- The picture -----


def test_it_is_a_png_of_the_panel_width():
    png = seatchart.render("Krao run", COMPO_STANDARD, 5, TRIO, None, LABELS)
    assert png.startswith(b"\x89PNG")
    image = Image.open(io.BytesIO(png))
    assert image.width == seatchart.WIDTH
    assert 300 <= image.height <= 800
    assert image.convert("RGB").getpixel((2, 2)) == BACKGROUND


def test_the_picked_player_gets_a_ring():
    plain, picked = draw(), draw(selected=11)
    assert plain.size == picked.size
    assert count(picked, ROSE) > count(plain, ROSE) + 1500


def test_a_waitlist_makes_the_chart_taller():
    without = draw(signups=[s(10, "tank"), s(12, "dps")])
    assert draw().height > without.height  # Wiz waits for the one tank seat


def test_a_bigger_party_has_more_rows():
    pair = [s(10, "tank"), s(12, "dps")]  # nobody waiting in either
    small, big = draw(COMPO_STANDARD, 5, pair), draw(COMPO_SUPPORT, 10, pair)
    assert big.height > small.height


def test_an_open_party_and_a_long_waitlist_both_draw():
    crowd = [s(u, "dps") for u in range(1, 30)]
    image = draw(COMPO_OPEN, 6, crowd)  # 6 seated, 23 waiting: 12 shown + a count
    assert image.width == seatchart.WIDTH and image.height < 1200


@pytest.mark.parametrize(
    "name",
    [
        "",
        "🐰🐰🐰",
        "ᑕᗪ᙭",
        "x" * 300,
        "مرحبا بالعالم",
        "Z̷̢͠a̸͝l̶g̵o̴",
        "**bold** _it_ ||spoiler||",
        "line\nbreak\ttab",
    ],
)
def test_no_name_can_break_the_drawing(name):
    signups = [s(10, "tank", name), s(11, "tank", name), s(12, "dps", name)]
    image = draw(signups=signups, selected=11, title=name)
    assert image.width == seatchart.WIDTH


def test_fancy_letters_are_folded_and_undrawable_ones_dropped():
    assert seatchart._clean("𝓐𝓬𝓮𝓮𝓾") == "Aceeu"
    assert seatchart._clean("sushii 🐰ᑕᗪ᙭") == "sushii"
    assert seatchart._clean("Seia | Squib") == "Seia | Squib"
    assert seatchart._clean("🐰") == ""
    assert seatchart._clean("  spaced   out  ") == "spaced out"


def test_accents_are_dropped_but_the_letter_stays():
    # The built-in font is plain Latin; "Jos" would be worse than "Jose".
    assert seatchart._clean("José Müller") == "Jose Muller"
    assert seatchart._clean("Søren Weiß") == "Soren Weiss"
    assert seatchart._clean("placés") == "places"


def test_initials_come_from_the_readable_part_of_a_name():
    assert seatchart._initials("Seia | Squib") == "Se"
    assert seatchart._initials("lux") == "Lu"
    assert seatchart._initials("x") == "X"
    assert seatchart._initials("") == ""  # a heart is drawn instead


def test_long_text_is_cut_to_fit_with_an_ellipsis():
    font = seatchart._font(seatchart.T_NAME)
    fitted = seatchart._fit("A very very long display name here", font, 300)
    assert fitted.endswith("…") and font.getlength(fitted) <= 300
    assert seatchart._fit("Seia", font, 300) == "Seia"


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_the_printed_words_are_all_drawable(lang):
    words = [
        i18n.t("event.party", lang),
        i18n.t("event.waitlist", lang),
        i18n.t("event.open_slot", lang),
        i18n.t("signup.chart_seated", lang, n=3, size=5),
        i18n.t("signup.chart_more", lang, n=3),
        "Tank",
        "Heal",
        "Support",
        "DPS",
    ]
    drawn = [seatchart._clean(word) for word in words]
    if lang == "en":
        assert drawn == words
    # French keeps every letter and only loses its accents.
    assert [len(word) for word in drawn] == [len(word) for word in words]


def test_a_siege_is_too_big_for_the_picture():
    crowd = [s(u, "dps") for u in range(1, 60)]
    assert not seatchart.can_draw(COMPO_OPEN, 50, crowd)
    assert seatchart.can_draw(COMPO_OPEN, 20, crowd)
    assert seatchart.can_draw(COMPO_SUPPORT, 10, crowd)
    assert seatchart.can_draw(COMPO_STANDARD, 5, [])


def test_drawing_the_biggest_chart_is_quick():
    import time

    crowd = [s(u, "dps", "Somebody With A Name") for u in range(1, 60)]
    seatchart.render("warm up", COMPO_OPEN, 24, crowd, 5, LABELS)
    started = time.perf_counter()
    seatchart.render("Siege practice", COMPO_OPEN, 24, crowd, 5, LABELS)
    assert time.perf_counter() - started < 1.0  # Discord allows three seconds


# ----- How the panel sends it -----

EVENT = {"message_id": 9, "title": "Krao run", "compo": COMPO_STANDARD, "size": 5}


def reply(**kwargs):
    args = {"event": EVENT, "signups": TRIO, "lang": "en", **kwargs}
    event, signups, lang = args.pop("event"), args.pop("signups"), args.pop("lang")
    return asyncio.run(_queue_reply(event, signups, lang, **args))


def test_opening_the_panel_attaches_the_picture_to_the_embed():
    panel = reply(first=True)
    assert "attachments" not in panel  # a new message takes `file`
    name = panel["file"].filename
    assert name.endswith(".png")
    assert panel["embed"].image.url == f"attachment://{name}"
    assert panel["embed"].title is None  # the name is drawn in the picture
    assert "pink ring" in panel["embed"].footer.text
    assert panel["file"].fp.read(4) == b"\x89PNG"
    assert isinstance(panel["view"], QueueManageView)


def test_every_redraw_replaces_the_picture():
    first, second = reply(selected=10), reply(selected=11)
    assert "file" not in first  # an edit takes `attachments`
    (one,), (two,) = first["attachments"], second["attachments"]
    assert one.filename != two.filename  # never a cached older chart
    assert first["embed"].image.url == f"attachment://{one.filename}"


def test_an_emptied_queue_drops_the_picture():
    panel = reply(signups=[])
    assert panel["attachments"] == [] and panel["embed"] is None
    assert panel["view"] is None


def test_without_pillow_the_panel_falls_back_to_the_text_card(monkeypatch):
    def no_pillow(*_args, **_kwargs):
        raise ImportError("No module named 'PIL'")

    monkeypatch.setattr(views.seatchart, "render", no_pillow)
    panel = reply(selected=11)
    assert panel["attachments"] == []
    names = [field.name for field in panel["embed"].fields]
    assert names == ["🛡️ Tank (1/1)", "💚 Heal (0/1)", "🗡️ DPS (1/3)", "⏳ Waitlist (1)"]
    assert isinstance(panel["view"], QueueManageView)

    opened = reply(first=True)
    assert "file" not in opened and "attachments" not in opened


def test_a_drawing_error_never_breaks_the_panel(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("font went missing")

    monkeypatch.setattr(views.seatchart, "render", boom)
    panel = reply()
    assert panel["attachments"] == [] and panel["embed"].fields


def test_a_siege_uses_the_text_card():
    crowd = [s(u, "dps") for u in range(1, 60)]
    siege = {"message_id": 9, "title": "Siege", "compo": COMPO_OPEN, "size": 50}
    panel = reply(event=siege, signups=crowd)
    assert panel["attachments"] == []
    assert panel["embed"].fields[0].name.startswith("👥 Party (50/50)")


def test_the_role_step_keeps_the_picture():
    panel = reply(selected=12, choosing_role=True)
    assert len(panel["attachments"]) == 1
    assert "**Sushi**" in panel["content"]
