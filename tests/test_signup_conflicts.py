"""Tests for multi-day sign-up conflicts, single_signup mode, and clear-on-complete.

Run: pytest
"""

import asyncio
import sqlite3
import time
from types import SimpleNamespace

from bot import views, views_conflicts
from bot.cogs.event_types import describe_event_type
from bot.db import Database
from bot.logic import COMPO_STANDARD, COMPO_SUPPORT
from bot.views import SignupView
from bot.views_conflicts import (
    ClearOtherSignupsView,
    LeaveOtherRunsView,
    SwitchRunView,
)

GUILD = 1
CHANNEL = 2


async def _make_event(
    db, message_id: int, title: str, activity: str = "Raid", *, size: int = 5
):
    await db.create_event(
        message_id=message_id,
        channel_id=CHANNEL,
        guild_id=GUILD,
        creator_id=4,
        creator_name="Seia",
        title=title,
        activity=activity,
        compo=COMPO_STANDARD if size == 5 else COMPO_SUPPORT,
        size=size,
        starts_at=int(time.time()) + 7200,
        status="open",
    )
    return await db.get_event(message_id)


def _fake_channel():
    sent = []

    async def send(content=None, **_kwargs):
        sent.append(content)

    return SimpleNamespace(id=CHANNEL, send=send, sent=sent)


def _fake_interaction(client, user_id: int, message_id: int, name: str | None = None):
    replies = []
    edits = []
    followups = []

    async def send_message(content=None, **kwargs):
        replies.append({"content": content, **kwargs})

    async def edit_message(content=None, **kwargs):
        edits.append({"content": content, **kwargs})

    async def followup_send(content=None, **kwargs):
        followups.append({"content": content, **kwargs})

    return SimpleNamespace(
        client=client,
        guild=None,
        guild_id=GUILD,
        user=SimpleNamespace(
            id=user_id,
            display_name=name or f"Player{user_id}",
            mention=f"<@{user_id}>",
        ),
        message=SimpleNamespace(id=message_id, content=""),
        response=SimpleNamespace(send_message=send_message, edit_message=edit_message),
        followup=SimpleNamespace(send=followup_send),
        replies=replies,
        edits=edits,
        followups=followups,
    )


def test_single_signup_flag_persists_and_migrates_old_db(tmp_path):
    path = str(tmp_path / "legacy.db")
    old = sqlite3.connect(path)
    old.execute(
        """CREATE TABLE event_types (
               guild_id INTEGER NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
               position INTEGER NOT NULL, role_id INTEGER, emoji TEXT,
               staff_only INTEGER NOT NULL DEFAULT 0,
               class_check INTEGER NOT NULL DEFAULT 1,
               PRIMARY KEY (guild_id, name))"""
    )
    old.execute(
        "INSERT INTO event_types (guild_id, name, position) VALUES (1, 'Raid', 0)"
    )
    old.commit()
    old.close()

    async def go():
        db = Database(path)
        await db.connect()
        try:
            default_val = await db.event_is_single_signup(1, "Raid")
            await db.upsert_event_type(1, "Raid", single_signup=True)
            enabled = await db.event_is_single_signup(1, "Raid")
            # Editing another field leaves single_signup intact.
            await db.upsert_event_type(1, "Raid", emoji="🐉")
            still_enabled = await db.event_is_single_signup(1, "Raid")
            row = await db.get_event_type(1, "Raid")
            return default_val, enabled, still_enabled, describe_event_type(row, "en")
        finally:
            await db.close()

    default_val, enabled, still_enabled, desc = asyncio.run(go())
    assert (default_val, enabled, still_enabled) == (False, True, True)
    assert "One sign-up at a time" in desc


