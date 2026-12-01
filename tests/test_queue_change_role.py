"""Manage queue -> Change role: an admin moves a member to another role.
Run: pytest
"""

import asyncio
import time
from types import SimpleNamespace

import discord

from bot import theme, views
from bot.db import Database
from bot.logic import COMPO_STANDARD, COMPO_SUPPORT, assign
from bot.views import QueueManageView, _queue_panel
from tests.test_signup_buttons import _Channel, _event_with, _Response

EVENT = 9
GUILD = 1


class _World:
    def __init__(self, db, monkeypatch):
        self.db = db
        self.channel = _Channel()
        self.redrawn = []
        self.client = SimpleNamespace(db=db, get_channel=lambda _id: self.channel)

        async def fake_refresh(_client, event):
            self.redrawn.append(event["message_id"])

        monkeypatch.setattr(views, "refresh_event_message", fake_refresh)

    def interaction(self):
        return SimpleNamespace(client=self.client, response=_Response())

    async def panel(self, selected, **kwargs):
        event = await self.db.get_event(EVENT)
        signups = await self.db.get_signups(EVENT)
        return QueueManageView(event, signups, "en", selected=selected, **kwargs)

    async def change(self, selected, role):
        """Presses Change role, then the role's button. Returns both edits."""
        first = self.interaction()
        await (await self.panel(selected)).role_button.callback(first)
        chooser = first.response.edits[0]["view"]
        button = next(
            c for c in chooser.children if c.custom_id == f"queue:role:{role}"
        )
        second = self.interaction()
        await button.callback(second)
        return first.response.edits[0], second.response.edits[0]

    async def lists(self):
        event = await self.db.get_event(EVENT)
        party, waitlist = assign(
            event["compo"], event["size"], await self.db.get_signups(EVENT)
        )
        return [s["user_id"] for s in party], [s["user_id"] for s in waitlist]


def _run(tmp_path, monkeypatch, scenario, members):
    async def go():
        db = Database(str(tmp_path / "role.db"))
        await db.connect()
        try:
            await _event_with(db, members)
            return await scenario(_World(db, monkeypatch))
        finally:
            await db.close()

    return asyncio.run(go())


def _ids(view):
    return [c.custom_id for c in view.children if isinstance(c, discord.ui.Button)]


TRIO = [(10, "Seia", "tank"), (11, "Wiz", "heal"), (12, "Sushi", "dps")]


def test_change_role_sits_between_the_move_and_remove_buttons(tmp_path, monkeypatch):
    async def scenario(w):
        return await w.panel(12)

    view = _run(tmp_path, monkeypatch, scenario, TRIO)
    assert _ids(view) == ["queue:up", "queue:down", "queue:role", "queue:remove"]
    role = next(c for c in view.children if c.custom_id == "queue:role")
    assert role.label == "Change role"


def test_change_role_shows_the_three_roles_and_a_way_back(tmp_path, monkeypatch):
    async def scenario(w):
        first, _second = await w.change(12, "tank")
        return first

    first = _run(tmp_path, monkeypatch, scenario, TRIO)
    view = first["view"]
    assert _ids(view) == [
        "queue:role:tank",
        "queue:role:heal",
        "queue:role:dps",
        "queue:back",
    ]
    labels = {c.custom_id: (c.label, c.disabled) for c in view.children[:4]}
    assert labels["queue:role:tank"] == ("Tank", False)
    assert labels["queue:role:heal"] == ("Heal", False)
    assert labels["queue:role:dps"] == ("DPS", True)  # the role Sushi already has
    assert "**Sushi**" in first["content"]
    assert view.selected == 12


def test_the_role_buttons_say_support_on_a_support_party(tmp_path, monkeypatch):
    async def scenario(w):
        await w.db.conn.execute(
            "UPDATE events SET compo = ?, size = 10", (COMPO_SUPPORT,)
        )
        await w.db.conn.commit()
        first, _second = await w.change(12, "heal")
        return first, await w.db.get_signup(EVENT, 12)

    first, signup = _run(tmp_path, monkeypatch, scenario, TRIO)
    heal = next(c for c in first["view"].children if c.custom_id == "queue:role:heal")
    assert heal.label == "Support"
    assert signup["role"] == "heal"


def test_picking_a_role_moves_the_member_and_tells_them(tmp_path, monkeypatch):
    async def scenario(w):
        before = await w.db.get_signup(EVENT, 12)
        _first, second = await w.change(12, "heal")
        after = await w.db.get_signup(EVENT, 12)
        return before, after, second, w

    # A party of 5 has one heal seat, already Wiz's: Sushi waits behind them.
    before, after, second, w = _run(tmp_path, monkeypatch, scenario, TRIO)
    assert (before["role"], after["role"]) == ("dps", "heal")
    # Their place in the queue is kept: this is a move, not a new sign-up.
    assert after["joined_at"] == before["joined_at"]
    assert after["priority"] == before["priority"]
    # The panel is back on the move buttons, with a line saying what happened.
    assert _ids(second["view"])[:3] == ["queue:up", "queue:down", "queue:role"]
    assert second["content"].startswith("🔀 **Sushi** is now 💚 **Heal**.")
    assert w.redrawn == [EVENT]
    assert w.channel.sent == [
        "🔀 <@12>: you've been moved to 💚 **Heal** for **Krao run**. That role is "
        "full for now, so you're on the waitlist (position 1). ⏳"
    ]


