"""End-to-end tests for the action-first live-roster LayoutView and 1-tap signup flow.

Run: pytest
"""

import asyncio
from types import SimpleNamespace

import discord
from discord import ui

from bot import views, views_common, views_quick_profile
from bot.db import Database
from bot.event_layout import EventLayoutView
from bot.logic import COMPO_OPEN, COMPO_STANDARD, COMPO_SUPPORT
from bot.utils import app_emojis
from bot.views import SignupView, StaffDrawerView, pick_default_character
from bot.views_quick_profile import QuickClassView, QuickIgnModal, QuickIgnView
from tests.test_checkin_autofill import EVENT_ID, _run

GUILD = 1


def _sample_event(**overrides):
    base = {
        "message_id": 100,
        "channel_id": 200,
        "guild_id": GUILD,
        "creator_id": 4,
        "creator_name": "Seia",
        "title": "Ludra Monday [Normal]",
        "activity": "Raid",
        "description": None,
        "compo": COMPO_SUPPORT,
        "size": 10,
        "starts_at": 1800000000,
        "status": "open",
        "groups": 1,
        "emoji": None,
        "voice_channel_id": None,
    }
    base.update(overrides)
    return base


def _texts(view: EventLayoutView) -> list[str]:
    return [
        item.content
        for item in view.walk_children()
        if isinstance(item, ui.TextDisplay)
    ]


def _buttons(view: EventLayoutView) -> list[ui.Button]:
    return [item for item in view.walk_children() if isinstance(item, ui.Button)]


# ----- 1. Action-first EventLayoutView -----


def test_layout_lists_each_role_and_groups_every_button_at_the_bottom():
    signups = [
        {
            "user_id": 1,
            "role": "tank",
            "display_name": "Kael",
            "char_name": "Kael",
            "char_class": "Templar",
        },
        {
            "user_id": 2,
            "role": "tank",
            "display_name": "Gwendolyn",
            "char_name": "Gwen",
            "char_class": "Gladiator",
        },
        {
            "user_id": 3,
            "role": "tank",
            "display_name": "Bob",
            "char_name": "Bob",
            "char_class": "Templar",
        },
        {
            "user_id": 4,
            "role": "heal",
            "display_name": "Nori",
            "char_name": None,
            "char_class": "Cleric",
        },
    ]

    async def build():
        return EventLayoutView(
            _sample_event(),
            signups,
            {},
            "en",
            other_runs=[("Ludra Wed", "https://discord.com/channels/1/2/99", 3)],
        )

    view = asyncio.run(build())
    assert view.total_children_count <= 40

    # Rosters are plain text blocks; no button sits beside a role section.
    assert not [c for c in view.children[0].children if isinstance(c, ui.Section)]
    all_text = "\n".join(_texts(view))
    assert "**Tank** · 2/2" in all_text
    assert "**Support** · 1/4" in all_text
    assert "**DPS** · 0/4" in all_text

    # Every button sits together in one row at the bottom.
    buttons = _buttons(view)
    assert [b.custom_id for b in buttons] == [
        "aion2:tank",
        "aion2:heal",
        "aion2:dps",
        "aion2:leave",
        "aion2:staff",
    ]
    tank, heal, dps = buttons[:3]
    # Full role turns grey (waitlist); open roles stay coloured with counts.
    assert tank.label == "Tank · waitlist"
    assert tank.style is discord.ButtonStyle.secondary
    assert heal.label == "Support · 3 open"
    assert heal.style is discord.ButtonStyle.success
    assert dps.label == "DPS · 4 open"
    assert dps.style is discord.ButtonStyle.danger

    all_text = "\n".join(_texts(view))
    assert "**Kael**" in all_text
    assert "**Gwendolyn** · Gwen" in all_text  # differing IGN shown
    assert "· Kael" not in all_text  # matching IGN omitted
    assert "1. " in all_text and "**Bob**" in all_text and "· Tank" in all_text
    assert "<@" not in all_text  # display names avoid @unknown-user on mobile
    assert "📌" not in all_text
    assert "More open runs" not in all_text
    assert sum(len(t) for t in _texts(view)) < 4000


