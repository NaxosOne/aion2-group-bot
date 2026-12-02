"""The column post: one row of buttons, columns that always fit, and moving
an event that is stuck as an older card onto a fresh column post.

Run: pytest
"""

import asyncio
import re
from types import SimpleNamespace

import discord
import pytest

from bot import actions, views_common
from bot.cogs import panel
from bot.db import Database
from bot.embeds import build_event_embed
from bot.event_layout import EventLayoutView
from bot.logic import COMPO_STANDARD
from bot.views import SignupView
from bot.views_common import (
    deliver_event_post,
    is_layout_card,
    post_is_card,
    refresh_event_message,
)

OLD_ID, NEW_ID = 100, 555
CLASSES = (
    "Gladiator",
    "Templar",
    "Assassin",
    "Ranger",
    "Sorcerer",
    "Spiritmaster",
    "Cleric",
    "Chanter",
)


class _Emoji:
    """A server emoji as discord.py renders it in text: <:Name:id>."""

    available = True

    def __init__(self, name, emoji_id):
        self.name, self.id = name, emoji_id

    def __str__(self):
        return f"<:{self.name}:{self.id}>"


def _guild():
    return SimpleNamespace(
        emojis=[_Emoji(n, 1564537277982572000 + i) for i, n in enumerate(CLASSES)],
        get_thread=lambda _id: None,
    )


def _event(**overrides):
    base = {
        "message_id": OLD_ID,
        "channel_id": 2,
        "guild_id": 1,
        "creator_id": 4,
        "creator_name": "Seia",
        "title": "Ludra Wednesday",
        "activity": "Raid",
        "description": None,
        "compo": COMPO_STANDARD,
        "size": 10,
        "starts_at": None,
        "status": "open",
        "groups": 1,
        "emoji": None,
    }
    return {**base, **overrides}


def _signup(user_id, role, char_class=None, char_name=None):
    return {
        "user_id": 100000000000000000 + user_id,
        "role": role,
        "display_name": f"u{user_id}",
        "char_name": char_name,
        "char_class": char_class,
    }


def _http_error(status):
    return discord.HTTPException(
        SimpleNamespace(status=status, reason="nope"), "refused"
    )


def _row_ids(view):
    return [[c["custom_id"] for c in row["components"]] for row in view.to_components()]


# ----- Buttons: together, in one row -----


def test_a_post_shows_one_row_of_buttons_with_staff_tools_behind_the_gear():
    async def build():
        return SignupView("en", COMPO_STANDARD)

    view = asyncio.run(build())
    assert _row_ids(view) == [
        ["aion2:tank", "aion2:heal", "aion2:dps", "aion2:leave", "aion2:staff"]
    ]


def _sent_buttons(event, signups):
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)

    async def go():
        await deliver_event_post(send, event, signups, {}, "en", first=True)

    asyncio.run(go())
    return [c for c in sent[0]["view"].children]


def test_the_role_buttons_show_live_counts_in_column_order():
    signups = [_signup(1, "tank", "Templar"), _signup(2, "tank", "Gladiator")]
    signups += [_signup(3, "heal", "Cleric")]
    tank, heal, dps, leave, gear = _sent_buttons(_event(), signups)
    # Same left-to-right order as the Tank / Heal / DPS columns above them.
    assert [b.custom_id for b in (tank, heal, dps)] == [
        "aion2:tank",
        "aion2:heal",
        "aion2:dps",
    ]
    assert tank.label == "Tank · waitlist"
    assert tank.style is discord.ButtonStyle.secondary  # full: grey
    assert heal.label == "Heal · 1 open"
    assert heal.style is discord.ButtonStyle.success
    assert dps.label == "DPS · 6 open"
    assert dps.style is discord.ButtonStyle.danger
    assert (leave.custom_id, gear.custom_id) == ("aion2:leave", "aion2:staff")


def test_a_support_party_button_says_support_with_its_count():
    _tank, heal, *_ = _sent_buttons(_event(compo="support"), [])
    assert heal.label == "Support · 4 open"


