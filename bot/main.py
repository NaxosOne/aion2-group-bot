"""Bot entry point: `python -m bot.main`."""

import hashlib
import json
import os
from pathlib import Path

import discord
from discord import app_commands
from discord.app_commands import Translator, locale_str
from discord.ext import commands

from . import config, i18n
from .cogs.lfg import LfgBoardView
from .cogs.onboarding import OnboardButton
from .cogs.panel import PanelView
from .cogs.polls import AvailabilityView, VoteView
from .cogs.recruitment import ApplyButton, DecisionButton
from .cogs.timers import TimersBoardView
from .db import Database
from .errors import report_error
from .utils.app_emojis import invalidate_guild_emoji_cache, sync_application_emojis
from .utils.bot_profile import sync_bot_profile
from .views import RetiredButtonsView, RSVPView, SignupView


class KiskTranslator(Translator):
    async def translate(self, string: locale_str, locale, context) -> str | None:
        key = string.extras.get("key")
        if key is None:
            return None
        lang = i18n.normalize_locale(str(locale))
        text = i18n.t(key, lang)
        # t() echoes the raw key back when the catalog has no entry; treat that
        # as "no translation" so discord.py keeps the command's base string.
        # (Catalog keys are dotted identifiers, never real prose, so a genuine
        # translation can't collide with its own key.)
        return None if text == key else text


class GroupBot(commands.Bot):
    def __init__(self):
        # The "members" intent (enabled on the developer portal) lets the bot
        # greet newcomers; everything else works through commands and buttons.
        intents = discord.Intents.default()
        intents.members = True
        super().__init__(command_prefix="!", intents=intents)
        self.db = Database(config.DB_PATH)
        self._profile_synced = False

    async def setup_hook(self):
        self.tree.on_error = self.on_tree_error
        await self.db.connect()
        await sync_application_emojis(self)
        await self.tree.set_translator(KiskTranslator())

        # Re-register the persistent views so the buttons of already
        # published messages keep working after a restart.
        self.add_view(SignupView(all_handlers=True))
        self.add_view(RetiredButtonsView())
        self.add_view(RSVPView())
        self.add_view(VoteView())
        self.add_view(AvailabilityView())
        self.add_view(PanelView())
        self.add_view(LfgBoardView())
        self.add_view(TimersBoardView())

        # The onboarding DM button carries its guild id in the custom_id, so it
        # is registered as a dynamic item rather than a fixed persistent view.
        self.add_dynamic_items(OnboardButton)
        self.add_dynamic_items(ApplyButton)
        self.add_dynamic_items(DecisionButton)

        await self.load_extension("bot.cogs.groups")
        await self.load_extension("bot.cogs.profiles")
        await self.load_extension("bot.cogs.legion")
        await self.load_extension("bot.cogs.polls")
        await self.load_extension("bot.cogs.lfg")
        await self.load_extension("bot.cogs.dashboard")
        await self.load_extension("bot.cogs.panel")
        await self.load_extension("bot.cogs.event_types")
        await self.load_extension("bot.cogs.timers")
        await self.load_extension("bot.cogs.onboarding")
        await self.load_extension("bot.cogs.settings")
        await self.load_extension("bot.cogs.recruitment")

        await self._sync_commands_if_changed()

    def _command_tree_marker(self) -> Path:
        return Path(config.DB_PATH).resolve().parent / ".command_tree_sha256"

    async def _command_tree_digest(self, guild: discord.Object | None) -> str:
        payload = await self.tree._get_all_commands(guild=guild)
        raw = json.dumps(
            {"guild": config.GUILD_ID, "commands": payload},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    async def _sync_commands_if_changed(self) -> None:
        guild = discord.Object(id=config.GUILD_ID) if config.GUILD_ID else None
        if guild is not None:
            self.tree.copy_global_to(guild=guild)

        marker = self._command_tree_marker()
        force = os.getenv("FORCE_COMMAND_SYNC", "").lower() in ("1", "true", "yes")
        digest: str | None = None
        if not force:
            try:
                digest = await self._command_tree_digest(guild)
                if (
                    marker.is_file()
                    and marker.read_text(encoding="utf-8").strip() == digest
                ):
                    return
            except Exception:
                digest = None

        if guild is not None:
            try:
                await self.tree.sync(guild=guild)
            except discord.Forbidden:
                raise SystemExit(
                    f"Discord refused to register the commands on server "
                    f"{config.GUILD_ID} (403 Missing Access). Two usual causes:\n"
                    "  1. The bot isn't a member of that server yet, or was invited "
                    "without the `applications.commands` scope\n"
                    "     -> re-invite it: developer portal > OAuth2 > URL Generator, "
                    "tick BOTH `bot` and `applications.commands`, open the URL.\n"
                    "  2. GUILD_ID in .env isn't your server's ID (right-click the "
                    "server name > Copy Server ID)."
                ) from None
        else:
            await self.tree.sync()

        if digest is not None:
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(digest + "\n", encoding="utf-8")
            except OSError:
                pass

    async def on_tree_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        """Without this, an unexpected error leaves Discord waiting and the
        user sees "the application did not respond". Log it, and always tell
        the user something."""
        await report_error(
            interaction,
            error,
            interaction.command.name if interaction.command else "an interaction",
        )

    async def on_ready(self):
        print(f"Logged in as {self.user} (id {self.user.id})")
        if not self._profile_synced:
            self._profile_synced = True
            changed = await sync_bot_profile(self)
            if any(changed.values()):
                print(f"Synced bot profile: {changed}")

    async def on_guild_emojis_update(self, guild, _before, _after):
        invalidate_guild_emoji_cache(guild.id)

    async def close(self):
        await self.db.close()
        await super().close()


def main():
    if not config.TOKEN:
        raise SystemExit(
            "DISCORD_TOKEN is missing: copy .env.example to .env and fill in "
            "the bot token (see README.md)."
        )
    try:
        GroupBot().run(config.TOKEN)
    except discord.PrivilegedIntentsRequired:
        raise SystemExit(
            "A setting is missing on the Discord developer portal:\n"
            "your application -> Bot tab -> enable “SERVER MEMBERS INTENT”\n"
            "(needed to greet new members), then restart the bot."
        ) from None


if __name__ == "__main__":
    main()
