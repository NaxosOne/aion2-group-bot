"""Building the embed (the rich message) that displays an event."""

import discord

from . import config, i18n, theme
from .branding import ROSTER_BANNER_URL, activity_icon_url, brand
from .logic import (
    COMPO_SUPPORT,
    ROLES,
    assign,
    has_role_seats,
    missing_slots,
    role_slots,
    split_groups,
)
from .utils import app_emojis
from .utils.rsvp import checkin_tally
from .utils.text import truncate_field


def _with_legacy_labels(mapping: dict) -> dict:
    """Events created by earlier versions carry French activity labels."""
    return {
        **mapping,
        "Donjon": mapping["Dungeon"],
        "Abysses": mapping["Abyss"],
        "Autre": mapping["Other"],
    }


# Event-type emojis come from the config (.env EMOJI_DUNGEON etc.).
ACTIVITY_EMOJI = _with_legacy_labels(config.EMOJI_ACTIVITY)

# Same, forced to Unicode: Discord prints a bot's presence literally, so a
# custom emoji would show there as its raw <:name:id> code.
PRESENCE_ACTIVITY_EMOJI = _with_legacy_labels(config.DEFAULT_EMOJI_ACTIVITY)
# Role emojis are configurable (.env EMOJI_TANK/HEAL/DPS) so servers can use
# their own custom emojis instead of the Unicode defaults.
ROLE_EMOJI = {
    "tank": config.EMOJI_TANK,
    "heal": config.EMOJI_HEAL,
    "dps": config.EMOJI_DPS,
}
ROLE_LABEL = {"tank": "Tank", "heal": "Heal", "dps": "DPS"}
# What a seat is called on an event, where the composition renames one. The
# support party's "heal" seats take clerics and chanters alike, so they read
# "Support" there; a character's own role (profiles, pickers) stays ROLE_LABEL.
SEAT_LABEL = {COMPO_SUPPORT: {"heal": "Support"}}


def seat_label(role: str, compo: str | None = None) -> str:
    """The name of a role's seat on an event with this composition."""
    return SEAT_LABEL.get(compo, {}).get(role, ROLE_LABEL[role])


def same_role_note(event, lang: str = "en") -> str:
    """The sentence saying seats only move within a role, or "" for open."""
    compo = _row_get(event, "compo")
    if not has_role_seats(compo):
        return ""
    key = "rsvp.same_role_support" if compo == COMPO_SUPPORT else "rsvp.same_role"
    return i18n.t(key, lang)


COLOUR_OPEN = theme.PINK
COLOUR_FULL = theme.MINT
COLOUR_CANCELLED = theme.BERRY

# Discord caps a single field at 1024 chars, but also the whole embed at 6000.
# A maxed-out siege (8 groups × 25) with a long waitlist can blow the total
# even when every field is under 1024, so the composition/waitlist fields share
# this budget: each is truncated to the budget split across them (never above
# the 1024 per-field limit). Kept below 6000 to leave room for title/footer.
EMBED_FIELD_BUDGET = 4900


def activity_emoji(event) -> str:
    """The emoji of an event's type: the one saved when it was posted (a
    server's own types, see /eventtypes), else the built-in type's, else the
    "Other" icon for a freely named event."""
    return _row_get(event, "emoji") or ACTIVITY_EMOJI.get(
        event["activity"], config.EMOJI_ACTIVITY["Other"]
    )


def _row_get(row, key: str):
    """sqlite3.Row has no .get(), and the tests pass plain dicts."""
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


# Coloured square that ties each role column to its button underneath it:
# blue Tank, green Heal/Support, red DPS, the same colours as the buttons.
ROLE_SQUARE = {"tank": "🟦", "heal": "🟩", "dps": "🟥"}


def _class_icon(char_class: str | None, guild) -> str:
    """The Aion 2 class icon to show, or "" when there is none to show.

    The server's own class emoji (`:Templar:` …) first, then a custom emoji
    set in `.env`. A built-in pictograph is never used: Seia asked for the
    Aion 2 icons or, failing that, the class written out.
    """
    if not char_class:
        return ""
    server = app_emojis.guild_class_emoji(char_class, guild)
    if server is not None:
        return str(server)
    configured = str(config.CLASS_EMOJI.get(char_class, "") or "")
    return configured if configured.startswith("<") else ""


