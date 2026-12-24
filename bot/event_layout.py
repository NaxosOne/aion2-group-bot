"""Action-first, blink-free event post built with Discord Components v2 (LayoutView).

Why LayoutView instead of an embed + dynamic PNG:
  * The slim banner URL never changes, so Discord never blinks or reloads an
    image when players sign up, switch roles or leave.
  * Buttons sit right under the title, before the roster, and carry live seat
    counts ("Support · 3 open" in colour; "Tank · waitlist" in muted grey).
  * Regular players see only role buttons + Leave + one quiet staff gear icon;
    the four staff tools live inside a private staff drawer.
  * Each roster line shows at most one icon — the player's class emblem —
    followed by their Discord mention and (when different) their character name.
  * A subtle footer links other open sign-ups so players spot them without
    scrolling through the channel.
"""

from collections.abc import Callable, Coroutine
from typing import Any

import discord
from discord import ui

from . import i18n, theme
from .branding import ROSTER_BANNER_URL
from .embeds import (
    _class_icon,
    activity_emoji,
    escape_md,
    roster_display_name,
    seat_label,
)
from .errors import ViewErrorMixin
from .logic import ROLES, assign, role_slots, split_groups
from .utils import app_emojis
from .utils.text import truncate_field

# Discord caps all TextDisplay content combined in one Components v2 message at
# 4000 characters; staying under 3500 leaves generous room for header/footer.
LAYOUT_TEXT_BUDGET = 3500

# Maximum number of other open events linked in the footer.
MAX_OTHER_RUNS = 4

_ROLE_STYLES = {
    "tank": discord.ButtonStyle.primary,
    "heal": discord.ButtonStyle.success,
    "dps": discord.ButtonStyle.danger,
}


def _row_get(row, key: str):
    """sqlite3.Row has no .get(), and tests pass plain dicts."""
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def member_line(
    signup,
    classes: dict,
    *,
    prefix: str = "",
    role_suffix: str = "",
    fallback_role_icon: bool = False,
    guild=None,
    emoji_map: dict | None = None,
) -> str:
    """One player: Aion 2 class icon (or class in words), display name, IGN."""
    char_class = _row_get(signup, "char_class") or classes.get(signup["user_id"])
    # The server's own Aion 2 class icon; without one, the class in words.
    class_emblem = _class_icon(char_class, guild, emoji_map)
    emblem = class_emblem
    if not emblem and fallback_role_icon:
        emblem = app_emojis.role_emoji(signup["role"])

    raw_name, safe_name = roster_display_name(signup, guild)
    shown = f"**{safe_name}**" if raw_name else safe_name
    emblem_str = str(emblem) if emblem else ""
    if emblem_str:
        head = f"{prefix}{emblem_str} {shown}"
    elif prefix:
        head = f"{prefix}{shown}"
    else:
        head = f"• {shown}"

    parts = [head]
    char_name = _row_get(signup, "char_name")
    if char_name and char_name.casefold() != raw_name.casefold():
        parts.append(f"· {escape_md(char_name)}")
    if char_class and not class_emblem:
        parts.append(f"({char_class})")
    if role_suffix:
        parts.append(f"· {role_suffix}")
    return " ".join(parts)


