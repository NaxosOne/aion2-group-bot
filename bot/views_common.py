"""Shared event-view helpers: live-roster delivery, refresh, and character options."""

import asyncio
import logging
from collections import defaultdict

import discord

from . import i18n
from .embeds import ROLE_LABEL, build_event_embed
from .event_layout import (
    _ROLE_STYLES,
    MAX_OTHER_RUNS,
    EventLayoutView,
    _role_button_label,
)
from .logic import ROLES, assign, role_slots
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
    guild=None,
) -> EventLayoutView:
    """Builds the legacy Components v2 LayoutView fallback for already-sent v2 posts."""
    from .views import SignupView

    handler = SignupView(lang, event["compo"])
    return EventLayoutView(
        event,
        signups,
        classes,
        lang,
        other_runs=other_runs,
        ping_mention=ping_mention,
        guild=guild,
        on_role=handler._join,
        on_leave=handler._leave,
        on_staff=handler._open_staff_drawer,
    )


# Which event posts are older Components v2 cards, by message id, learned as
# messages are seen. Discord fixes the format when a message is created, so an
# answer never goes stale; it only saves asking again.
_POST_IS_CARD: dict[int, bool] = {}


def show_live_counts(view, event, signups: list, lang: str):
    """Puts each role button's live state on the post's button row.

    `Tank · 1 open` in the role's colour while seats are free, `Tank · waitlist`
    in grey once that role is full; on an open party the buttons go grey when
    the whole party is full. Each button wears the role's icon, and the three
    sit left to right in the same order as the Tank / Support / DPS columns.
    Returns the view.
    """
    slots = role_slots(event["compo"], event["size"])
    party, _waitlist = assign(event["compo"], event["size"], signups)
    full = len(party) >= event["size"]
    for child in view.children:
        role = str(getattr(child, "custom_id", "") or "").removeprefix("aion2:")
        if role not in ROLES:
            continue
        if slots is not None:
            free = max(0, slots[role] - sum(1 for s in party if s["role"] == role))
            open_seats = free > 0
        else:
            free = None
            open_seats = not full
        child.label = _role_button_label(role, event["compo"], free, lang)[:80]
        child.style = (
            _ROLE_STYLES[role] if open_seats else discord.ButtonStyle.secondary
        )
        icon = app_emojis.role_emoji(role)
        if icon:
            child.emoji = icon
    return view


def is_layout_card(message) -> bool | None:
    """Whether a message is one of the older Components v2 cards.

    Discord fixes that format when a message is created: a card can never be
    edited into an embed, and an embed can never be edited into a card. True
    or False when the message carries its flags (a fetched message, or the one
    an interaction came from); None when it cannot tell (a partial message).
    """
    flags = getattr(message, "flags", None)
    if flags is None:
        return None
    return bool(getattr(flags, "components_v2", False))


async def post_is_card(channel, message_id: int) -> bool | None:
    """Whether an event's message is a card, asking Discord once if unknown.

    None when it cannot be found out (the message cannot be read); the caller
    then lets Discord's answer to the edit decide.
    """
    known = _POST_IS_CARD.get(message_id)
    if known is not None:
        return known
    fetch = getattr(channel, "fetch_message", None)
    if fetch is None:
        return None
    try:
        message = await fetch(message_id)
    except discord.HTTPException:
        return None
    kind = is_layout_card(message)
    if kind is not None:
        _POST_IS_CARD[message_id] = kind
    return kind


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
    guild=None,
    layout_card: bool | None = None,
):
    """Sends or edits an event post as a 3-column embed with one row of buttons.

    On `first=True` (creating a message with `channel.send`), sends the
    3-column `build_event_embed` (Tank | Support/Heal | DPS) with the
    `SignupView` buttons together underneath.

    On `first=False` (editing an existing message), updates that embed in
    place. Posts made while the bot drew Components v2 cards cannot become
    embeds (see `is_layout_card`), so those keep their card and have it
    redrawn instead: straight away when `layout_card` is True, or after
    Discord refuses the embed when the caller could not tell (None). `/redeploy`
    replaces such cards with fresh embed posts.
    """
    from .views import SignupView

    classes = classes or {}
    embed = build_event_embed(event, signups, classes, lang, guild=guild)
    if first:
        content = ping_role.mention if ping_role is not None else None
        mentions = (
            discord.AllowedMentions(roles=[ping_role], everyone=ping_role.is_default())
            if ping_role is not None
            else discord.AllowedMentions.none()
        )
        view = show_live_counts(SignupView(lang, event["compo"]), event, signups, lang)
        sent = await action(
            content=content,
            embed=embed,
            view=view,
            allowed_mentions=mentions,
        )
        sent_id = getattr(sent, "id", None)
        if sent_id is not None:
            _POST_IS_CARD[sent_id] = False
        return sent

    message_id = event["message_id"]
    if layout_card is None:
        layout_card = _POST_IS_CARD.get(message_id)
    else:
        _POST_IS_CARD[message_id] = layout_card

    async def redraw_card():
        layout = build_event_layout(
            event,
            signups,
            classes,
            lang,
            other_runs=other_runs,
            guild=guild,
        )
        return await action(
            view=layout, allowed_mentions=discord.AllowedMentions.none()
        )

    if layout_card:
        return await redraw_card()

    kwargs: dict = {"embed": embed}
    if event["status"] != "open":
        kwargs["view"] = None
    elif fallback_view is not None:
        kwargs["view"] = (
            show_live_counts(fallback_view, event, signups, lang)
            if isinstance(fallback_view, SignupView)
            else fallback_view
        )

    try:
        return await action(**kwargs)
    except discord.HTTPException as err:
        # Reached only for a message whose kind could not be found out. Only a
        # 400 can mean "this message is a card": a missing message, missing
        # permission or an outage would fail the same way again.
        if layout_card is False or err.status != 400:
            raise
        log.warning(
            "Discord refused the embed for event %s (%s); trying it as a card",
            message_id,
            err,
        )
        result = await redraw_card()
        _POST_IS_CARD[message_id] = True
        return result


async def refresh_event_message(client, event, *, include_view: bool = False) -> list:
    """Redraws an event's message from the database; returns its sign-ups.

    Edits the message by id rather than through the interaction, so the roster
    also updates when the click came from an ephemeral character/class picker
    or staff drawer rather than from the event message itself.
    """
    from .views import SignupView

    signups = await client.db.get_signups(event["message_id"])
    classes = await client.db.get_main_classes(
        event["guild_id"], [s["user_id"] for s in signups]
    )
    guild = client.get_guild(event["guild_id"])
    lang = await i18n.resolve_lang(client.db, guild)
    channel = client.get_channel(event["channel_id"])
    if channel is None:
        channel = await client.fetch_channel(event["channel_id"])
    message = channel.get_partial_message(event["message_id"])
    # The role buttons show live counts, so an open post always gets its
    # buttons redrawn with the roster. (`include_view` is kept for callers.)
    view = SignupView(lang, event["compo"]) if event["status"] == "open" else None
    await deliver_event_post(
        message.edit,
        event,
        signups,
        classes,
        lang,
        fallback_view=view,
        guild=guild,
        layout_card=await post_is_card(channel, event["message_id"]),
    )
    return signups


def character_option(row, *, default: bool = False, guild=None) -> discord.SelectOption:
    """One character as a dropdown entry."""
    return discord.SelectOption(
        label=row["char_name"][:100],
        value=str(row["id"]),
        description=f"{row['char_class']} · {ROLE_LABEL[row['role']]}"[:100],
        emoji=app_emojis.class_emoji(row["char_class"], guild=guild) or None,
        default=default,
    )