def roster_display_name(signup, guild=None) -> tuple[str, str]:
    """The player's display name for roster lines: `(raw, markdown_safe)`.

    Plain display names instead of raw `<@user_id>` mentions keep Discord's
    mobile client from rendering uncached guild members as `@unknown-user` on
    sign-up cards (which suppress pings). Prefers the live guild member
    nickname when cached, then the stored signup display name, then character
    name, falling back to `<@user_id>` only if no name is available.
    """
    raw = ""
    if guild is not None:
        get_member = getattr(guild, "get_member", None)
        member = get_member(signup["user_id"]) if callable(get_member) else None
        if member is not None:
            raw = (getattr(member, "display_name", None) or "").strip()
    if not raw:
        raw = (_row_get(signup, "display_name") or "").strip()
    if not raw:
        raw = (_row_get(signup, "char_name") or "").strip()
    if not raw:
        return "", f"<@{signup['user_id']}>"
    return raw, discord.utils.escape_markdown(raw)


def _seat_line(signup, classes: dict, guild=None, compact: int = 0) -> str:
    """One player: class icon, display name, then their in-game name if different.

    `<:Templar:…> **Kael** · Kratos`. A player whose class has no icon gets the
    class in words instead (`**Kael** · Kratos · *Templar*`), so the class can
    always be told at a glance. `compact` shortens the line for a roster too
    long for its field (see `_fit`): 1 drops the in-game name, 2 writes the
    class as a word instead of the icon (a word is far shorter than the
    ~35-character icon code), 3 keeps only the plain name, so even a very long
    queue lists everyone rather than cutting people off.
    """
    raw, safe = roster_display_name(signup, guild)
    if compact >= 3:
        return safe
    shown = f"**{safe}**" if raw else safe
    char_class = _row_get(signup, "char_class") or classes.get(signup["user_id"])
    icon = _class_icon(char_class, guild) if compact < 2 else ""
    line = f"{icon} {shown}" if icon else shown
    name = _row_get(signup, "char_name")
    if compact < 1 and name and name.casefold() != raw.casefold():
        line += f" · {discord.utils.escape_markdown(name)}"
    if char_class and not icon:
        line += f" · *{char_class}*"
    return line


# How a roster too long for its field is tightened, one step at a time, before
# anyone is hidden: how much of each line to keep (see `_seat_line`).
_TIGHTEN = (0, 1, 2, 3)


def _units(text: str) -> int:
    """Length the way Discord may count it: UTF-16 units, so 🛡️ weighs 2.

    Counting this way is never less than the plain character count, so a field
    that fits here fits under either rule.
    """
    return len(text.encode("utf-16-le")) // 2


def _fit(render, cap: int) -> str:
    """The fullest rendering of a roster that fits in `cap`.

    `render(compact)` returns the text at one tightening level. Discord rejects
    the whole message when a single field passes 1024, and a server class icon
    costs about 35 characters a player (`<:Spiritmaster:1234567890123456789>`),
    so a long roster no longer fits written out in full. Players are only cut
    off once every level is spent.
    """
    text = ""
    for compact in _TIGHTEN:
        text = render(compact)
        if _units(text) <= cap:
            return text
    limit = cap
    cut = truncate_field(text, limit)
    while _units(cut) > cap and limit > 1:
        limit -= _units(cut) - cap
        cut = truncate_field(text, limit)
    return cut


def _role_field_value(
    members: list,
    classes: dict,
    open_count: int,
    lang: str,
    guild=None,
    cap: int = 1024,
    waiting: list = (),
) -> str:
    """A role column: its players, its open seats, then who is waiting for it.

    Waiting players sit at the bottom of their own role's column, marked ⏳
    and numbered by their place in line for that role: a freed seat only ever
    goes to the next player waiting in the same role.
    """
    slot = i18n.t("event.open_slot", lang)

    def render(compact: int, *, merged: bool = True) -> str:
        parts = [_seat_line(s, classes, guild, compact) for s in members]
        if open_count > 1 and merged:
            parts.append(f"♡ *{slot}* ×{open_count}")
        else:
            parts.extend([f"♡ *{slot}*"] * max(0, open_count))
        parts.extend(
            f"⏳ {i}. {_seat_line(s, classes, guild, compact)}"
            for i, s in enumerate(waiting, start=1)
        )
        return "\n".join(parts) if parts else "*—*"

    full = render(0, merged=False)
    return full if _units(full) <= cap else _fit(render, cap)


def _role_led_lines(members: list, classes: dict, guild, compact: int) -> list[str]:
    """Players of a party without role columns, each led by their role icon."""
    return [
        f"{ROLE_EMOJI[s['role']]} {_seat_line(s, classes, guild, compact)}"
        for s in members
    ]