class _ActionButton(ui.Button):
    """A button inside EventLayoutView wired to an async handler callback."""

    def __init__(
        self,
        *,
        handler: Callable[[discord.Interaction], Coroutine[Any, Any, None]] | None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._handler = handler

    async def callback(self, interaction: discord.Interaction):
        if self._handler is not None:
            await self._handler(interaction)


def _role_button_label(
    role: str, compo: str | None, free: int | None, lang: str
) -> str:
    label = seat_label(role, compo)
    if free is None:
        return label
    if free > 0:
        return i18n.t("signup.btn_role_open", lang, label=label, n=free)
    return i18n.t("signup.btn_role_waitlist", lang, label=label)


class EventLayoutView(ViewErrorMixin, ui.LayoutView):
    """The live, action-first event card rendered with Discord Components v2."""

    def __init__(
        self,
        event,
        signups: list,
        classes: dict | None = None,
        lang: str = "en",
        *,
        other_runs: list[tuple[str, str, int]] | None = None,
        ping_mention: str | None = None,
        guild=None,
        on_role: Callable[[discord.Interaction, str], Coroutine[Any, Any, None]]
        | None = None,
        on_leave: Callable[[discord.Interaction], Coroutine[Any, Any, None]]
        | None = None,
        on_staff: Callable[[discord.Interaction], Coroutine[Any, Any, None]]
        | None = None,
    ):
        super().__init__(timeout=None)
        classes = classes or {}
        emoji_map = app_emojis.guild_class_emoji_map(guild)
        party, waitlist = assign(event["compo"], event["size"], signups)
        cancelled = event["status"] == "cancelled"
        completed = event["status"] == "done"
        open_event = not cancelled and not completed
        size = event["size"]
        full = len(party) >= size
        slots = role_slots(event["compo"], size)
        groups = _row_get(event, "groups") or 1
        by_role: dict[str, list] | None = None
        if slots is not None:
            by_role = {role: [] for role in ROLES}
            for s in party:
                by_role[s["role"]].append(s)

        if ping_mention:
            self.add_item(ui.TextDisplay(ping_mention))

        if cancelled:
            accent = theme.BERRY
        elif completed:
            accent = theme.BUTTER
        elif full:
            accent = theme.MINT
        else:
            accent = theme.PINK

        box = ui.Container(accent_colour=accent)

        if open_event:
            box.add_item(ui.MediaGallery(discord.MediaGalleryItem(ROSTER_BANNER_URL)))

        # ----- Header -----
        act_emoji = activity_emoji(event)
        if cancelled:
            heading = f"## ❌ {i18n.t('event.cancelled_prefix', lang)} {event['title']}"
        elif completed:
            heading = f"## ✅ {event['title']}"
        else:
            heading = f"## {event['title']}"

        meta = f"{act_emoji} **{event['activity']}**"
        if event["starts_at"]:
            meta += f" · 🕘 <t:{event['starts_at']}:F> · <t:{event['starts_at']}:R>"
        header_lines = [heading, meta]
        if event["description"]:
            header_lines.append(event["description"])
        if open_event:
            header_lines.append(i18n.t("signup.tap_to_join", lang))
        box.add_item(ui.TextDisplay("\n".join(header_lines)))

        # All buttons together in one row, right under the header.
        if open_event:
            action_row = ui.ActionRow()
            for role in ROLES:
                if slots is not None and by_role is not None:
                    free = max(0, slots[role] - len(by_role[role]))
                    style = (
                        _ROLE_STYLES[role]
                        if free > 0
                        else discord.ButtonStyle.secondary
                    )
                else:
                    free = None
                    style = (
                        _ROLE_STYLES[role]
                        if not full
                        else discord.ButtonStyle.secondary
                    )
                action_row.add_item(
                    _ActionButton(
                        handler=(
                            (lambda i, r=role: on_role(i, r))
                            if on_role is not None
                            else None
                        ),
                        label=_role_button_label(role, event["compo"], free, lang)[:80],
                        emoji=app_emojis.role_emoji(role) or None,
                        style=style,
                        custom_id=f"aion2:{role}",
                    )
                )
            action_row.add_item(
                _ActionButton(
                    handler=on_leave,
                    label=i18n.t("signup.btn_leave", lang),
                    style=discord.ButtonStyle.secondary,
                    custom_id="aion2:leave",
                )
            )
            action_row.add_item(
                _ActionButton(
                    handler=on_staff,
                    emoji="⚙️",
                    style=discord.ButtonStyle.secondary,
                    custom_id="aion2:staff",
                )
            )
            box.add_item(action_row)

        # ----- Action bar + Live Roster -----
        section_count = (
            len(ROLES) if slots is not None else (groups if groups > 1 else 1)
        ) + (1 if waitlist else 0)
        section_cap = max(300, LAYOUT_TEXT_BUDGET // max(1, section_count))

        if slots is not None and by_role is not None:
            for role in ROLES:
                members = by_role[role]
                label = seat_label(role, event["compo"])
                role_icon = app_emojis.role_emoji(role)
                heading_line = f"{role_icon} **{label}** · {len(members)}/{slots[role]}"
                lines = [heading_line] + [
                    member_line(s, classes, guild=guild, emoji_map=emoji_map)
                    for s in members
                ]
                box.add_item(
                    ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
                )
                box.add_item(
                    ui.TextDisplay(truncate_field("\n".join(lines), section_cap))
                )
        else:
            if groups > 1:
                group_size = max(1, size // groups)
                group_blocks = []
                for index, members in enumerate(
                    split_groups(party, groups, group_size), 1
                ):
                    group_name = i18n.t("event.group", lang, n=index)
                    head = f"⚔️ **{group_name}** · {len(members)}/{group_size}"
                    body = [
                        member_line(
                            s,
                            classes,
                            fallback_role_icon=True,
                            guild=guild,
                            emoji_map=emoji_map,
                        )
                        for s in members
                    ]
                    group_blocks.append("\n".join([head] + (body or ["*—*"])))
                # Stay well under Discord's 40-component ceiling on 8-group sieges.
                box.add_item(
                    ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
                )
                box.add_item(
                    ui.TextDisplay(
                        truncate_field(
                            "\n\n".join(group_blocks), LAYOUT_TEXT_BUDGET - 400
                        )
                    )
                )
            else:
                head = f"👥 **{i18n.t('event.party', lang)}** · {len(party)}/{size}"
                lines = [head] + [
                    member_line(
                        s,
                        classes,
                        fallback_role_icon=True,
                        guild=guild,
                        emoji_map=emoji_map,
                    )
                    for s in party
                ]
                box.add_item(
                    ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
                )
                box.add_item(
                    ui.TextDisplay(truncate_field("\n".join(lines), section_cap))
                )

        if waitlist:
            wait_head = f"**{i18n.t('event.waitlist', lang)}** · {len(waitlist)}"
            wait_lines = [wait_head] + [
                member_line(
                    s,
                    classes,
                    prefix=f"{n}. ",
                    role_suffix=seat_label(s["role"], event["compo"])
                    if slots is not None
                    else "",
                    guild=guild,
                    emoji_map=emoji_map,
                )
                for n, s in enumerate(waitlist, start=1)
            ]
            box.add_item(
                ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
            )
            box.add_item(
                ui.TextDisplay(truncate_field("\n".join(wait_lines), section_cap))
            )

        # ----- Footer: only how the event ended, if it did; no creator line -----
        if completed:
            box.add_item(ui.TextDisplay(f"-# {i18n.t('event.completed_suffix', lang)}"))
        elif full and not cancelled:
            box.add_item(ui.TextDisplay(f"-# {i18n.t('event.full', lang)}"))

        self.add_item(box)