def test_cancelled_layout_drops_banner_and_buttons():
    async def build():
        return EventLayoutView(_sample_event(status="cancelled"), [], {}, "en")

    view = asyncio.run(build())
    assert _buttons(view) == []
    assert not any(isinstance(c, ui.MediaGallery) for c in view.walk_children())
    assert any("[CANCELLED]" in t for t in _texts(view))


def test_siege_multi_group_stays_within_discord_limits():
    signups = [
        {
            "user_id": i,
            "role": "dps",
            "display_name": f"Player{i}",
            "char_name": f"Char{i}",
            "char_class": "Sorcerer",
        }
        for i in range(1, 201)
    ]

    async def build():
        return EventLayoutView(
            _sample_event(compo=COMPO_OPEN, size=200, groups=8), signups, {}, "en"
        )

    view = asyncio.run(build())
    assert view.total_children_count <= 40
    assert sum(len(t) for t in _texts(view)) < 4000


# ----- 2. Staff drawer (⚙️ button) -----


def test_staff_button_refuses_regular_member(tmp_path, monkeypatch):
    async def scenario(w):
        await w.event([], compo=COMPO_SUPPORT, size=10, starts_in=3600)
        monkeypatch.setattr(views, "member_is_moderator", _async(False))
        monkeypatch.setattr(views, "member_is_admin", _async(False))
        interaction = w._interaction(99, EVENT_ID)
        await SignupView("en").staff_button.callback(interaction)
        return interaction.response.private

    replies = _run(tmp_path, monkeypatch, scenario)
    assert len(replies) == 1
    assert "staff" in replies[0].lower() or "creator" in replies[0].lower()


def test_staff_drawer_shows_only_permitted_actions(tmp_path, monkeypatch):
    async def scenario(w):
        await w.event([], compo=COMPO_SUPPORT, size=10, starts_in=3600)
        monkeypatch.setattr(views, "member_is_moderator", _async(False))
        monkeypatch.setattr(views, "member_is_admin", _async(False))
        # User 4 is the event creator in `_World.event`, not a Kisk admin.
        interaction = w._interaction(4, EVENT_ID)
        captured = {}

        async def send_message(content, view=None, **_):
            captured["content"] = content
            captured["view"] = view

        interaction.response.send_message = send_message
        await SignupView("en").staff_button.callback(interaction)
        return captured

    out = _run(tmp_path, monkeypatch, scenario)
    assert isinstance(out["view"], StaffDrawerView)
    ids = [c.custom_id for c in out["view"].children]
    assert ids == ["staff:edit", "staff:done", "staff:cancel"]
    assert "staff:queue" not in ids


# ----- 3. Smart 1-tap default character -----


def test_smart_default_prefers_matching_class_then_role_then_main():
    chars = [
        {
            "id": 1,
            "char_name": "Nyx",
            "char_class": "Sorcerer",
            "role": "dps",
            "is_main": 1,
        },
        {
            "id": 2,
            "char_name": "Aegis",
            "char_class": "Templar",
            "role": "tank",
            "is_main": 0,
        },
    ]
    assert pick_default_character(chars, "tank")["id"] == 2
    assert pick_default_character(chars, "dps")["id"] == 1
    # No healer -> falls back to main.
    assert pick_default_character(chars, "heal")["id"] == 1


def test_smart_default_uses_saved_role_to_tiebreak_multi_role_classes():
    chars = [
        {
            "id": 1,
            "char_name": "Brak",
            "char_class": "Gladiator",
            "role": "dps",
            "is_main": 1,
        },
        {
            "id": 2,
            "char_name": "Aegis",
            "char_class": "Templar",
            "role": "tank",
            "is_main": 0,
        },
    ]
    # Both fit tank, so the character saved as tank wins for tank, while
    # the Gladiator main wins for DPS.
    assert pick_default_character(chars, "tank")["id"] == 2
    assert pick_default_character(chars, "dps")["id"] == 1
    # With no dedicated tank alt, the DPS Gladiator still defaults for tank.
    assert pick_default_character([chars[0]], "tank")["id"] == 1


# ----- 4. Just-in-time 1-tap class picker & IGN modal -----