def _add_party_field(
    embed: discord.Embed, name: str, members: list, classes: dict, guild, cap: int
) -> None:
    """The open party: one list while it fits, three columns once it does not.

    A 25-seat sign-up list with server icons is well past one field's 1024
    characters; cutting it there would hide half the party. It flows into
    three side-by-side columns instead (read down, then across), and only
    tightens the lines if even that is not enough.
    """
    if not members:
        embed.add_field(name=name, value="*—*", inline=False)
        return
    full = "\n".join(_role_led_lines(members, classes, guild, 0))
    if _units(full) <= cap:
        embed.add_field(name=name, value=full, inline=False)
        return

    per_column = -(-len(members) // 3)

    def columns(compact: int) -> list[str]:
        lines = _role_led_lines(members, classes, guild, compact)
        return [
            "\n".join(lines[i : i + per_column])
            for i in range(0, len(lines), per_column)
        ]

    for compact in _TIGHTEN:
        values = columns(compact)
        if all(_units(v) <= cap for v in values):
            break
    else:
        values = [_fit(lambda _c, v=v: v, cap) for v in values]
    for index, value in enumerate(values):
        embed.add_field(name=name if index == 0 else "​", value=value, inline=True)


def _waitlist_value(waitlist: list, classes: dict, event, guild, cap: int) -> str:
    """The waitlist on one line: `1. <icon> @Late (Tank) · 2. …`."""
    with_roles = role_slots(event["compo"], event["size"]) is not None

    def render(compact: int) -> str:
        return " · ".join(
            f"{i}. {_seat_line(s, classes, guild, compact)}"
            + (f" ({seat_label(s['role'], event['compo'])})" if with_roles else "")
            for i, s in enumerate(waitlist, start=1)
        )

    return _fit(render, cap)


def _with_note_label(description: str, lang: str = "en") -> list[str]:
    """The officer's note, led by a 📌.

    The note is the officer's own Markdown, so the pin goes where it keeps
    that intact: inside a heading (`# 📌 …`), on its own line before a list
    or quote, otherwise at the start of the first line.
    """
    label = "📌"
    lines = description.splitlines() or [""]
    first = lines[0]
    hashes = len(first) - len(first.lstrip("#"))
    if 0 < hashes <= 3 and first[hashes : hashes + 1] == " ":
        lines[0] = f"{first[: hashes + 1]}{label} {first[hashes + 1 :]}"
    elif first.lstrip().startswith(("- ", "* ", "> ", "1. ")) or not first.strip():
        lines.insert(0, label)
    else:
        lines[0] = f"{label} {first}"
    return lines


def build_event_embed(
    event,
    signups: list,
    classes: dict | None = None,
    lang: str = "en",
    *,
    guild=None,
) -> discord.Embed:
    """Builds an event's embed from its database row.

    Laid out as: title; the time on its own line; the officer's note set
    apart as a quote; Tank / Support / DPS as three columns, each headed by
    the colour of its button; the waitlist on one line; the banner; and a
    footer pointing at the buttons underneath, which run left to right in
    the same order as the columns.

    `classes`: {user_id: main character's class} to display the class of
    members who filled in their /profile.
    """
    classes = classes or {}
    party, waitlist = assign(event["compo"], event["size"], signups)
    cancelled = event["status"] == "cancelled"
    completed = event["status"] == "done"
    size = event["size"]
    full = len(party) >= size
    open_event = not cancelled and not completed

    emoji = activity_emoji(event)
    title = f"{emoji} {event['title']}"
    if cancelled:
        title = f"❌ {i18n.t('event.cancelled_prefix', lang)} {event['title']}"
    elif completed:
        title = f"✅ {event['title']}"

    # Kept short on purpose: the title's emoji already says what kind of
    # event it is, and the buttons already say how many seats are open.
    lines = []
    if event["starts_at"]:
        lines.append(f"🕘 **<t:{event['starts_at']}:F>** · <t:{event['starts_at']}:R>")
    if event["description"]:
        lines.extend(_with_note_label(event["description"], lang))

    missing = (
        missing_slots(event["compo"], event["size"], signups) if open_event else {}
    )

    if cancelled:
        colour = COLOUR_CANCELLED
    elif completed:
        colour = theme.BUTTER
    elif full:
        colour = COLOUR_FULL
    else:
        colour = COLOUR_OPEN

    # No author line: the bot's name and avatar already sit above the post.
    embed = discord.Embed(
        title=title, description="\n".join(lines) or None, colour=colour
    )

    # Share the total-embed budget across the composition and waitlist fields so
    # a maxed siege stays under Discord's 6000-char ceiling (see EMBED_FIELD_BUDGET).
    slots = role_slots(event["compo"], event["size"])
    # On role events the waiting players sit inside their role's column, so
    # only the other layouts have a waitlist line of their own.
    separate_waitlist = bool(waitlist) and slots is None
    if slots is not None:
        comp_fields = len(ROLES)
    elif (_row_get(event, "groups") or 1) > 1:
        comp_fields = event["groups"]
    else:
        comp_fields = 1
    field_cap = min(
        1024, EMBED_FIELD_BUDGET // (comp_fields + (1 if separate_waitlist else 0))
    )

    if slots is not None:
        by_role = {role: [s for s in party if s["role"] == role] for role in ROLES}
        for role in ROLES:
            embed.add_field(
                name=(
                    f"{ROLE_SQUARE[role]} "
                    f"{seat_label(role, event['compo']).upper()} · "
                    f"{len(by_role[role])}/{slots[role]}"
                ),
                value=_role_field_value(
                    by_role[role],
                    classes,
                    missing.get(role, 0),
                    lang,
                    guild=guild,
                    cap=field_cap,
                    waiting=[s for s in waitlist if s["role"] == role],
                ),
                inline=True,
            )
    elif (_row_get(event, "groups") or 1) > 1:
        # Multi-group (siege): one flat roster shown split into equal groups.
        groups = event["groups"]
        group_size = event["size"] // groups
        for index, members in enumerate(split_groups(party, groups, group_size), 1):
            embed.add_field(
                name=(
                    f"⚔️ {i18n.t('event.group', lang, n=index)} "
                    f"({len(members)}/{group_size})"
                ),
                value=_fit(
                    lambda compact, members=members: (
                        "\n".join(_role_led_lines(members, classes, guild, compact))
                        or "*—*"
                    ),
                    field_cap,
                ),
                inline=True,
            )
    else:
        _add_party_field(
            embed,
            f"👥 {i18n.t('event.party', lang)} ({len(party)}/{event['size']})",
            party,
            classes,
            guild,
            # Up to three columns share the budget with the waitlist.
            min(1024, EMBED_FIELD_BUDGET // (3 + (1 if separate_waitlist else 0))),
        )

    if separate_waitlist:
        # One line under the columns: "⏳ Waitlist (2) · 1. … · 2. …".
        head = f"⏳ **{i18n.t('event.waitlist', lang)} ({len(waitlist)})** · "
        embed.add_field(
            name="\u200b",
            value=head
            + _waitlist_value(waitlist, classes, event, guild, field_cap - len(head)),
            inline=False,
        )

    if open_event:
        embed.set_image(url=ROSTER_BANNER_URL)

    # The footer only says what to do next, or how the event ended.
    if completed:
        footer = i18n.t("event.completed_suffix", lang)
    elif cancelled:
        footer = ""
    elif full:
        footer = i18n.t("event.full", lang) + " · " + i18n.t("event.tap_below", lang)
    else:
        footer = i18n.t("event.tap_below", lang)
    if footer:
        embed.set_footer(text=footer[:1].upper() + footer[1:])
    return embed


def build_rsvp_embed(
    event,
    party: list,
    waitlist: list,
    rsvps: list,
    lang: str = "en",
    deadline: int | None = None,
) -> discord.Embed:
    """The 'are you coming?' prompt, with live confirmed/declined/awaiting.

    `deadline` is when unanswered seats may start going to the waitlist (see
    `checkin_deadline`); None leaves that line out.
    """
    responses = {r["user_id"]: r["status"] for r in rsvps}
    party_ids = [s["user_id"] for s in party]
    waitlist_ids = [s["user_id"] for s in waitlist]
    confirmed, declined, awaiting, ready = checkin_tally(
        party_ids, waitlist_ids, responses
    )

    emoji = activity_emoji(event)
    when = f" • 🕘 <t:{event['starts_at']}:R>" if event["starts_at"] else ""
    hint = i18n.t("rsvp.body_hint", lang)
    if deadline is not None:
        hint += "\n" + i18n.t("rsvp.deadline_hint", lang, ts=deadline)
        note = same_role_note(event, lang)
        if note:
            hint += " " + note
    embed = discord.Embed(
        title=f"{emoji} " + i18n.t("rsvp.title", lang, title=event["title"]),
        description=f"**{event['activity']}**{when}\n{hint}",
        colour=theme.PINK,
    )
    brand(embed)
    embed.set_thumbnail(url=activity_icon_url(event["activity"]))

    def _mentions(ids: list) -> str:
        return truncate_field("\n".join(f"• <@{u}>" for u in ids) or "*—*")

    embed.add_field(
        name="✅ " + i18n.t("rsvp.coming", lang, n=len(confirmed)),
        value=_mentions(confirmed),
        inline=True,
    )
    embed.add_field(
        name="❌ " + i18n.t("rsvp.declined", lang, n=len(declined)),
        value=_mentions(declined),
        inline=True,
    )
    embed.add_field(
        name="⏳ " + i18n.t("rsvp.awaiting", lang, n=len(awaiting)),
        value=_mentions(awaiting),
        inline=True,
    )
    if waitlist:
        embed.add_field(
            name="🪑 "
            + i18n.t("rsvp.waitlist_ready", lang, n=len(ready), total=len(waitlist)),
            value=_mentions(ready),
            inline=False,
        )
    return embed