def test_buttons_wear_the_bots_role_icons(monkeypatch):
    from bot.utils import app_emojis

    shield = discord.PartialEmoji(name="kk_tank", id=1400000000000000001)
    monkeypatch.setattr(app_emojis, "_ROLE_ICONS", {"tank": shield})
    tank, *_ = _sent_buttons(_event(), [])
    assert tank.emoji.id == shield.id
    # The column above it is headed by the button's colour.
    embed = build_event_embed(_event(), [], {}, "en")
    assert embed.fields[0].name.startswith("🟦 TANK")


def test_the_startup_view_still_answers_every_button_on_older_posts():
    async def build():
        return SignupView(all_handlers=True)

    view = asyncio.run(build())
    assert {c.custom_id for c in view.children} == {
        "aion2:tank",
        "aion2:heal",
        "aion2:dps",
        "aion2:leave",
        "aion2:staff",
        "aion2:done",
        "aion2:cancel",
        "aion2:edit",
        "aion2:queue",
    }


# ----- Columns: three side by side, and never too long for Discord -----


def test_a_role_event_is_three_inline_columns_with_the_servers_class_icons():
    signups = [
        _signup(1, "tank", "Templar", "Kael"),
        _signup(2, "heal", "Cleric", "Nori"),
        _signup(3, "dps", "Gladiator", "Gwen"),
    ]
    embed = build_event_embed(_event(), signups, {}, "en", guild=_guild())
    columns = embed.fields[:3]
    assert [f.inline for f in columns] == [True, True, True]
    assert [f.name for f in columns] == [
        "🟦 TANK · 1/2",
        "🟩 HEAL · 1/2",
        "🟥 DPS · 1/6",
    ]
    # The server's icon leads the line and says the class on its own.
    assert columns[0].value.startswith("<:Templar:")
    assert "<@100000000000000001> · Kael" in columns[0].value
    assert "*Templar*" not in columns[0].value
    assert "<:Cleric:" in columns[1].value
    assert "<:Gladiator:" in columns[2].value


