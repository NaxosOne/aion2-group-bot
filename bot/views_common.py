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
from .utils.threads import event_thread_name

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
    """Sends or edits an event post as the sign-up card.

    The card is full width: banner, title, the role buttons together in one
    row (with Leave and ⚙️), then Tank / Support / DPS listed underneath
    (`EventLayoutView`). On `first=True` it is sent as a new message.

    On `first=False` the existing message is redrawn in the format it already
    has: Discord fixes a message's format when it is created (see
    `is_layout_card`), so posts made during the column-embed period keep
    their embed until `/redeploy` reposts them as cards. `layout_card` says
    which format the message has; when unknown (None) the card is tried
    first and the embed only if Discord refuses it.
    """
    from .views import SignupView

    classes = classes or {}

    def card():
        return build_event_layout(
            event,
            signups,
            classes,
            lang,
            other_runs=other_runs,
            ping_mention=ping_role.mention if first and ping_role is not None else None,
            guild=guild,
        )

    if first:
        mentions = (
            discord.AllowedMentions(roles=[ping_role], everyone=ping_role.is_default())
            if ping_role is not None
            else discord.AllowedMentions.none()
        )
        sent = await action(view=card(), allowed_mentions=mentions)
        sent_id = getattr(sent, "id", None)
        if sent_id is not None:
            _POST_IS_CARD[sent_id] = True
        return sent

    message_id = event["message_id"]
    if layout_card is None:
        layout_card = _POST_IS_CARD.get(message_id)
    else:
        _POST_IS_CARD[message_id] = layout_card

    async def redraw_embed():
        kwargs: dict = {
            "embed": build_event_embed(event, signups, classes, lang, guild=guild)
        }
        if event["status"] != "open":
            kwargs["view"] = None
        elif fallback_view is not None:
            kwargs["view"] = (
                show_live_counts(fallback_view, event, signups, lang)
                if isinstance(fallback_view, SignupView)
                else fallback_view
            )
        return await action(**kwargs)

    if layout_card is False:
        return await redraw_embed()

    try:
        result = await action(
            view=card(), allowed_mentions=discord.AllowedMentions.none()
        )
    except discord.HTTPException as err:
        # Only a 400 can mean "this message is an embed post": a missing
        # message, missing permission or an outage would fail the same way.
        if layout_card or err.status != 400:
            raise
        log.warning(
            "Discord refused the card for event %s (%s); redrawing its embed",
            message_id,
            err,
        )
        result = await redraw_embed()
        _POST_IS_CARD[message_id] = False
        return result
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


def _find_event_thread(client, guild_id: int, message_id: int):
    """Cached public thread attached to an event message, or None.

    A thread created from a message shares the message's snowflake ID.
    """
    get_guild = getattr(client, "get_guild", None)
    guild = get_guild(guild_id) if callable(get_guild) else None
    get_thread = getattr(guild, "get_thread", None) if guild is not None else None
    thread = get_thread(message_id) if callable(get_thread) else None
    if thread is None:
        get_channel = getattr(client, "get_channel", None)
        ch = get_channel(message_id) if callable(get_channel) else None
        if isinstance(ch, discord.Thread):
            thread = ch
    return thread


async def archive_event_thread(client, guild_id: int, message_id: int) -> None:
    """Best-effort archive of an event's discussion thread when the event ends.

    Archiving clears finished/deleted threads from the active channel sidebar
    while preserving chat history for officers and members to look back on.
    """
    thread = _find_event_thread(client, guild_id, message_id)
    if thread is None or getattr(thread, "archived", False):
        return
    try:
        await thread.edit(archived=True)
    except discord.HTTPException:
        pass


async def rename_event_thread(
    client, guild_id: int, message_id: int, new_title: str
) -> None:
    """Best-effort sync of an event's discussion thread name after a title edit."""
    thread = _find_event_thread(client, guild_id, message_id)
    if thread is None or getattr(thread, "archived", False):
        return
    target = event_thread_name(new_title)
    if not target or getattr(thread, "name", None) == target:
        return
    try:
        await thread.edit(name=target)
    except discord.HTTPException:
        pass
