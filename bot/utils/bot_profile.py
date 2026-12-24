"""Idempotent startup sync for the bot's own Discord username, avatar, and nick.

Discord's Bot API (`PATCH /users/@me`) lets a bot update its own username and
profile picture without needing the Developer Portal owner to upload them by
hand. Because username changes are strictly rate-limited (2/hour), we only send
fields that actually need updating:

- ``username`` is sent only when ``bot.user.name != target_name``.
- ``avatar`` is sent only when the SHA-256 of ``assets/avatar.png`` differs
  from the hash saved next to the SQLite database after the last successful
  upload.
- Any guild where the bot still holds an old ``*Kisk*`` server nickname has
  that nickname cleared so the bot's real username shows through.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

import discord

from .. import config, theme

log = logging.getLogger("kisk")

AVATAR_PATH = Path(__file__).resolve().parent.parent.parent / "assets" / "avatar.png"


def _default_marker_path() -> Path:
    return Path(config.DB_PATH).resolve().parent / ".bot_avatar_sha256"


def _read_marker(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _write_marker(path: Path, digest: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(digest + "\n", encoding="utf-8")
    except OSError as exc:
        log.warning("Could not persist avatar hash marker %s: %s", path, exc)


async def sync_bot_profile(
    bot: discord.Client,
    *,
    target_name: str = theme.BOT_USERNAME,
    avatar_path: Path = AVATAR_PATH,
    marker_path: Path | None = None,
) -> dict[str, bool | int]:
    """Syncs username, avatar, and legacy Kisk server nicknames when needed.

    Returns a summary dict ``{"username": bool, "avatar": bool, "nicks_cleared": int}``
    describing what changed. Best-effort: Discord HTTP errors are logged and
    never abort startup.
    """
    result: dict[str, bool | int] = {
        "username": False,
        "avatar": False,
        "nicks_cleared": 0,
    }
    user = getattr(bot, "user", None)
    if user is None:
        return result

    marker = marker_path if marker_path is not None else _default_marker_path()

    want_username = bool(target_name) and user.name != target_name
    avatar_bytes: bytes | None = None
    avatar_digest: str | None = None
    if avatar_path.is_file():

        def _load_and_hash() -> tuple[bytes, str, str | None]:
            raw = avatar_path.read_bytes()
            return raw, hashlib.sha256(raw).hexdigest(), _read_marker(marker)

        data, digest, prev = await asyncio.to_thread(_load_and_hash)
        if prev != digest:
            avatar_bytes = data
            avatar_digest = digest

    kwargs: dict[str, object] = {}
    if want_username:
        kwargs["username"] = target_name
    if avatar_bytes is not None:
        kwargs["avatar"] = avatar_bytes

    if kwargs:
        try:
            await user.edit(**kwargs)
            if want_username:
                result["username"] = True
            if avatar_digest is not None:
                _write_marker(marker, avatar_digest)
                result["avatar"] = True
            log.info(
                "Updated Discord bot profile (username=%s, avatar=%s)",
                result["username"],
                result["avatar"],
            )
        except discord.HTTPException as exc:
            if len(kwargs) == 1:
                log.warning("Could not update Discord bot profile: %s", exc)
            else:
                # Retry separately so a username rate-limit doesn't block the
                # avatar update (or vice versa).
                log.warning(
                    "Combined profile update failed (%s); retrying fields separately",
                    exc,
                )
                if avatar_bytes is not None and avatar_digest is not None:
                    try:
                        await user.edit(avatar=avatar_bytes)
                        _write_marker(marker, avatar_digest)
                        result["avatar"] = True
                        log.info("Updated Discord bot avatar")
                    except discord.HTTPException as av_exc:
                        log.warning("Could not update Discord bot avatar: %s", av_exc)
                if want_username:
                    try:
                        await user.edit(username=target_name)
                        result["username"] = True
                        log.info("Updated Discord bot username to %s", target_name)
                    except discord.HTTPException as name_exc:
                        log.warning(
                            "Could not update Discord bot username to %s: %s",
                            target_name,
                            name_exc,
                        )

    # Clear legacy "*Kisk*" server nicknames so the updated username is visible.
    for guild in getattr(bot, "guilds", ()):
        me = getattr(guild, "me", None)
        nick = getattr(me, "nick", None)
        if nick and "kisk" in nick.lower():
            try:
                await me.edit(nick=None)
                result["nicks_cleared"] += 1
                log.info("Cleared legacy nickname %r in guild %s", nick, guild.id)
            except discord.HTTPException as exc:
                log.warning(
                    "Could not clear legacy nickname %r in guild %s: %s",
                    nick,
                    guild.id,
                    exc,
                )

    return result
