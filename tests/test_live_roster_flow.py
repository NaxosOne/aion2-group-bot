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


def test_layout_pairs_each_role_button_with_its_own_roster_section():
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

    # Each role section carries its own button right beside its roster.
    sections = [c for c in view.children[0].children if isinstance(c, ui.Section)]
    assert len(sections) == 3
    assert [s.accessory.custom_id for s in sections] == [
        "aion2:tank",
        "aion2:heal",
        "aion2:dps",
    ]
    assert "**Tank** · 2/2" in sections[0].children[0].content
    assert "**Support** · 1/4" in sections[1].children[0].content
    assert "**DPS** · 0/4" in sections[2].children[0].content

    # Full role turns grey (waitlist); open roles stay coloured with counts.
    assert sections[0].accessory.label == "Tank · waitlist"
    assert sections[0].accessory.style is discord.ButtonStyle.secondary
    assert sections[1].accessory.label == "Support · 3 open"
    assert sections[1].accessory.style is discord.ButtonStyle.success
    assert sections[2].accessory.label == "DPS · 4 open"
    assert sections[2].accessory.style is discord.ButtonStyle.danger

    # Bottom action row has only Leave + the quiet staff gear icon.
    buttons = _buttons(view)
    assert [b.custom_id for b in buttons] == [
        "aion2:tank",
        "aion2:heal",
        "aion2:dps",
        "aion2:leave",
        "aion2:staff",
    ]

    all_text = "\n".join(_texts(view))
    assert "· Gwen" in all_text  # differing IGN shown
    assert "· Kael" not in all_text  # matching IGN omitted
    assert "1. " in all_text and "<@3>" in all_text and "· Tank" in all_text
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


def test_app_emoji_sync_caches_kk_and_cleans_up_leftover_avatars():
    class _Emoji:
        def __init__(self, name):
            self.name = name
            self.deleted = False

        async def delete(self):
            self.deleted = True

        def __str__(self):
            return f"<:{self.name}:1>"

    kept = _Emoji("kk_cleric")
    old_avatar = _Emoji("kka_12345")
    created = []

    class _Client:
        async def fetch_application_emojis(self):
            return [kept, old_avatar]

        async def create_application_emoji(self, *, name, image):
            e = _Emoji(name)
            created.append(name)
            return e

    async def go():
        try:
            count = await app_emojis.sync_application_emojis(_Client())
            assert old_avatar.deleted is True
            assert count >= 11
            assert str(app_emojis.class_emoji("Cleric")) == "<:kk_cleric:1>"
            assert "kk_tank" in created
            assert "kk_cleric" not in created
        finally:
            app_emojis.clear_cache()

    asyncio.run(go())


def _async(val):
    async def fn(*_args, **_kwargs):
        return val

    return fn
