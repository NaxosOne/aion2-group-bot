"""Startup sync for the bot's own Discord username, avatar, and legacy nicks.
Run: pytest
"""

import asyncio
from types import SimpleNamespace

import discord

from bot.utils.bot_profile import sync_bot_profile


class _FakeResponse:
    status = 429
    reason = "Too Many Requests"


class _FakeUser:
    def __init__(self, name: str, *, fail_on=()):
        self.name = name
        self.fail_on = set(fail_on)
        self.calls: list[dict] = []

    async def edit(self, **kwargs):
        self.calls.append(kwargs)
        if any(k in self.fail_on for k in kwargs):
            raise discord.HTTPException(_FakeResponse(), "rate limited")
        if "username" in kwargs:
            self.name = kwargs["username"]


class _FakeMember:
    def __init__(self, nick: str | None, *, forbid: bool = False):
        self.nick = nick
        self.forbid = forbid
        self.calls: list[str | None] = []

    async def edit(self, *, nick):
        self.calls.append(nick)
        if self.forbid:
            raise discord.Forbidden(_FakeResponse(), "missing permission")
        self.nick = nick


def _guild(gid: int, nick: str | None, *, forbid: bool = False):
    return SimpleNamespace(id=gid, me=_FakeMember(nick, forbid=forbid))


def test_first_sync_updates_username_avatar_and_clears_legacy_kisk_nick(tmp_path):
    avatar = tmp_path / "avatar.png"
    avatar.write_bytes(b"catgirl-png-v1")
    marker = tmp_path / ".avatar_sha"

    user = _FakeUser("Kawaii Kisk")
    kawaii = _guild(1, "Kawaii Kisk")
    custom = _guild(2, "Custom Helper")
    bot = SimpleNamespace(user=user, guilds=[kawaii, custom])

    first = asyncio.run(
        sync_bot_profile(
            bot, target_name="Sushiiba", avatar_path=avatar, marker_path=marker
        )
    )
    assert first == {"username": True, "avatar": True, "nicks_cleared": 1}
    assert user.name == "Sushiiba"
    assert user.calls == [{"username": "Sushiiba", "avatar": b"catgirl-png-v1"}]
    assert kawaii.me.nick is None
    assert custom.me.nick == "Custom Helper"
    assert custom.me.calls == []

    # Second run is a complete no-op (zero Discord API calls).
    second = asyncio.run(
        sync_bot_profile(
            bot, target_name="Sushiiba", avatar_path=avatar, marker_path=marker
        )
    )
    assert second == {"username": False, "avatar": False, "nicks_cleared": 0}
    assert len(user.calls) == 1


def test_changing_avatar_file_only_uploads_avatar(tmp_path):
    avatar = tmp_path / "avatar.png"
    avatar.write_bytes(b"v1")
    marker = tmp_path / ".avatar_sha"
    user = _FakeUser("Sushiiba")
    bot = SimpleNamespace(user=user, guilds=[])

    asyncio.run(
        sync_bot_profile(
            bot, target_name="Sushiiba", avatar_path=avatar, marker_path=marker
        )
    )
    assert user.calls == [{"avatar": b"v1"}]

    avatar.write_bytes(b"v2")
    res = asyncio.run(
        sync_bot_profile(
            bot, target_name="Sushiiba", avatar_path=avatar, marker_path=marker
        )
    )
    assert res == {"username": False, "avatar": True, "nicks_cleared": 0}
    assert user.calls == [{"avatar": b"v1"}, {"avatar": b"v2"}]


def test_username_rate_limit_does_not_block_avatar_update(tmp_path):
    avatar = tmp_path / "avatar.png"
    avatar.write_bytes(b"catgirl-png")
    marker = tmp_path / ".avatar_sha"
    user = _FakeUser("Kisk", fail_on=("username",))
    bot = SimpleNamespace(user=user, guilds=[])

    res = asyncio.run(
        sync_bot_profile(
            bot, target_name="Sushiiba", avatar_path=avatar, marker_path=marker
        )
    )
    assert res == {"username": False, "avatar": True, "nicks_cleared": 0}
    assert marker.exists()
    # Combined call failed, then avatar succeeded, then username retry failed.
    assert [set(c) for c in user.calls] == [
        {"username", "avatar"},
        {"avatar"},
        {"username"},
    ]


def test_missing_nickname_permission_does_not_crash(tmp_path):
    avatar = tmp_path / "avatar.png"
    avatar.write_bytes(b"img")
    marker = tmp_path / ".avatar_sha"
    user = _FakeUser("Sushiiba")
    locked = _guild(99, "Kawaii Kisk", forbid=True)
    bot = SimpleNamespace(user=user, guilds=[locked])

    res = asyncio.run(
        sync_bot_profile(
            bot, target_name="Sushiiba", avatar_path=avatar, marker_path=marker
        )
    )
    assert res == {"username": False, "avatar": True, "nicks_cleared": 0}
    assert locked.me.nick == "Kawaii Kisk"