@pytest.mark.parametrize("size", [5, 10, 25, 50, 100])
def test_a_full_roster_with_server_icons_always_fits_and_hides_nobody(size):
    """A server icon costs ~35 characters a player; a full 15-seat DPS column
    written out in full is past Discord's 1024, which would fail the post."""
    guild = _guild()
    slots = {5: (1, 1, 3), 10: (2, 2, 6), 25: (5, 5, 15)}.get(
        size, (size // 5, size // 5, size * 3 // 5)
    )
    signups, user = [], 0
    for role, count in zip(("tank", "heal", "dps"), slots, strict=True):
        for _ in range(count + 3):  # three extra per role land on the waitlist
            user += 1
            signups.append(
                _signup(
                    user, role, CLASSES[user % 8], "Averyveryverylongname" + "x" * 11
                )
            )
    embed = build_event_embed(_event(size=size), signups, {}, "en", guild=guild)

    assert len(embed) <= 6000
    for field in embed.fields:
        assert len(field.value) <= 1024
        # Nothing is cut through the middle of an icon or a mention.
        assert not re.search(r"<[^>\n]*$", field.value)
    columns = "\n".join(f.value for f in embed.fields[:3])
    if size <= 25:
        seated = [x for x in columns.split("\n") if "<@" in x and "⏳" not in x]
        assert len(seated) == sum(slots)  # every seated player is listed
        # ...and the three extra per role wait under their own column.
        assert columns.count("⏳") == 9


def test_a_short_roster_is_written_out_in_full():
    signups = [_signup(1, "dps", "Sorcerer", "Mira")]
    embed = build_event_embed(_event(), signups, {}, "en", guild=_guild())
    dps = embed.fields[2].value
    assert dps.startswith("<:Sorcerer:") and dps.split("\n")[0].endswith(" · Mira")
    assert dps.count("♡") == 5  # one line per open seat while there is room


def _open_party(count, name="Charname"):
    return [
        _signup(i, ("tank", "heal", "dps")[i % 3], CLASSES[i % 8], f"{name}{i:02d}")
        for i in range(1, count + 1)
    ]


def test_a_small_open_party_is_still_one_list():
    embed = build_event_embed(
        _event(compo="open", size=10), _open_party(6), {}, "en", guild=_guild()
    )
    (party,) = embed.fields
    assert party.inline is False and party.value.count("<@") == 6


@pytest.mark.parametrize("name", ["Charname", "Averyveryverylongcharactername"])
def test_a_full_open_25_shows_all_25_in_columns_instead_of_hiding_half(name):
    """One field holds 1024 characters: about 12 players with server icons."""
    signups = _open_party(28, name)  # 25 seated, 3 waiting
    embed = build_event_embed(
        _event(compo="open", size=25), signups, {}, "en", guild=_guild()
    )
    columns, waitlist = embed.fields[:-1], embed.fields[-1]
    assert len(columns) == 3 and all(f.inline for f in columns)
    assert columns[0].name.endswith("(25/25)")
    assert sum(f.value.count("<@") for f in columns) == 25
    assert waitlist.value.count("<@") == 3
    assert len(embed) <= 6000
    for field in embed.fields:
        assert len(field.value.encode("utf-16-le")) // 2 <= 1024
        assert "…" not in field.value


def test_a_long_queue_lists_everyone_rather_than_cutting_people_off():
    signups = [_signup(i, "dps", "Spiritmaster", f"Charname{i:02d}") for i in range(24)]
    embed = build_event_embed(_event(), signups, {}, "en", guild=_guild())
    dps = embed.fields[2].value
    assert dps.count("<@") == 24  # 6 seated + 18 waiting
    assert dps.count("⏳") == 18 and "⏳ 18. " in dps
    assert "👻" not in dps and "…" not in dps
    assert len(dps.encode("utf-16-le")) // 2 <= 1024


def test_a_short_queue_keeps_the_server_icons():
    signups = [_signup(i, "dps", "Spiritmaster", f"Charname{i:02d}") for i in range(10)]
    embed = build_event_embed(_event(), signups, {}, "en", guild=_guild())
    dps = embed.fields[2].value
    assert "⏳ 1. <:Spiritmaster:" in dps and "⏳ 4. <:Spiritmaster:" in dps


def test_a_class_without_a_server_icon_always_keeps_its_name():
    from bot.embeds import _seat_line

    no_icons = SimpleNamespace(emojis=[])
    row = _signup(1, "dps", "Ranger", "Arrow")
    for level in range(3):
        assert "*Ranger*" in _seat_line(row, {}, no_icons, level)


# ----- Delivery: a card stays a card, an embed stays an embed -----


def test_only_a_message_with_the_card_flag_counts_as_a_card():
    card = SimpleNamespace(flags=SimpleNamespace(components_v2=True))
    embed_post = SimpleNamespace(flags=SimpleNamespace(components_v2=False))
    assert is_layout_card(card) is True
    assert is_layout_card(embed_post) is False
    assert is_layout_card(SimpleNamespace(id=1)) is None  # a partial message


def _deliver(action, **kwargs):
    async def go():
        return await deliver_event_post(action, _event(), [], {}, "en", **kwargs)

    return asyncio.run(go())


def test_a_click_only_tells_the_kind_of_post_when_it_came_from_that_post():
    from bot.views import _post_kind

    card = SimpleNamespace(id=OLD_ID, flags=SimpleNamespace(components_v2=True))
    other = SimpleNamespace(id=999, flags=SimpleNamespace(components_v2=False))
    assert _post_kind(SimpleNamespace(message=card), OLD_ID) is True
    # A click from a private picker or drawer says nothing about the post.
    assert _post_kind(SimpleNamespace(message=other), OLD_ID) is None
    assert _post_kind(SimpleNamespace(message=None), OLD_ID) is None


def test_a_known_card_is_redrawn_as_a_card_without_trying_the_embed():
    calls = []

    async def action(**kwargs):
        calls.append(kwargs)

    _deliver(action, layout_card=True)
    assert len(calls) == 1
    assert "embed" not in calls[0]
    assert isinstance(calls[0]["view"], EventLayoutView)


def test_a_known_embed_post_never_falls_back_to_a_card():
    async def action(**_kwargs):
        raise _http_error(400)

    with pytest.raises(discord.HTTPException):
        _deliver(action, layout_card=False)


def test_an_unknown_message_falls_back_to_the_card_only_when_discord_says_400():
    calls = []

    async def refuses_embed(**kwargs):
        calls.append(kwargs)
        if "embed" in kwargs:
            raise _http_error(400)

    _deliver(refuses_embed, layout_card=None)
    assert [("embed" in c) for c in calls] == [True, False]

    async def missing(**_kwargs):
        raise _http_error(404)

    with pytest.raises(discord.HTTPException):
        _deliver(missing, layout_card=None)


def test_what_a_post_is_gets_remembered_so_discord_is_asked_once():
    asked = []

    class _Chan:
        async def fetch_message(self, message_id):
            asked.append(message_id)
            return SimpleNamespace(flags=SimpleNamespace(components_v2=True))

    async def go():
        first = await post_is_card(_Chan(), 42)
        second = await post_is_card(_Chan(), 42)
        return first, second

    assert asyncio.run(go()) == (True, True)
    assert asked == [42]


def test_a_refresh_redraws_a_card_as_a_card_and_an_embed_as_an_embed(tmp_path):
    """Guessing from a refused edit could turn a column post into a card for
    good, so a refresh finds out what the message is before touching it."""
    edits = []

    class _Message:
        def __init__(self, message_id):
            self.id = message_id

        async def edit(self, **kwargs):
            edits.append((self.id, kwargs))

    class _Chan:
        guild = None

        async def fetch_message(self, message_id):
            return SimpleNamespace(
                flags=SimpleNamespace(components_v2=message_id == OLD_ID)
            )

        def get_partial_message(self, message_id):
            return _Message(message_id)

    async def scenario(db):
        await _seed(db)  # OLD_ID: a card
        await _seed(db, message_id=NEW_ID)  # NEW_ID: a column post
        client = SimpleNamespace(
            db=db, get_channel=lambda _id: _Chan(), get_guild=lambda _id: None
        )
        await refresh_event_message(client, await db.get_event(OLD_ID))
        await refresh_event_message(client, await db.get_event(NEW_ID))

    _db(tmp_path, scenario)
    (card_id, card), (embed_id, embed) = edits
    assert card_id == OLD_ID and isinstance(card["view"], EventLayoutView)
    assert "embed" not in card
    assert embed_id == NEW_ID and "embed" in embed


# ----- Moving an event to a new message -----


def _db(tmp_path, scenario):
    async def go():
        db = Database(str(tmp_path / "repost.db"))
        await db.connect()
        try:
            return await scenario(db)
        finally:
            await db.close()

    return asyncio.run(go())


async def _seed(db, message_id=OLD_ID, status="open"):
    fields = {k: v for k, v in _event().items() if k != "message_id"}
    fields["status"] = status
    await db.create_event(message_id=message_id, **fields)
    await db.upsert_signup(message_id, 11, "u11", "tank", 1.0)
    await db.upsert_signup(message_id, 12, "u12", "dps", 2.0)
    await db.upsert_signup(message_id, 13, "u13", "dps", 3.0)
    await db.set_signup_priorities(message_id, {13: 2, 12: 1})
    await db.set_rsvp(message_id, 11, "yes")
    await db.set_rsvp_prompt_id(message_id, 777)


async def _snapshot(db, message_id):
    event = await db.get_event(message_id)
    signups = [
        (s["user_id"], s["role"], s["joined_at"], s["priority"])
        for s in await db.get_signups(message_id)
    ]
    rsvps = [(r["user_id"], r["status"]) for r in await db.get_rsvps(message_id)]
    return (dict(event) if event else None), signups, rsvps


def test_rekeying_moves_the_event_its_queue_and_its_check_in_answers(tmp_path):
    async def scenario(db):
        await _seed(db)
        before = await _snapshot(db, OLD_ID)
        await db.rekey_event(OLD_ID, NEW_ID)
        return before, await _snapshot(db, OLD_ID), await _snapshot(db, NEW_ID)

    before, old, new = _db(tmp_path, scenario)
    assert old == (None, [], [])
    assert new[0] == {**before[0], "message_id": NEW_ID}
    assert new[0]["rsvp_prompt_id"] == 777
    assert new[1] == before[1]  # same people, same order, same priorities
    assert new[2] == before[2]


def test_a_failed_rekey_leaves_the_event_whole_on_its_old_message(tmp_path):
    async def scenario(db):
        await _seed(db)
        await _seed(db, message_id=NEW_ID)  # the target id is already an event
        before = await _snapshot(db, OLD_ID)
        with pytest.raises(Exception):  # noqa: B017 - any sqlite error
            await db.rekey_event(OLD_ID, NEW_ID)
        # The connection is still usable and nothing moved.
        await db.set_rsvp(OLD_ID, 12, "no")
        after = await _snapshot(db, OLD_ID)
        return before, after

    before, after = _db(tmp_path, scenario)
    assert after[0] == before[0]
    assert after[1] == before[1]


def test_a_sign_up_written_under_the_old_message_follows_the_event(tmp_path):
    """A click already in flight when the event moved still writes with the
    old id; nobody who was told "you're in" may be dropped."""

    async def scenario(db):
        await _seed(db)
        await db.rekey_event(OLD_ID, NEW_ID)
        await db.upsert_signup(OLD_ID, 14, "u14", "dps", 4.0)  # the late click
        await db.upsert_signup(OLD_ID, 11, "u11", "dps", 5.0)  # already moved
        await db.set_rsvp(OLD_ID, 14, "yes")
        await db.adopt_stragglers(OLD_ID, NEW_ID)
        return await _snapshot(db, OLD_ID), await _snapshot(db, NEW_ID)

    old, new = _db(tmp_path, scenario)
    assert old == (None, [], [])
    roles = {user: role for user, role, _joined, _priority in new[1]}
    assert roles == {11: "tank", 12: "dps", 13: "dps", 14: "dps"}
    assert (14, "yes") in new[2]


class _Thread(discord.Thread):
    """Passes isinstance(…, discord.Thread) without Discord behind it."""

    def __init__(self, archived=False):  # noqa: D107 - no super().__init__ on purpose
        self._archived, self.notes = archived, []

    @property
    def archived(self):
        return self._archived

    async def send(self, content, **kwargs):
        self.notes.append((content, kwargs))


class _Posted:
    def __init__(self, channel, message_id):
        self.channel, self.id = channel, message_id
        self.jump_url = f"https://discord.com/channels/1/2/{message_id}"
        self.deleted = False

    async def delete(self):
        self.deleted = True
        self.channel.deleted.append(self.id)

    async def edit(self, **kwargs):
        self.channel.edits.append((self.id, kwargs))

    async def create_thread(self, **kwargs):
        self.channel.threads_opened.append(kwargs)
        return _Thread()


class _Channel:
    def __init__(self, thread=None):
        self.sent, self.deleted, self.threads_opened = [], [], []
        self.edits = []
        self.guild = SimpleNamespace(
            emojis=[], get_thread=lambda _id: thread, id=1, preferred_locale="en-US"
        )
        self.new = _Posted(self, NEW_ID)

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return self.new

    def get_partial_message(self, message_id):
        return _Posted(self, message_id)


def _client(db, channel, fetched=None):
    async def fetch_channel(_id):
        if fetched is None:
            raise _http_error(404)
        return fetched

    return SimpleNamespace(
        db=db,
        get_channel=lambda _id: channel,
        get_guild=lambda _id: channel.guild,
        fetch_channel=fetch_channel,
    )


def test_reposting_moves_everything_to_a_column_post_and_pings_nobody(tmp_path):
    thread = _Thread()
    channel = _Channel(thread)

    async def scenario(db):
        await _seed(db)
        before = await _snapshot(db, OLD_ID)
        result = await actions.repost_event(
            _client(db, channel), await db.get_event(OLD_ID)
        )
        return before, result, await _snapshot(db, OLD_ID), await _snapshot(db, NEW_ID)

    before, result, old, new = _db(tmp_path, scenario)
    message = result.message
    assert message is channel.new and result.old_deleted is True
    (sent,) = channel.sent
    assert sent["content"] is None
    assert sent["silent"] is True  # no notification either
    mentions = sent["allowed_mentions"]
    assert not (mentions.everyone or mentions.users or mentions.roles)
    assert len(sent["embed"].fields) == 3  # the three role columns
    assert _row_ids(sent["view"]) == [
        ["aion2:tank", "aion2:heal", "aion2:dps", "aion2:leave", "aion2:staff"]
    ]
    assert old == (None, [], [])
    assert new[1] == before[1] and new[2] == before[2]
    assert channel.deleted == [OLD_ID]  # the old card is gone
    # The new post is redrawn once at the end, as an embed, to pick up anyone
    # who joined or left while the move was under way.
    ((edited_id, edit),) = channel.edits
    assert edited_id == NEW_ID and "embed" in edit
    # One thread per event: the old chat is told where the sign-up went.
    assert channel.threads_opened == []
    ((note, kwargs),) = thread.notes
    assert message.jump_url in note
    quiet = kwargs["allowed_mentions"]
    assert not (quiet.everyone or quiet.users or quiet.roles)
    assert kwargs["silent"] is True


def test_the_old_post_is_deleted_only_after_the_event_has_left_it(tmp_path):
    """Deleting an open event's message cancels the event (the bot treats it
    as an officer removing the post), so the order is what keeps it alive."""
    seen = []

    async def scenario(db):
        await _seed(db)
        channel = _Channel()

        class _Old(_Posted):
            async def delete(self):
                seen.append(await db.get_event(OLD_ID))
                await super().delete()

        channel.get_partial_message = lambda message_id: _Old(channel, message_id)
        await actions.repost_event(_client(db, channel), await db.get_event(OLD_ID))
        return await db.get_event(NEW_ID)

    moved = _db(tmp_path, scenario)
    assert seen == [None]  # nothing pointed at the old message any more
    assert moved["status"] == "open"


def test_an_old_post_that_cannot_be_deleted_is_reported(tmp_path):
    async def scenario(db):
        await _seed(db)
        channel = _Channel()

        class _Stuck(_Posted):
            async def delete(self):
                raise _http_error(403)

        channel.get_partial_message = lambda message_id: _Stuck(channel, message_id)
        return await actions.repost_event(
            _client(db, channel), await db.get_event(OLD_ID)
        )

    result = _db(tmp_path, scenario)
    assert result.old_deleted is False


def test_an_event_closed_while_it_was_being_reposted_stays_closed(tmp_path):
    channel = _Channel()

    async def scenario(db):
        await _seed(db)
        event = await db.get_event(OLD_ID)
        real_send = channel.send

        async def send_then_complete(**kwargs):
            sent = await real_send(**kwargs)
            await db.set_status(OLD_ID, "done")  # an officer pressed Complete
            return sent

        channel.send = send_then_complete
        result = await actions.repost_event(_client(db, channel), event)
        return result, await db.get_event(OLD_ID), await db.get_event(NEW_ID)

    result, old, new = _db(tmp_path, scenario)
    assert result is None
    assert old["status"] == "done" and new is None
    assert channel.new.deleted is True and OLD_ID not in channel.deleted


def test_an_event_that_never_had_a_thread_gets_one_on_its_new_post(tmp_path):
    channel = _Channel(thread=None)

    async def scenario(db):
        await _seed(db)
        await actions.repost_event(_client(db, channel), await db.get_event(OLD_ID))

    _db(tmp_path, scenario)
    assert len(channel.threads_opened) == 1


def test_an_archived_thread_is_left_asleep(tmp_path):
    archived = _Thread(archived=True)
    channel = _Channel(thread=None)

    async def scenario(db):
        await _seed(db)
        await actions.repost_event(
            _client(db, channel, fetched=archived), await db.get_event(OLD_ID)
        )

    _db(tmp_path, scenario)
    assert archived.notes == [] and channel.threads_opened == []


def test_a_failed_move_takes_the_new_post_down_and_keeps_the_old_one(tmp_path):
    channel = _Channel()

    async def scenario(db):
        await _seed(db)
        await _seed(db, message_id=NEW_ID)  # makes the re-key collide
        before = await _snapshot(db, OLD_ID)
        with pytest.raises(Exception):  # noqa: B017
            await actions.repost_event(_client(db, channel), await db.get_event(OLD_ID))
        return before, await _snapshot(db, OLD_ID)

    before, after = _db(tmp_path, scenario)
    assert after == before
    assert channel.new.deleted is True
    assert OLD_ID not in channel.deleted  # the old card is still the live post


def test_a_closed_event_is_not_reposted(tmp_path):
    channel = _Channel()

    async def scenario(db):
        await _seed(db, status="done")
        return await actions.repost_event(
            _client(db, channel), await db.get_event(OLD_ID)
        )

    assert _db(tmp_path, scenario) is None
    assert channel.sent == [] and channel.deleted == []


# ----- /redeploy: cards are reposted, column posts are refreshed in place -----


def test_redeploy_reposts_cards_and_refreshes_everything_else(tmp_path, monkeypatch):
    flags = {
        30: SimpleNamespace(components_v2=True),  # an older card
        20: SimpleNamespace(components_v2=True),  # an older card, posted first
        11: SimpleNamespace(components_v2=False),  # already a column post
        40: SimpleNamespace(components_v2=True),  # a card whose run has started
    }
    moved, refreshed, replies = [], [], []

    class _Chan:
        async def fetch_message(self, message_id):
            if message_id == 12:
                raise _http_error(404)  # the post was deleted by hand
            return SimpleNamespace(flags=flags[message_id])

    async def fake_repost(_client, event):
        moved.append(event["message_id"])
        return actions.Reposted(object(), old_deleted=event["message_id"] != 30)

    async def fake_refresh(_client, event, *, include_view=False):
        if event["message_id"] == 12:
            raise _http_error(404)
        refreshed.append((event["message_id"], include_view))

    async def is_admin(_db, _user):
        return True

    monkeypatch.setattr(panel, "repost_event", fake_repost)
    monkeypatch.setattr(panel, "refresh_event_message", fake_refresh)
    monkeypatch.setattr(panel, "member_is_admin", is_admin)

    async def scenario(db):
        fields = {k: v for k, v in _event().items() if k != "message_id"}
        for message_id in (30, 20, 11, 12):
            await db.create_event(message_id=message_id, **fields)
        await db.create_event(message_id=40, **{**fields, "starts_at": 1})
        bot = SimpleNamespace(db=db, get_channel=lambda _id: _Chan())

        async def defer(**_):
            pass

        async def followup_send(content, **_):
            replies.append(content)

        interaction = SimpleNamespace(
            guild=None,
            guild_id=1,
            user=SimpleNamespace(id=4),
            response=SimpleNamespace(defer=defer),
            followup=SimpleNamespace(send=followup_send),
        )
        await panel.Panel.redeploy.callback(panel.Panel(bot), interaction)

    _db(tmp_path, scenario)
    assert moved == [20, 30]  # oldest first, so they keep their order
    assert refreshed == [(11, True), (40, True)]
    (report,) = replies
    assert "2 event(s) refreshed" in report
    assert "2 older event post(s) were posted again" in report
    assert "https://discord.com/channels/1/2/30" in report  # could not be deleted
    assert "/2/20" not in report


def test_views_common_exports_the_shared_lock_registry():
    # The repost takes the same per-event lock as joining and leaving.
    assert actions.EVENT_LOCKS is views_common.EVENT_LOCKS