def test_newcomer_without_profile_is_seated_and_offered_quick_class_picker(
    tmp_path, monkeypatch
):
    async def scenario(w):
        await w.event([], compo=COMPO_SUPPORT, size=10, starts_in=3600, activity="Raid")
        interaction = w._interaction(77, EVENT_ID)
        captured = {}

        async def send_message(content, view=None, **_):
            captured["content"] = content
            captured["view"] = view

        interaction.response.send_message = send_message
        await SignupView("en").heal_button.callback(interaction)
        signup = await w.db.get_signup(EVENT_ID, 77)
        return signup, captured

    signup, out = _run(tmp_path, monkeypatch, scenario)
    assert signup is not None and signup["role"] == "heal"
    assert isinstance(out["view"], QuickClassView)
    # Support classes (Cleric, Chanter) come first and are highlighted.
    first_two = [b.label for b in out["view"].children[:2]]
    assert first_two == ["Cleric", "Chanter"]
    assert out["view"].children[0].style is discord.ButtonStyle.primary


def test_quick_class_click_saves_profile_binds_signup_and_offers_ign_rename(
    tmp_path, monkeypatch
):
    async def go():
        db = Database(str(tmp_path / "quick.db"))
        await db.connect()
        refreshed = []

        async def fake_refresh(_client, event):
            refreshed.append(event["message_id"])

        monkeypatch.setattr(views_quick_profile, "refresh_event_message", fake_refresh)
        try:
            await db.create_event(
                message_id=9,
                channel_id=2,
                guild_id=GUILD,
                creator_id=4,
                creator_name="Seia",
                title="Ludra",
                activity="Raid",
                compo=COMPO_SUPPORT,
                size=10,
                status="open",
            )
            await db.upsert_signup(9, 77, "Mochi", "heal", 1.0, None)
            event = await db.get_event(9)
            edits = []

            async def edit_message(**kwargs):
                edits.append(kwargs)

            interaction = SimpleNamespace(
                client=SimpleNamespace(db=db),
                user=SimpleNamespace(id=77, display_name="Mochi"),
                response=SimpleNamespace(edit_message=edit_message),
            )
            picker = QuickClassView(event, "heal", "en")
            await picker.chosen(interaction, "Cleric")

            profiles = await db.get_profiles(GUILD, 77)
            signup = await db.get_signup(9, 77)
            assert len(profiles) == 1
            assert profiles[0]["char_class"] == "Cleric"
            assert profiles[0]["char_name"] == "Mochi"
            assert signup["character_id"] == profiles[0]["id"]
            assert refreshed == [9]
            assert isinstance(edits[0]["view"], QuickIgnView)

            # Now submit the optional IGN modal.
            sent = []

            async def send_message(content, **_):
                sent.append(content)

            modal_ix = SimpleNamespace(
                client=SimpleNamespace(db=db),
                user=SimpleNamespace(id=77, display_name="Mochi"),
                response=SimpleNamespace(send_message=send_message),
            )
            modal = QuickIgnModal(event, profiles[0]["id"], "en")
            modal.char_name._value = "MochiHeal"
            await modal.on_submit(modal_ix)

            updated = await db.get_character(GUILD, 77, profiles[0]["id"])
            assert updated["char_name"] == "MochiHeal"
            assert refreshed == [9, 9]
            assert "MochiHeal" in sent[0]
        finally:
            await db.close()

    asyncio.run(go())


# ----- 5. Other open runs & LayoutView edit fallback -----


def test_fetch_other_open_runs_excludes_current_event_and_counts_open_spots(tmp_path):
    async def go():
        db = Database(str(tmp_path / "runs.db"))
        await db.connect()
        try:
            await db.create_event(
                message_id=10,
                channel_id=2,
                guild_id=GUILD,
                creator_id=4,
                creator_name="Seia",
                title="Ludra Mon",
                activity="Raid",
                compo=COMPO_STANDARD,
                size=5,
                status="open",
            )
            await db.create_event(
                message_id=11,
                channel_id=2,
                guild_id=GUILD,
                creator_id=4,
                creator_name="Seia",
                title="Ludra Wed",
                activity="Raid",
                compo=COMPO_STANDARD,
                size=5,
                status="open",
            )
            await db.upsert_signup(11, 1, "Kael", "tank", 1.0)
            await db.upsert_signup(11, 2, "Nori", "heal", 2.0)
            runs = await views_common.fetch_other_open_runs(
                db, GUILD, exclude_message_id=10
            )
            assert runs == [("Ludra Wed", "https://discord.com/channels/1/2/11", 3)]
        finally:
            await db.close()

    asyncio.run(go())