def test_a_member_moved_into_a_free_seat_is_told_once(tmp_path, monkeypatch):
    async def scenario(w):
        await w.change(11, "dps")  # Wiz waits behind Seia for the one tank seat
        return await w.lists(), w.channel.sent

    members = [(10, "Seia", "tank"), (11, "Wiz", "tank"), (12, "Sushi", "dps")]
    (party, waitlist), sent = _run(tmp_path, monkeypatch, scenario, members)
    assert (party, waitlist) == ([10, 11, 12], [])
    assert sent == [
        "🔀 <@11>: you've been moved to 🗡️ **DPS** for **Krao run**, and you're "
        "in the party! ♡"
    ]


def test_the_seat_they_left_goes_to_the_next_in_line(tmp_path, monkeypatch):
    async def scenario(w):
        await w.change(10, "dps")  # Seia gives up the tank seat Wiz is waiting for
        return await w.lists(), w.channel.sent

    members = [(10, "Seia", "tank"), (11, "Wiz", "tank"), (12, "Sushi", "dps")]
    (party, waitlist), sent = _run(tmp_path, monkeypatch, scenario, members)
    assert sorted(party) == [10, 11, 12] and waitlist == []
    assert len(sent) == 2
    assert sent[0].startswith("🔀 <@10>: you've been moved to 🗡️ **DPS**")
    assert "<@11>" in sent[1] and "a spot opened up" in sent[1]
    assert "<@10>" not in sent[1]


def test_a_member_pushed_out_of_the_party_is_told(tmp_path, monkeypatch):
    # Seia signed up first, so as a tank she stands ahead of Wiz, who holds
    # the one tank seat. Wiz loses it, and must not find out by accident.
    async def scenario(w):
        _first, second = await w.change(10, "tank")
        return await w.lists(), second["content"], w.channel.sent

    members = [(10, "Seia", "dps"), (11, "Wiz", "tank"), (12, "Sushi", "dps")]
    (party, waitlist), note, sent = _run(tmp_path, monkeypatch, scenario, members)
    assert (party, waitlist) == ([10, 12], [11])
    assert "🔀 **Seia** is now 🛡️ **Tank**." in note
    assert "⏳ Back on the waitlist: **Wiz**." in note
    assert len(sent) == 2
    assert sent[0].startswith("🔀 <@10>: you've been moved to 🛡️ **Tank**")
    assert "you're in the party" in sent[0]
    assert sent[1].startswith("⏳ <@11>: the party for **Krao run** was rearranged")
    assert "back on the waitlist" in sent[1]


def test_nobody_is_told_they_were_pushed_out_when_nobody_was(tmp_path, monkeypatch):
    async def scenario(w):
        _first, second = await w.change(12, "heal")
        return second["content"], w.channel.sent

    note, sent = _run(tmp_path, monkeypatch, scenario, TRIO)
    assert "Back on the waitlist" not in note
    assert len(sent) == 1  # only the moved member's own notice


def test_an_admin_can_put_any_class_in_any_role(tmp_path, monkeypatch):
    # The class table guards the sign-up buttons; this is the admin's call.
    async def scenario(w):
        character = await w.db.add_character(GUILD, 12, "Nyx", "Sorcerer", "dps")
        await w.db.set_signup_character(EVENT, 12, character)
        await w.change(12, "tank")
        return await w.db.get_signup(EVENT, 12), character

    members = [(11, "Wiz", "heal"), (12, "Sushi", "dps")]
    signup, character = _run(tmp_path, monkeypatch, scenario, members)
    assert signup["role"] == "tank"
    assert signup["character_id"] == character  # they keep the character


def test_back_returns_to_the_move_buttons_without_changing_anything(
    tmp_path, monkeypatch
):
    async def scenario(w):
        chooser = await w.panel(12, choosing_role=True)
        back = next(c for c in chooser.children if c.custom_id == "queue:back")
        interaction = w.interaction()
        await back.callback(interaction)
        return interaction.response.edits[0], await w.db.get_signup(EVENT, 12), w

    edit, signup, w = _run(tmp_path, monkeypatch, scenario, TRIO)
    assert _ids(edit["view"]) == [
        "queue:up",
        "queue:down",
        "queue:role",
        "queue:remove",
    ]
    assert edit["view"].selected == 12
    assert signup["role"] == "dps"
    assert w.redrawn == [] and w.channel.sent == []


def test_changing_the_role_of_someone_who_left_just_redraws(tmp_path, monkeypatch):
    async def scenario(w):
        chooser = await w.panel(12, choosing_role=True)
        await w.db.remove_signup(EVENT, 12)
        button = next(c for c in chooser.children if c.custom_id == "queue:role:tank")
        interaction = w.interaction()
        await button.callback(interaction)
        return interaction.response.edits[0], w

    edit, w = _run(tmp_path, monkeypatch, scenario, TRIO)
    assert isinstance(edit["view"], QueueManageView)
    assert w.redrawn == [] and w.channel.sent == []


