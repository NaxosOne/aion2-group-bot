"""Runtime cache of Discord application emojis (role icons and class emblems).

Uploading class emblems and role icons once as application emojis lets the
live-roster event card render crisp custom icons on every server without manual
`.env` emoji IDs. Everything falls back cleanly to `config.EMOJI_*` /
`config.CLASS_EMOJI` when offline or in tests.
"""

import logging
from pathlib import Path

import discord

from .. import config

log = logging.getLogger(__name__)

# Application emoji name -> Emoji / PartialEmoji object cached at startup.
_CACHE: dict[str, discord.Emoji | discord.PartialEmoji | str] = {}

_ASSETS_EMOJI_DIR = Path(__file__).resolve().parents[2] / "assets" / "emoji"
_ROLE_SLUGS = ("tank", "heal", "dps")
_AVATAR_PREFIX = "kka_"


def class_slug(char_class: str | None) -> str:
    """Normalises a class name to its emoji slug ('Spiritmaster' -> 'spiritmaster')."""
    if not char_class:
        return ""
    return "".join(c for c in char_class.lower() if c.isalnum())


def role_emoji(role: str):
    """Best available emoji for a role button/heading: app emoji, else config."""
    cached = _CACHE.get(f"kk_{role}")
    if cached is not None:
        return cached
    return {
        "tank": config.EMOJI_TANK,
        "heal": config.EMOJI_HEAL,
        "dps": config.EMOJI_DPS,
    }.get(role, "")


def class_emoji(char_class: str | None):
    """Best available emoji for an Aion 2 class: app emoji, else config, else ''."""
    if not char_class:
        return ""
    slug = class_slug(char_class)
    cached = _CACHE.get(f"kk_{slug}")
    if cached is not None:
        return cached
    return config.CLASS_EMOJI.get(char_class, "")


def set_cache(mapping: dict) -> None:
    """Replaces the cached application emojis (used at startup and in tests)."""
    _CACHE.clear()
    _CACHE.update(mapping)


def clear_cache() -> None:
    """Clears the cached application emojis (for tests)."""
    _CACHE.clear()


async def sync_application_emojis(client) -> int:
    """Loads existing `kk_*` app emojis, provisions any missing ones, and
    removes unused `kka_*` avatar emojis left over from earlier prototypes.

    Best-effort: network or permission errors are logged and never block startup.
    Returns the number of cached `kk_*` emojis.
    """
    try:
        existing = await client.fetch_application_emojis()
    except Exception:
        log.warning("Could not fetch application emojis; using config fallbacks")
        return 0

    by_name = {e.name: e for e in existing}

    # Remove unused per-member avatar emojis from earlier look tests.
    for name, emoji in list(by_name.items()):
        if name.startswith(_AVATAR_PREFIX):
            try:
                await emoji.delete()
                by_name.pop(name, None)
            except discord.HTTPException:
                log.debug("Could not delete leftover avatar emoji %s", name)

    # Ensure role + class emojis exist if local PNGs are bundled.
    wanted = list(_ROLE_SLUGS) + [class_slug(name) for name in config.CLASS_EMOJI]
    for slug in wanted:
        if not slug:
            continue
        emoji_name = f"kk_{slug}"
        if emoji_name in by_name:
            continue
        path = _ASSETS_EMOJI_DIR / f"{slug}.png"
        if not path.is_file():
            continue
        try:
            created = await client.create_application_emoji(
                name=emoji_name, image=path.read_bytes()
            )
            by_name[emoji_name] = created
        except discord.HTTPException:
            log.warning("Could not upload application emoji %s", emoji_name)

    set_cache({k: v for k, v in by_name.items() if k.startswith("kk_")})
    return len(_CACHE)