def test_startup_only_removes_the_old_avatar_test_emojis():
    class _Emoji:
        def __init__(self, name):
            self.name = name
            self.deleted = False

        async def delete(self):
            self.deleted = True

    avatar = _Emoji("kka_12345")
    # The drawn class icons are no longer used, but posts made before this
    # change still show them, so they are left alone.
    drawn, other = _Emoji("kk_cleric"), _Emoji("sushiiba_wave")

    shield = _Emoji("kk_tank")

    class _Client:
        async def fetch_application_emojis(self):
            return [avatar, drawn, other, shield]

    try:
        count = asyncio.run(app_emojis.sync_application_emojis(_Client()))
        assert count == 1
        assert avatar.deleted is True
        assert drawn.deleted is False and other.deleted is False
        # The role buttons keep their shield / cross / sword icons.
        assert app_emojis.role_emoji("tank") is shield
    finally:
        app_emojis.set_role_icons({})


def test_class_icons_come_from_the_servers_own_aion_emojis(monkeypatch):
    server = [
        SimpleNamespace(name="Asmodian", available=True),
        SimpleNamespace(name="Templar", available=True),
        SimpleNamespace(name="Spiritmaster", available=True),
        SimpleNamespace(name="kk_cleric", available=True),
        SimpleNamespace(name="Cleric", available=True),
        SimpleNamespace(name="Aion2_Ranger", available=True),
        SimpleNamespace(name="glad", available=True),
        SimpleNamespace(name="Sorcerer", available=False),
        SimpleNamespace(name="Chanter", is_usable=lambda: False),
    ]
    guild = SimpleNamespace(emojis=server)
    default = app_emojis.config.CLASS_EMOJI

    assert app_emojis.class_emoji("Templar", guild=guild) is server[1]
    assert app_emojis.class_emoji("Spiritmaster", guild=guild) is server[2]
    # Leftover prototype emojis are never picked over the server's own icon.
    assert app_emojis.class_emoji("Cleric", guild=guild) is server[4]
    # Only exact names count: look-alikes are ignored.
    assert app_emojis.class_emoji("Ranger", guild=guild) == default["Ranger"]
    # No server icon for a class falls back to the configured default.
    assert app_emojis.class_emoji("Gladiator", guild=guild) == default["Gladiator"]
    # An emoji the bot cannot show (removed, or kept for other roles) is skipped.
    assert app_emojis.class_emoji("Sorcerer", guild=guild) == default["Sorcerer"]
    assert app_emojis.class_emoji("Chanter", guild=guild) == default["Chanter"]
    # Without a guild (DMs, tests) the configured default is used.
    assert app_emojis.class_emoji("Templar") == default["Templar"]

    # The server's own icon wins even over a custom emoji left in the settings.
    monkeypatch.setitem(default, "Templar", "<:kk_templar:42>")
    assert app_emojis.class_emoji("Templar", guild=guild) is server[1]
    assert app_emojis.class_emoji("Templar") == "<:kk_templar:42>"


def test_a_real_server_emoji_works_on_buttons_and_dropdowns():
    emoji = discord.Emoji(
        guild=SimpleNamespace(id=1),
        # Just enough of the bot's state for discord.py to find the server.
        state=SimpleNamespace(
            _get_guild=lambda _id: SimpleNamespace(unavailable=False, me=None)
        ),
        data={
            "id": "1564537277982572654",
            "name": "Templar",
            "require_colons": True,
            "managed": False,
            "animated": False,
            "available": True,
            "roles": [],
        },
    )
    guild = SimpleNamespace(emojis=(emoji,))
    option = views_common.character_option(
        {"id": 3, "char_name": "Kael", "char_class": "Templar", "role": "tank"},
        guild=guild,
    )
    sent = option.to_dict()["emoji"]
    assert (sent["id"], sent["name"]) == (1564537277982572654, "Templar")

    async def build():
        return QuickClassView(_sample_event(), "tank", "en", guild=guild)

    view = asyncio.run(build())
    templar = next(c for c in view.children if c.label == "Templar")
    assert templar.emoji.id == 1564537277982572654


def _async(val):
    async def fn(*_args, **_kwargs):
        return val

    return fn