def test_pressing_change_role_for_someone_who_left_just_redraws(tmp_path, monkeypatch):
    async def scenario(w):
        panel = await w.panel(12)
        await w.db.remove_signup(EVENT, 12)
        interaction = w.interaction()
        await panel.role_button.callback(interaction)
        return interaction.response.edits[0]

    edit = _run(tmp_path, monkeypatch, scenario, TRIO)
    assert _ids(edit["view"]) == [
        "queue:up",
        "queue:down",
        "queue:role",
        "queue:remove",
    ]


def test_a_member_seated_by_a_role_change_counts_as_coming(tmp_path, monkeypatch):
    # With the check-in out, an unconfirmed seat can be handed on; the admin
    # who seats someone by hand has already made that call.
    async def scenario(w):
        await w.db.conn.execute(
            "UPDATE events SET starts_at = ?", (int(time.time()) + 3600,)
        )
        await w.db.mark_rsvp_sent(EVENT)
        await w.db.set_rsvp_prompt_id(
            EVENT, discord.utils.time_snowflake(discord.utils.utcnow())
        )
        await w.change(11, "dps")
        return {r["user_id"]: r["status"] for r in await w.db.get_rsvps(EVENT)}

    members = [(10, "Seia", "tank"), (11, "Wiz", "tank"), (12, "Sushi", "dps")]
    monkeypatch.setattr(views.checkin, "sync_prompt", _noop)
    answers = _run(tmp_path, monkeypatch, scenario, members)
    assert answers == {11: "yes"}


async def _noop(*_args, **_kwargs):
    return None


# ----- The panel itself -----


def _fields(embed) -> dict:
    return {field.name: field.value for field in embed.fields}


def test_the_panel_is_laid_out_by_role_like_the_event_post():
    event = {"message_id": 9, "title": "Krao run", "compo": COMPO_STANDARD, "size": 5}
    signups = [
        {"user_id": 10, "role": "tank", "display_name": "Seia", "char_name": "Aegis"},
        {"user_id": 11, "role": "tank", "display_name": "Wiz", "char_name": None},
        {"user_id": 12, "role": "dps", "display_name": "Sushi", "char_name": None},
    ]
    embed = _queue_panel(event, signups, "en", selected=11)["embed"]
    assert embed.title == "🎀 Krao run"
    assert embed.colour == theme.PINK
    assert embed.description is None
    assert _fields(embed) == {
        "🛡️ Tank (1/1)": "• Seia · Aegis",
        "💚 Heal (0/1)": "♡ *open*",
        "🗡️ DPS (1/3)": "• Sushi\n♡ *open*\n♡ *open*",
        "⏳ Waitlist (1)": "➤ **1. 🛡️ Wiz**",  # one tank seat: Wiz waits
    }
    # Sections stack top to bottom rather than sitting side by side.
    assert not any(field.inline for field in embed.fields)
    assert embed.footer.text == "➤ = the player you picked"


def test_the_support_party_card_says_support():
    event = {"message_id": 9, "title": "Ludra", "compo": COMPO_SUPPORT, "size": 10}
    signups = [
        {"user_id": 10, "role": "heal", "display_name": "Lux", "char_name": None}
    ]
    names = list(_fields(_queue_panel(event, signups, "en")["embed"]))
    assert names == ["🛡️ Tank (0/2)", "💚 Support (1/4)", "🗡️ DPS (0/4)"]


def test_an_open_event_has_one_party_section():
    event = {"message_id": 9, "title": "Siege", "compo": "open", "size": 2}
    signups = [
        {"user_id": u, "role": role, "display_name": f"m{u}", "char_name": None}
        for u, role in ((1, "tank"), (2, "dps"), (3, "heal"))
    ]
    embed = _queue_panel(event, signups, "en", selected=1)["embed"]
    assert _fields(embed) == {
        "👥 Party (2/2)": "➤ **• 🛡️ m1**\n• 🗡️ m2",
        "⏳ Waitlist (1)": "1. 💚 m3",
    }


def test_a_long_queue_stays_within_discords_limits():
    event = {"message_id": 9, "title": "Siege", "compo": "open", "size": 200}
    signups = [
        {"user_id": u, "role": "dps", "display_name": "m" * 30, "char_name": None}
        for u in range(1, 241)
    ]
    embed = _queue_panel(event, signups, "en")["embed"]
    assert all(len(field.value) <= 1024 for field in embed.fields)
    assert len(embed) <= 6000
    assert "215 more are signed up" in embed.footer.text


def test_names_cannot_break_the_card():
    event = {"message_id": 9, "title": "Krao run", "compo": "open", "size": 5}
    signups = [
        {"user_id": 10, "role": "dps", "display_name": "*sus_hi*", "char_name": "a||b"}
    ]
    embed = _queue_panel(event, signups, "en", selected=10)["embed"]
    assert embed.fields[0].value == "➤ **• 🗡️ \\*sus\\_hi\\* · a\\|\\|b**"
