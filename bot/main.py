"""Bot entry point: `python -m bot.main`."""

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
from .utils.app_emojis import sync_application_emojis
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

        if config.GUILD_ID:
            # Single-guild sync: the commands show up right away.
            guild = discord.Object(id=config.GUILD_ID)
            self.tree.copy_global_to(guild=guild)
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
        changed = await sync_bot_profile(self)
        if any(changed.values()):
            print(f"Synced bot profile: {changed}")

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
