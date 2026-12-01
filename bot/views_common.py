"""Shared event-view helpers: live-roster delivery, refresh, and character options."""

import asyncio
import logging
from collections import defaultdict

import discord

from . import i18n
from .embeds import ROLE_LABEL, build_event_embed
from .event_layout import MAX_OTHER_RUNS, EventLayoutView
from .logic import assign
from .utils import app_emojis

log = logging.getLogger(__name__)

# One lock per event message. Joining, leaving, switching roles, answering the
# check-in and the timed seat hand-over each read the party, change the
# database and compare the result across several awaits; taking this lock
# around that keeps concurrent clicks from double-promoting anyone.
EVENT_LOCKS: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


async def fetch_other_open_runs(
    db,
    guild_id: int,
    exclude_message_id: int | None = None,
    *,
    limit: int = MAX_OTHER_RUNS,
) -> list[tuple[str, str, int]]:
    """(title, jump_url, open_spots) for up to `limit` other open guild events."""
    events = await db.get_open_events(guild_id)
    others = [
        ev
        for ev in events
        if exclude_message_id is None or ev["message_id"] != exclude_message_id
    ]
    others.sort(key=lambda ev: ev["message_id"], reverse=True)
    result: list[tuple[str, str, int]] = []
    for ev in others[:limit]:
        signups = await db.get_signups(ev["message_id"])
        party, _waitlist = assign(ev["compo"], ev["size"], signups)
        open_spots = max(0, ev["size"] - len(party))
        url = (
            f"https://discord.com/channels/{ev['guild_id']}/"
            f"{ev['channel_id']}/{ev['message_id']}"
        )
        result.append((ev["title"], url, open_spots))
    return result


def build_event_layout(
    event,
    signups: list,
    classes: dict | None,
    lang: str,
    *,
    other_runs: list[tuple[str, str, int]] | None = None,
    ping_mention: str | None = None,
) -> EventLayoutView:
    """Builds the live-roster LayoutView wired to the persistent signup handlers."""
    from .views import SignupView

    handler = SignupView(lang, event["compo"])
    return EventLayoutView(
        event,
        signups,
        classes,
        lang,
        other_runs=other_runs,
        ping_mention=ping_mention,
        on_role=handler._join,
        on_leave=handler._leave,
        on_staff=handler._open_staff_drawer,
    )


async def deliver_event_post(
    action,
    event,
    signups: list,
    classes: dict | None,
    lang: str,
    *,
    first: bool = False,
    other_runs: list[tuple[str, str, int]] | None = None,
    ping_role=None,
    fallback_view=None,
):
    """Sends or edits an event post using the blink-free LayoutView.

    On `first=True` (creating a message with `channel.send`), sends the
    LayoutView directly with optional `ping_role` mention.

    On `first=False` (editing an existing message), updates the LayoutView in
    place. If the target message is a legacy embed post that Discord refuses to
    edit without clearing `content`/`embeds`, retries with those cleared, and
    if Discord still rejects conversion falls back to the classic embed so a
    sign-up never breaks.
    """
    classes = classes or {}
    if first:
        ping_mention = ping_role.mention if ping_role is not None else None
        mentions = (
            discord.AllowedMentions(roles=[ping_role], everyone=ping_role.is_default())
            if ping_role is not None
            else discord.AllowedMentions.none()
        )
        layout = build_event_layout(
            event,
            signups,
            classes,
            lang,
            other_runs=other_runs,
            ping_mention=ping_mention,
        )
        return await action(view=layout, allowed_mentions=mentions)

    layout = build_event_layout(event, signups, classes, lang, other_runs=other_runs)
    quiet = discord.AllowedMentions.none()
    try:
        return await action(view=layout, allowed_mentions=quiet)
    except discord.HTTPException:
        pass
    try:
        return await action(
            content=None, embeds=[], view=layout, allowed_mentions=quiet
        )
    except discord.HTTPException:
        log.warning("Discord refused LayoutView edit; falling back to classic embed")
        embed = build_event_embed(event, signups, classes, lang)
        kwargs: dict = {"embed": embed}
        if fallback_view is not None or event["status"] != "open":
            kwargs["view"] = fallback_view if event["status"] == "open" else None
        return await action(**kwargs)


async def refresh_event_message(client, event) -> list:
    """Redraws an event's message from the database; returns its sign-ups.

    Edits the message by id rather than through the interaction, so the roster
    also updates when the click came from an ephemeral character/class picker
    or staff drawer rather than from the event message itself.
    """
    signups = await client.db.get_signups(event["message_id"])
    classes = await client.db.get_main_classes(
        event["guild_id"], [s["user_id"] for s in signups]
    )
    guild = client.get_guild(event["guild_id"])
    lang = await i18n.resolve_lang(client.db, guild)
    other_runs = (
        await fetch_other_open_runs(
            client.db, event["guild_id"], exclude_message_id=event["message_id"]
        )
        if event["status"] == "open"
        else []
    )
    channel = client.get_channel(event["channel_id"])
    if channel is None:
        channel = await client.fetch_channel(event["channel_id"])
    message = channel.get_partial_message(event["message_id"])
    await deliver_event_post(
        message.edit,
        event,
        signups,
        classes,
        lang,
        other_runs=other_runs,
    )
    return signups


def character_option(row, *, default: bool = False) -> discord.SelectOption:
    """One character as a dropdown entry."""
    return discord.SelectOption(
        label=row["char_name"][:100],
        value=str(row["id"]),
        description=f"{row['char_class']} · {ROLE_LABEL[row['role']]}"[:100],
        emoji=app_emojis.class_emoji(row["char_class"]) or None,
        default=default,
    )