def test_joining_second_open_raid_shows_heads_up_and_1tap_leave_button(
    tmp_path, monkeypatch
):
    refreshed = []

    async def fake_refresh(_client, event):
        refreshed.append(event["message_id"])

    monkeypatch.setattr(views, "refresh_event_message", fake_refresh)
    monkeypatch.setattr(views_conflicts, "refresh_event_message", fake_refresh)

    async def go():
        db = Database(str(tmp_path / "heads_up.db"))
        await db.connect()
        try:
            await _make_event(db, 101, "Ludra Friday")
            await _make_event(db, 102, "Ludra Saturday")
            await db.add_character(GUILD, 10, "Luscious", "Templar", "tank")
            # Player 10 takes the tank seat on Friday; Player 11 waitlists tank.
            await db.upsert_signup(101, 10, "Luscious", "tank", 1.0)
            await db.upsert_signup(101, 11, "BackupTank", "tank", 2.0)

            chan = _fake_channel()
            client = SimpleNamespace(
                db=db, get_channel=lambda _id: chan, get_guild=lambda _id: None
            )
            ix = _fake_interaction(client, 10, 102, "Luscious")
            await SignupView("en").tank_button.callback(ix)

            assert len(ix.replies) == 1
            reply = ix.replies[0]
            assert "Ludra Friday" in reply["content"]
            assert isinstance(reply["view"], LeaveOtherRunsView)

            # Tap the 1-tap "Leave other Raid run(s)" button.
            btn = reply["view"].children[0]
            btn_ix = _fake_interaction(client, 10, 999, "Luscious")
            await btn.callback(btn_ix)

            fri_ids = [s["user_id"] for s in await db.get_signups(101)]
            sat_ids = [s["user_id"] for s in await db.get_signups(102)]
            return fri_ids, sat_ids, btn_ix.edits, chan.sent
        finally:
            await db.close()

    fri_ids, sat_ids, edits, announced = asyncio.run(go())
    assert fri_ids == [11]  # Player 10 left Friday; Player 11 remains
    assert sat_ids == [10]  # Player 10 stayed on Saturday
    assert 101 in refreshed and 102 in refreshed
    assert "Ludra Friday" in edits[0]["content"]
    # Waitlisted tank Player 11 was promoted and pinged!
    assert any("<@11>" in msg for msg in announced)


def test_single_signup_blocks_double_booking_and_offers_1tap_switch(
    tmp_path, monkeypatch
):
    refreshed = []

    async def fake_refresh(_client, event):
        refreshed.append(event["message_id"])

    monkeypatch.setattr(views, "refresh_event_message", fake_refresh)
    monkeypatch.setattr(views_conflicts, "refresh_event_message", fake_refresh)

    async def go():
        db = Database(str(tmp_path / "single.db"))
        await db.connect()
        try:
            await db.upsert_event_type(GUILD, "Raid", single_signup=True)
            await _make_event(db, 201, "Ludra Wednesday")
            await _make_event(db, 202, "Ludra Friday")
            await db.add_character(GUILD, 10, "VynNii", "Sorcerer", "dps")
            await db.upsert_signup(201, 10, "VynNii", "dps", 1.0)
            await db.upsert_signup(201, 11, "Dps2", "dps", 2.0)
            await db.upsert_signup(201, 12, "Dps3", "dps", 3.0)
            await db.upsert_signup(201, 13, "WaitDps", "dps", 4.0)

            chan = _fake_channel()
            client = SimpleNamespace(
                db=db, get_channel=lambda _id: chan, get_guild=lambda _id: None
            )
            ix = _fake_interaction(client, 10, 202, "VynNii")
            await SignupView("en").dps_button.callback(ix)

            # Not double-booked yet! Offered SwitchRunView instead.
            assert await db.get_signup(202, 10) is None
            assert await db.get_signup(201, 10) is not None
            reply = ix.replies[0]
            assert isinstance(reply["view"], SwitchRunView)
            assert "Ludra Wednesday" in reply["content"]

            # Tap "Switch to this run".
            switch_btn = reply["view"].children[0]
            switch_ix = _fake_interaction(client, 10, 999, "VynNii")
            await switch_btn.callback(switch_ix)

            wed_ids = [s["user_id"] for s in await db.get_signups(201)]
            fri_ids = [s["user_id"] for s in await db.get_signups(202)]
            return wed_ids, fri_ids, switch_ix.edits, chan.sent
        finally:
            await db.close()

    wed_ids, fri_ids, edits, announced = asyncio.run(go())
    assert 10 not in wed_ids
    assert fri_ids == [10]
    assert "Ludra Wednesday" in edits[0]["content"]
    assert 201 in refreshed and 202 in refreshed
    # Waitlisted DPS Player 13 got promoted on Wednesday!
    assert any("<@13>" in msg for msg in announced)


