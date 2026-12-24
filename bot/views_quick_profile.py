"""Just-in-time 1-tap class & IGN setup shown to newcomers inside sign-up.

A player who taps a role button without having run `/profile set` is seated
straight away (never blocked), then offered one row of class buttons inside
their private confirmation. One tap saves their class, puts their emblem on
the live roster, and optionally lets them set a different in-game name.
"""

import discord

from . import config, i18n
from .errors import ModalErrorMixin, ViewErrorMixin
from .logic import class_fits_role, roles_for_class
from .utils import app_emojis
from .views_common import EVENT_LOCKS, coalesced_refresh_event, refresh_event_message


def ordered_classes_for_role(role: str) -> list[str]:
    """Aion 2 classes ordered with those naturally fitting `role` first."""
    all_classes = list(config.CLASS_EMOJI)
    matching = [c for c in all_classes if class_fits_role(c, role)]
    rest = [c for c in all_classes if c not in matching]
    return matching + rest


class QuickIgnModal(ModalErrorMixin, discord.ui.Modal):
    """Optional 1-field modal to set a character's in-game name."""

    def __init__(self, event, character_id: int, lang: str):
        super().__init__(title=i18n.t("signup.ign_modal_title", lang)[:45])
        self.event = event
        self.character_id = character_id
        self.lang = lang
        self.char_name = discord.ui.TextInput(
            label=i18n.t("signup.ign_field_label", lang)[:45],
            max_length=32,
            placeholder="e.g. Gwen",
        )
        self.add_item(self.char_name)

    async def on_submit(self, interaction: discord.Interaction):
        name = self.char_name.value.strip()
        db = interaction.client.db
        ok = await db.rename_character(
            self.event["guild_id"], interaction.user.id, self.character_id, name
        )
        if not ok:
            await interaction.response.send_message(
                i18n.t("signup.ign_duplicate", self.lang, name=name),
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            i18n.t("signup.ign_saved", self.lang, name=name),
            ephemeral=True,
        )
        fresh = await db.get_event(self.event["message_id"])
        if fresh is not None and fresh["status"] == "open":
            await refresh_event_message(interaction.client, fresh)


class QuickIgnView(ViewErrorMixin, discord.ui.View):
    """Single optional button shown after saving a newcomer's class."""

    def __init__(self, event, character_id: int, lang: str):
        super().__init__(timeout=300)
        self.event = event
        self.character_id = character_id
        self.lang = lang
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.label = i18n.t("signup.btn_set_ign", lang)

    @discord.ui.button(
        label="Set in-game name",
        emoji="✏️",
        style=discord.ButtonStyle.secondary,
    )
    async def set_ign_button(self, interaction: discord.Interaction, _):
        await interaction.response.send_modal(
            QuickIgnModal(self.event, self.character_id, self.lang)
        )


class _QuickClassButton(discord.ui.Button):
    def __init__(self, char_class: str, *, highlight: bool, row: int, guild=None):
        super().__init__(
            label=char_class,
            emoji=app_emojis.class_emoji(char_class, guild=guild) or None,
            style=(
                discord.ButtonStyle.primary
                if highlight
                else discord.ButtonStyle.secondary
            ),
            row=row,
        )
        self.char_class = char_class

    async def callback(self, interaction: discord.Interaction):
        await self.view.chosen(interaction, self.char_class)


class QuickClassView(ViewErrorMixin, discord.ui.View):
    """1-tap class picker shown privately to a member who has no profile yet."""

    def __init__(self, event, role: str, lang: str = "en", *, guild=None):
        super().__init__(timeout=300)
        self.event = event
        self.role = role
        self.lang = lang
        classes = ordered_classes_for_role(role)
        # Two neat rows of up to 4 buttons each (8 Aion 2 classes).
        for idx, char_class in enumerate(classes[:10]):
            self.add_item(
                _QuickClassButton(
                    char_class,
                    highlight=class_fits_role(char_class, role),
                    row=idx // 4,
                    guild=guild,
                )
            )

    async def chosen(self, interaction: discord.Interaction, char_class: str):
        db = interaction.client.db
        natural_roles = roles_for_class(char_class)
        saved_role = self.role if self.role in natural_roles else natural_roles[0]
        display_name = interaction.user.display_name.strip()[:32] or "Player"
        char_id = await db.add_character(
            self.event["guild_id"],
            interaction.user.id,
            display_name,
            char_class,
            saved_role,
            make_main=True,
        )
        async with EVENT_LOCKS[self.event["message_id"]]:
            fresh = await db.get_event(self.event["message_id"])
            if fresh is not None and fresh["status"] == "open":
                await db.set_signup_character(
                    self.event["message_id"], interaction.user.id, char_id
                )
            else:
                fresh = None
        if fresh is not None:
            await interaction.response.edit_message(
                content=i18n.t(
                    "signup.quick_class_saved",
                    self.lang,
                    char_class=char_class,
                ),
                view=QuickIgnView(fresh, char_id, self.lang),
            )
            await coalesced_refresh_event(
                interaction.client, fresh, refresh_fn=refresh_event_message
            )
            return
        await interaction.response.edit_message(
            content=i18n.t(
                "signup.quick_class_saved", self.lang, char_class=char_class
            ),
            view=None,
        )
