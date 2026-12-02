"""Class and role icons, using the Discord server's own Aion 2 class emojis.

A class icon is looked up in this order:
1. The server's emoji named exactly after the class: `:Gladiator:`,
   `:Templar:`, `:Assassin:`, `:Ranger:`, `:Sorcerer:`, `:Spiritmaster:`,
   `:Cleric:`, `:Chanter:`. Nothing has to be configured for these.
2. Whatever `config.CLASS_EMOJI` holds: an `EMOJI_<CLASS>` value from `.env`,
   or the default Unicode pictograph.

Role icons are the bot's own `kk_tank`, `kk_heal` and `kk_dps` application
emojis when it has them (the shield, cross and sword on the role buttons),
otherwise `config.EMOJI_TANK/HEAL/DPS`.

Earlier versions uploaded their own drawn icons as `kk_*` application emojis.
Those are no longer used anywhere; they are left in place so event posts made
before this change keep their icons until they are redrawn.
"""

from __future__ import annotations

import logging

import discord

from .. import config

log = logging.getLogger(__name__)

# Per-member avatar emojis from an abandoned look test; safe to remove.
_AVATAR_PREFIX = "kka_"

# The bot's role icons, loaded at startup: role -> application emoji.
_ROLE_ICONS: dict[str, discord.Emoji] = {}

# The server's Aion 2 class emojis, matched by exact name only.
_SERVER_CLASS_EMOJIS = (
    "Gladiator",
    "Templar",
    "Assassin",
    "Ranger",
    "Sorcerer",
    "Spiritmaster",
    "Cleric",
    "Chanter",
)


def _usable(emoji) -> bool:
    """Whether the bot can actually show this server emoji.

    A server can restrict an emoji to certain roles; using one the bot is not
    allowed to use would print its name as plain text instead of the icon.
    """
    check = getattr(emoji, "is_usable", None)
    if callable(check):
        try:
            return bool(check())
        except Exception:  # an emoji detached from its guild cache
            return False
    return bool(getattr(emoji, "available", True))


def guild_class_emoji(char_class: str | None, guild) -> discord.Emoji | None:
    """The server's own emoji named exactly after the class (`:Templar:`)."""
    if not char_class or guild is None or char_class not in _SERVER_CLASS_EMOJIS:
        return None
    for emoji in getattr(guild, "emojis", None) or ():
        if emoji.name == char_class and _usable(emoji):
            return emoji
    return None


def role_emoji(role: str):
    """The icon for a role button or column heading."""
    icon = _ROLE_ICONS.get(role)
    if icon is not None:
        return icon
    return {
        "tank": config.EMOJI_TANK,
        "heal": config.EMOJI_HEAL,
        "dps": config.EMOJI_DPS,
    }.get(role, "")


def class_emoji(char_class: str | None, guild=None):
    """The icon for an Aion 2 class: the server's own emoji when it has one
    named exactly after the class, otherwise the configured one."""
    if not char_class:
        return ""
    server_icon = guild_class_emoji(char_class, guild)
    if server_icon is not None:
        return server_icon
    return config.CLASS_EMOJI.get(char_class, "")


def set_role_icons(mapping: dict) -> None:
    """Replaces the loaded role icons (used at startup and in tests)."""
    _ROLE_ICONS.clear()
    _ROLE_ICONS.update(mapping)


async def sync_application_emojis(client) -> int:
    """Loads the bot's role icons and removes leftover `kka_*` avatar emojis.

    Best-effort: a network or permission error is logged and never blocks
    startup. Returns how many avatar emojis were removed.
    """
    try:
        existing = await client.fetch_application_emojis()
    except Exception:
        log.warning("Could not fetch application emojis for cleanup")
        return 0

    set_role_icons(
        {
            role: emoji
            for emoji in existing
            for role in ("tank", "heal", "dps")
            if getattr(emoji, "name", None) == f"kk_{role}"
        }
    )
    removed = 0
    for emoji in existing:
        name = getattr(emoji, "name", "") or ""
        if not name.startswith(_AVATAR_PREFIX):
            continue
        try:
            await emoji.delete()
            removed += 1
        except Exception:
            log.debug("Could not delete leftover application emoji %s", name)
    return removed
