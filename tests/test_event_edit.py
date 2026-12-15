"""Pure helpers and modal flow behind editing a posted event. Run: pytest"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from bot import config, views_edit
from bot.db import Database
from bot.utils.time_parse import (
    format_when_for_edit,
    parse_when,
    should_rearm_after_reschedule,
)

TZ = ZoneInfo("Europe/Paris")
LA_TZ = ZoneInfo("America/Los_Angeles")


def test_format_when_for_edit_roundtrips_through_parse_when():
    # What we prefill into the edit modal must parse back to the same instant.
    now = datetime(2026, 9, 1, 12, 0, tzinfo=TZ)
    moment = datetime(2026, 9, 15, 21, 0, tzinfo=TZ)
    starts_at = int(moment.timestamp())
    text = format_when_for_edit(starts_at, TZ, now=now)
    assert text == "Sep 15 21:00"
    parsed = parse_when(text, TZ, now=now)
    assert int(parsed.timestamp()) == starts_at


def test_format_when_for_edit_is_unambiguous_in_pacific_and_cross_year():
    now = datetime(2026, 12, 5, 17, 0, tzinfo=LA_TZ)
    dec6 = int(datetime(2026, 12, 6, 20, 0, tzinfo=LA_TZ).timestamp())
    text = format_when_for_edit(dec6, LA_TZ, lang="en", now=now)
    assert text == "Dec 6 8:00pm"
    assert int(parse_when(text, LA_TZ, now=now).timestamp()) == dec6

    # Next-year dates include the year so round-tripping never loses it.
    next_year = int(datetime(2027, 10, 1, 20, 0, tzinfo=LA_TZ).timestamp())
    text_ny = format_when_for_edit(next_year, LA_TZ, lang="en", now=now)
    assert text_ny == "Oct 1 2027 8:00pm"
    assert int(parse_when(text_ny, LA_TZ, now=now).timestamp()) == next_year

    # French keeps DD/MM HH:MM.
    fr_text = format_when_for_edit(dec6, LA_TZ, lang="fr", now=now)
    assert fr_text == "06/12 20:00"
    assert int(parse_when(fr_text, LA_TZ, now=now, lang="fr").timestamp()) == dec6


def test_edit_modal_keeps_past_start_when_untouched_and_renames_thread(
    tmp_path, monkeypatch
):
    """Editing title/description of an already-started run must not jump a year."""
    monkeypatch.setattr(config, "TIMEZONE", LA_TZ)
    refreshed = []
    renamed = []

    async def fake_refresh(_client, event):
        refreshed.append(event["message_id"])

    async def fake_rename(_client, guild_id, message_id, new_title):
        renamed.append((guild_id, message_id, new_title))

    monkeypatch.setattr(views_edit, "refresh_event_message", fake_refresh)
    monkeypatch.setattr(views_edit, "rename_event_thread", fake_rename)

    async def go():
        db = Database(str(tmp_path / "edit.db"))
        await db.connect()
        try:
            past_start = int(datetime(2026, 12, 5, 17, 0, tzinfo=LA_TZ).timestamp())
            await db.create_event(
                message_id=50,
                channel_id=10,
                guild_id=1,
                creator_id=4,
                creator_name="Gwen",
                title="Event Raid",
                activity="Raid",
                compo="standard",
                size=10,
                starts_at=past_start,
                status="open",
            )
            event = await db.get_event(50)
            modal = views_edit.EventEditModal(event, "en")
            # Change title only; leave `when` as prefilled.
            modal.event_title._value = "Event Raid Sunday"
            modal.when._value = modal._initial_when
            modal.description._value = "Updated note"
            replies = []

            async def send_message(content, **_):
                replies.append(content)

            ix = SimpleNamespace(
                client=SimpleNamespace(db=db),
                response=SimpleNamespace(send_message=send_message),
            )
            await modal.on_submit(ix)
            updated = await db.get_event(50)
            return updated, replies
        finally:
            await db.close()

    updated, replies = asyncio.run(go())
    assert updated["title"] == "Event Raid Sunday"
    assert updated["starts_at"] == int(
        datetime(2026, 12, 5, 17, 0, tzinfo=LA_TZ).timestamp()
    )
    assert f"<t:{updated['starts_at']}:F>" in replies[0]
    assert refreshed == [50]
    assert renamed == [(1, 50, "Event Raid Sunday")]


def test_format_when_for_edit_none_is_empty():
    # No schedule prefills an empty field, which the handler reads as "no time".
    assert format_when_for_edit(None, TZ) == ""


def test_rearm_when_rescheduled_to_a_future_time():
    assert should_rearm_after_reschedule(100, 5000, now_ts=1000) is True


def test_rearm_when_moved_earlier_but_still_future():
    # Pulling an event forward still needs the reminder recomputed.
    assert should_rearm_after_reschedule(9000, 3000, now_ts=1000) is True


def test_no_rearm_when_time_is_unchanged():
    assert should_rearm_after_reschedule(5000, 5000, now_ts=1000) is False


def test_no_rearm_when_schedule_is_cleared():
    assert should_rearm_after_reschedule(5000, None, now_ts=1000) is False


def test_no_rearm_when_new_time_is_in_the_past():
    assert should_rearm_after_reschedule(100, 500, now_ts=1000) is False