def test_complete_event_offers_1tap_clear_for_cleared_players_on_other_sheets(
    tmp_path, monkeypatch
):
    refreshed = []
    deleted = []

    async def fake_refresh(_client, event):
        refreshed.append(event["message_id"])

    async def is_mod(_db, _user):
        return True

    monkeypatch.setattr(views, "refresh_event_message", fake_refresh)
    monkeypatch.setattr(views_conflicts, "refresh_event_message", fake_refresh)
    monkeypatch.setattr(views, "member_is_moderator", is_mod)

    async def go():
        db = Database(str(tmp_path / "complete_clear.db"))
        await db.connect()
        try:
            await _make_event(db, 301, "Ludra Wednesday")
            await _make_event(db, 302, "Ludra Friday")
            await _make_event(db, 303, "Ludra Saturday")

            # Players 10 & 11 cleared on Wednesday, and are also on Friday/Sat.
            await db.upsert_signup(301, 10, "Luscious", "tank", 1.0)
            await db.upsert_signup(301, 11, "VynNii", "dps", 2.0)

            await db.upsert_signup(302, 10, "Luscious", "tank", 1.0)
            await db.upsert_signup(302, 20, "WaitingTank", "tank", 2.0)
            await db.upsert_signup(302, 11, "VynNii", "dps", 3.0)

            await db.upsert_signup(303, 11, "VynNii", "dps", 1.0)
            await db.upsert_signup(303, 30, "OtherDps", "dps", 2.0)

            chan = _fake_channel()

            async def fake_delete_listing(ev):
                deleted.append(ev["message_id"])
                await db.delete_event(ev["message_id"])

            groups_cog = SimpleNamespace(delete_event_listing=fake_delete_listing)
            client = SimpleNamespace(
                db=db,
                get_channel=lambda _id: chan,
                get_guild=lambda _id: None,
                get_cog=lambda _name: groups_cog,
            )

            # Officer completes Wednesday raid from the staff drawer.
            ix = _fake_interaction(client, 4, 301, "Seia")
            ev_wed = await db.get_event(301)
            await SignupView("en")._complete_event(ix, ev_wed, "en", from_drawer=True)

            assert deleted == [301]
            edit = ix.edits[0]
            assert "2 cleared player(s)" in edit["content"]
            assert "Ludra Friday" in edit["content"]
            assert "Ludra Saturday" in edit["content"]
            assert isinstance(edit["view"], ClearOtherSignupsView)

            # Officer taps "Clear them from other Raid runs".
            clear_btn = edit["view"].children[0]
            clear_ix = _fake_interaction(client, 4, 999, "Seia")
            await clear_btn.callback(clear_ix)

            fri_ids = [s["user_id"] for s in await db.get_signups(302)]
            sat_ids = [s["user_id"] for s in await db.get_signups(303)]
            return fri_ids, sat_ids, clear_ix.edits, chan.sent
        finally:
            await db.close()

    fri_ids, sat_ids, clear_edits, announced = asyncio.run(go())
    assert fri_ids == [20]  # Both cleared players removed; WaitingTank stays
    assert sat_ids == [30]  # VynNii removed; OtherDps stays
    assert 302 in refreshed and 303 in refreshed
    assert "3 sign-up(s)" in clear_edits[0]["content"]
    # WaitingTank (20) got promoted on Friday and pinged!
    assert any("<@20>" in msg for msg in announced)
