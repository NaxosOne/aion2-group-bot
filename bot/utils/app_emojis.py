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

Per-guild class emoji mappings are cached in O(1) for live `discord.Guild`
objects (invalidated on `on_guild_emojis_update`) and can be pre-indexed once
per render via `guild_class_emoji_map()` so rendering a 200-player roster
never rescans hundreds of server emojis per line.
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

# Cached {class_name: discord.Emoji} for live discord.Guild instances.
_GUILD_CLASS_CACHE: dict[int, dict[str, discord.Emoji]] = {}

# The server's Aion 2 class emojis, matched by exact name only.
_SERVER_CLASS_EMOJIS = frozenset(
    (
        "Gladiator",
        "Templar",
        "Assassin",
        "Ranger",
        "Sorcerer",
        "Spiritmaster",
        "Cleric",
        "Chanter",
    )
)


def invalidate_guild_emoji_cache(guild_id: int | None = None) -> None:
    """Drops cached server class emojis when a guild's emojis change."""
    if guild_id is None:
        _GUILD_CLASS_CACHE.clear()
    else:
        _GUILD_CLASS_CACHE.pop(guild_id, None)


def _usable(emoji) -> bool:
    """Whether the bot can actually show this server emoji."""
    check = getattr(emoji, "is_usable", None)
    if callable(check):
        try:
            return bool(check())
        except Exception:  # an emoji detached from its guild cache
            return False
    return bool(getattr(emoji, "available", True))


def _scan_guild_class_emojis(guild) -> dict[str, discord.Emoji]:
    found: dict[str, discord.Emoji] = {}
    for emoji in getattr(guild, "emojis", None) or ():
        name = getattr(emoji, "name", None)
        if name in _SERVER_CLASS_EMOJIS and name not in found and _usable(emoji):
            found[name] = emoji
            if len(found) == len(_SERVER_CLASS_EMOJIS):
                break
    return found


def guild_class_emoji_map(guild) -> dict[str, discord.Emoji]:
    """{class_name: server Emoji} for `guild`, cached O(1) on live guilds."""
    if guild is None:
        return {}
    if isinstance(guild, discord.Guild):
        cached = _GUILD_CLASS_CACHE.get(guild.id)
        if cached is not None:
            return cached
        mapping = _scan_guild_class_emojis(guild)
        _GUILD_CLASS_CACHE[guild.id] = mapping
        return mapping
    return _scan_guild_class_emojis(guild)


def guild_class_emoji(char_class: str | None, guild) -> discord.Emoji | None:
    """The server's own emoji named exactly after the class (`:Templar:`)."""
    if not char_class or guild is None or char_class not in _SERVER_CLASS_EMOJIS:
        return None
    if isinstance(guild, discord.Guild):
        return guild_class_emoji_map(guild).get(char_class)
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
    """Loads the bot's role icons and removes leftover `kka_*` avatar emojis."""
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
