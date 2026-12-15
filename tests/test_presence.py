"""The bot's presence text. Run: pytest"""

from bot import config
from bot.embeds import ACTIVITY_EMOJI, PRESENCE_ACTIVITY_EMOJI
from bot.utils.emoji import CUSTOM_EMOJI_RE


def test_presence_emojis_are_never_custom():
    # Discord prints a bot's presence literally, so a custom emoji would show
    # as its raw <:rift:154256...> code instead of an icon.
    for activity, emoji in PRESENCE_ACTIVITY_EMOJI.items():
        assert not CUSTOM_EMOJI_RE.match(emoji), activity


def test_presence_uses_the_built_in_defaults():
    for activity, default in config.DEFAULT_EMOJI_ACTIVITY.items():
        assert PRESENCE_ACTIVITY_EMOJI[activity] == default


def test_both_mappings_cover_the_same_activities():
    # Including the French labels events created by earlier versions carry.
    assert set(PRESENCE_ACTIVITY_EMOJI) == set(ACTIVITY_EMOJI)
    assert "Donjon" in PRESENCE_ACTIVITY_EMOJI


def test_short_when_uses_unambiguous_month_name(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from bot.cogs.groups import Groups

    tz = ZoneInfo("America/Los_Angeles")
    monkeypatch.setattr(config, "TIMEZONE", tz)
    cog = Groups.__new__(Groups)
    ts = int(datetime(2027, 10, 1, 20, 0, tzinfo=tz).timestamp())
    out = cog._short_when(ts)
    assert "Oct 1 20:00" in out
    assert "01/10" not in out
