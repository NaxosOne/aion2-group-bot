"""The buttons under an event message (Tank / Heal / DPS / Leave / Done / Cancel).

The view is "persistent": thanks to fixed custom_ids, the buttons keep
working even after a bot restart (it is re-registered at startup in main.py).
The custom_ids themselves are kept from earlier versions so already
published messages stay clickable.
"""

import asyncio
import functools
import io
import logging
import time

import discord

from . import checkin, config, i18n, theme
from .branding import brand
from .embeds import ROLE_EMOJI, seat_label
from .errors import ViewErrorMixin
from .logic import (
    MOVE_DOWN,
    MOVE_UP,
    ROLES,
    assign,
    class_fits_role,
    classes_for_role,
    has_role_seats,
    reorder_priorities,
    role_slots,
    roles_for_class,
    signup_priority,
)
from .utils import seatchart
from .utils.mentions import join_mentions
from .utils.permissions import member_is_admin, member_is_moderator
from .utils.rsvp import YES
from .utils.text import truncate_field
from .views_common import (
    EVENT_LOCKS,
    archive_event_thread,
    character_option,
    coalesced_refresh_event,
    deliver_event_post,
    forget_event_state,
    is_layout_card,
    refresh_event_message,
)
from .views_conflicts import (
    ClearOtherSignupsView,
    LeaveOtherRunsButton,
    LeaveOtherRunsView,
    SwitchRunView,
    format_event_links,
)
from .views_edit import EventEditModal
from .views_quick_profile import QuickClassView
from .views_rsvp import RSVPView as RSVPView

log = logging.getLogger(__name__)


def pick_default_character(characters: list, role: str):
    """Smartest default character for a multi-character member clicking `role`.

    `characters` is already ordered main-first (`db.get_profiles`). Prefers a
    character whose class AND saved role match `role`, then one whose class
    naturally fits `role`, then one whose saved role is `role`, then the
    member's main (first entry).
    """
    for row in characters:
        if class_fits_role(row["char_class"], role) and row["role"] == role:
            return row
    for row in characters:
        if class_fits_role(row["char_class"], role):
            return row
    for row in characters:
        if row["role"] == role:
            return row
    return characters[0]


class StaffDrawerView(ViewErrorMixin, discord.ui.View):
    """Private staff drawer opened by the quiet ⚙️ button on an event post.

    Shows only the controls the clicking member is allowed to use, keeping the
    public event card focused purely on player sign-up buttons.
    """

    def __init__(
        self,
        signups: "SignupView",
        event,
        lang: str,
        *,
        can_close_edit: bool,
        can_manage_queue: bool,
    ):
        super().__init__(timeout=300)
        self.signups = signups
        self.event = event
        self.lang = lang
        if can_close_edit:
            btn = discord.ui.Button(
                label=i18n.t("signup.btn_edit", lang),
                emoji="✏️",
                style=discord.ButtonStyle.secondary,
                custom_id="staff:edit",
            )
            btn.callback = self._on_edit
            self.add_item(btn)
        if can_manage_queue:
            btn = discord.ui.Button(
                label=i18n.t("signup.btn_manage", lang),
                emoji="🧮",
                style=discord.ButtonStyle.secondary,
                custom_id="staff:queue",
            )
            btn.callback = self._on_queue
            self.add_item(btn)
        if can_close_edit:
            done_btn = discord.ui.Button(
                label=i18n.t("signup.btn_done", lang),
                emoji="✅",
                style=discord.ButtonStyle.secondary,
                custom_id="staff:done",
            )
            done_btn.callback = self._on_done
            self.add_item(done_btn)

            cancel_btn = discord.ui.Button(
                label=i18n.t("signup.btn_cancel", lang),
                emoji="🗑️",
                style=discord.ButtonStyle.danger,
                custom_id="staff:cancel",
            )
            cancel_btn.callback = self._on_cancel
            self.add_item(cancel_btn)

    async def _fresh_open_event(self, interaction: discord.Interaction):
        return await self.signups._load_open_event(
            interaction, self.event["message_id"]
        )

    async def _on_edit(self, interaction: discord.Interaction):
        event = await self._fresh_open_event(interaction)
        if event is None:
            return
        await interaction.response.send_modal(EventEditModal(event, self.lang))

    async def _on_queue(self, interaction: discord.Interaction):
        event = await self._fresh_open_event(interaction)
        if event is None:
            return
        await self.signups._open_queue_for_event(interaction, event, self.lang)

    async def _on_done(self, interaction: discord.Interaction):
        event = await self._fresh_open_event(interaction)
        if event is None:
            return
        await self.signups._complete_event(
            interaction, event, self.lang, from_drawer=True
        )

    async def _on_cancel(self, interaction: discord.Interaction):
        event = await self._fresh_open_event(interaction)
        if event is None:
            return
        await self.signups._cancel_event(
            interaction, event, self.lang, from_drawer=True
        )


class CharacterSelect(discord.ui.Select):
    """Which character the member is bringing to this event."""

    def __init__(
        self, characters: list, current_id: int | None, lang: str = "en", *, guild=None
    ):
        super().__init__(
            placeholder=i18n.t("signup.pick_placeholder", lang),
            options=[
                character_option(row, default=row["id"] == current_id, guild=guild)
                for row in characters
            ],
        )

    async def callback(self, interaction: discord.Interaction):
        await self.view.chosen(interaction, int(self.values[0]))


class CharacterPicker(ViewErrorMixin, discord.ui.View):
    """The ephemeral menu shown to members who registered several characters.

    Short-lived and private to one member, so it needs no persistence: the
    event it belongs to is captured on the instance.
    """

    def __init__(
        self,
        signups: "SignupView",
        event,
        role: str,
        characters: list,
        current_id: int | None,
        switching: bool,
        lang: str = "en",
        *,
        guild=None,
    ):
        super().__init__(timeout=180)
        self.signups = signups
        self.event = event
        self.role = role
        # A member already in the party is only swapping characters; anyone
        # else is joining (or changing role), which re-queues them.
        self.switching = switching
        self.add_item(CharacterSelect(characters, current_id, lang, guild=guild))

    async def chosen(self, interaction: discord.Interaction, character_id: int):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        character = await db.get_character(
            self.event["guild_id"], interaction.user.id, character_id
        )
        if character is None:  # deleted between opening the menu and picking
            await interaction.response.edit_message(
                content=i18n.t("signup.char_gone", lang), view=None
            )
            return

        async with self.signups._locks[self.event["message_id"]]:
            if self.switching:
                await db.set_signup_character(
                    self.event["message_id"], interaction.user.id, character_id
                )
                promo_messages = []
            else:
                (
                    message,
                    _party_before,
                    _party_after,
                    promo_messages,
                ) = await self.signups._perform_join_with_diff(
                    interaction, self.event, self.role, character, lang
                )

        if self.switching:
            await interaction.response.edit_message(
                content=i18n.t(
                    "signup.bringing",
                    lang,
                    name=character["char_name"],
                    title=self.event["title"],
                ),
                view=None,
            )
            await coalesced_refresh_event(
                interaction.client, self.event, refresh_fn=refresh_event_message
            )
            return

        await interaction.response.edit_message(content=message, view=None)
        await coalesced_refresh_event(
            interaction.client, self.event, refresh_fn=refresh_event_message
        )
        await checkin.sync_prompt(interaction.client, self.event)
        if promo_messages:
            await checkin.announce(interaction.followup.send, promo_messages)


def _post_kind(interaction: discord.Interaction, message_id: int) -> bool | None:
    """Whether the event post being edited is an older card, when the click
    came from that very post; None (find out another way) otherwise."""
    message = getattr(interaction, "message", None)
    if message is None or getattr(message, "id", None) != message_id:
        return None
    return is_layout_card(message)


class SignupView(ViewErrorMixin, discord.ui.View):
    # One lock per event message, shared across every SignupView instance (a
    # message may be created by one instance and, after a restart, served by
    # the one re-registered in main.py). Joining, leaving and switching roles
    # each read the party, mutate the DB and diff the result across several
    # awaits; serialising per message keeps that read-modify-diff atomic so
    # concurrent clicks can't double-promote or emit phantom promotions.
    _locks: dict[int, asyncio.Lock] = EVENT_LOCKS

    # Which buttons carry a translatable label; role buttons (tank/heal/dps)
    # keep their emoji-driven tokens untouched.
    _LABELS = {
        "aion2:leave": "signup.btn_leave",
        "aion2:done": "signup.btn_done",
        "aion2:cancel": "signup.btn_cancel",
        "aion2:edit": "signup.btn_edit",
        "aion2:queue": "signup.btn_manage",
    }

    # Staff tools that live behind the ⚙️ drawer. They stay on the class so
    # the instance registered at startup still answers them on older posts
    # that show them, but a freshly drawn post leaves them out: members see
    # one row (the three roles, Leave and ⚙️) and nothing else.
    _DRAWER_ONLY = ("aion2:done", "aion2:cancel", "aion2:edit", "aion2:queue")

    def __init__(
        self,
        lang: str = "en",
        compo: str | None = None,
        *,
        all_handlers: bool = False,
    ):
        super().__init__(timeout=None)
        if not all_handlers:
            for child in list(self.children):
                if getattr(child, "custom_id", None) in self._DRAWER_ONLY:
                    self.remove_item(child)
        for child in self.children:
            custom_id = getattr(child, "custom_id", None)
            key = self._LABELS.get(custom_id)
            if key is not None:
                child.label = i18n.t(key, lang)
            elif custom_id == "aion2:heal":
                # The seat's name depends on the party setup ("Support" in the
                # support party). A label is fixed when the view is sent, so
                # every place that sends this view passes the event's setup.
                child.label = seat_label("heal", compo)

    # ----- Sign-up buttons -----

    @discord.ui.button(
        label="Tank",
        emoji=config.EMOJI_TANK,
        style=discord.ButtonStyle.primary,
        custom_id="aion2:tank",
    )
    async def tank_button(self, interaction: discord.Interaction, _):
        await self._join(interaction, "tank")

    @discord.ui.button(
        label="Heal",
        emoji=config.EMOJI_HEAL,
        style=discord.ButtonStyle.success,
        custom_id="aion2:heal",
    )
    async def heal_button(self, interaction: discord.Interaction, _):
        await self._join(interaction, "heal")

    @discord.ui.button(
        label="DPS",
        emoji=config.EMOJI_DPS,
        style=discord.ButtonStyle.danger,
        custom_id="aion2:dps",
    )
    async def dps_button(self, interaction: discord.Interaction, _):
        await self._join(interaction, "dps")

    @discord.ui.button(
        label="Leave",
        emoji="🚪",
        style=discord.ButtonStyle.secondary,
        custom_id="aion2:leave",
    )
    async def leave_button(self, interaction: discord.Interaction, _):
        await self._leave(interaction)

    @discord.ui.button(
        emoji="⚙️",
        style=discord.ButtonStyle.secondary,
        custom_id="aion2:staff",
    )
    async def staff_button(self, interaction: discord.Interaction, _):
        await self._open_staff_drawer(interaction)

    async def _leave(self, interaction: discord.Interaction):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        event = await self._open_event(interaction)
        if event is None:
            return

        async with self._locks[event["message_id"]]:
            signups_before = await db.get_signups(event["message_id"])
            party_before, _ = assign(event["compo"], event["size"], signups_before)
            removed = await db.remove_signup(event["message_id"], interaction.user.id)
            if removed:
                now = time.time()
                swaps = await checkin.run_autofill(interaction.client, event, now)
                signups_after = await db.get_signups(event["message_id"])
                party_after, _ = assign(event["compo"], event["size"], signups_after)
                confirm_ids = await checkin.unconfirmed_ids(
                    interaction.client, event, now, signups=signups_after
                )
                promo_messages = checkin.change_messages(
                    event,
                    party_before,
                    party_after,
                    list(swaps),
                    lang,
                    skip_user_id=interaction.user.id,
                    confirm_ids=confirm_ids,
                )
            else:
                promo_messages = []

        if not removed:
            await interaction.response.send_message(
                i18n.t("signup.not_signed_up", lang), ephemeral=True
            )
            return

        await self._update_message(interaction, event)
        await interaction.followup.send(i18n.t("signup.left", lang), ephemeral=True)
        await checkin.sync_prompt(interaction.client, event)
        if promo_messages:
            await checkin.announce(interaction.followup.send, promo_messages)

    async def _open_staff_drawer(self, interaction: discord.Interaction):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        event = await self._open_event(interaction)
        if event is None:
            return

        is_creator = interaction.user.id == event["creator_id"]
        is_mod = await member_is_moderator(db, interaction.user)
        is_admin = await member_is_admin(db, interaction.user)
        can_close_edit = is_creator or is_mod
        can_manage_queue = is_admin
        if not (can_close_edit or can_manage_queue):
            await interaction.response.send_message(
                i18n.t("signup.staff_only", lang), ephemeral=True
            )
            return

        drawer = StaffDrawerView(
            self,
            event,
            lang,
            can_close_edit=can_close_edit,
            can_manage_queue=can_manage_queue,
        )
        await interaction.response.send_message(
            i18n.t("signup.staff_title", lang, title=event["title"]),
            view=drawer,
            ephemeral=True,
        )

    @discord.ui.button(
        label="Complete event",
        emoji="✅",
        style=discord.ButtonStyle.secondary,
        custom_id="aion2:done",
        row=1,
    )
    async def done_button(self, interaction: discord.Interaction, _):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        event = await self._open_event(interaction)
        if event is None:
            return
        await self._complete_event(interaction, event, lang)

    async def _complete_event(
        self,
        interaction: discord.Interaction,
        event,
        lang: str,
        *,
        from_drawer: bool = False,
    ):
        db = interaction.client.db
        is_creator = interaction.user.id == event["creator_id"]
        is_mod = await member_is_moderator(db, interaction.user)
        if not (is_creator or is_mod):
            await interaction.response.send_message(
                i18n.t("signup.only_creator_close", lang),
                ephemeral=True,
            )
            return

        # Snapshot seated party & any overlapping same-type open sign-ups
        # before deleting this event's rows so officers can clear them in 1 tap.
        signups = await db.get_signups(event["message_id"])
        party, _ = assign(event["compo"], event["size"], signups)
        overlaps = await db.get_other_open_signups_for_users(
            event["guild_id"],
            [s["user_id"] for s in party],
            activity=event["activity"],
            exclude_message_id=event["message_id"],
        )

        # Completing removes the listing outright: no "completed" post in the
        # channel, just a private confirmation to whoever pressed Done.
        await db.set_status(event["message_id"], "done")
        forget_event_state(event["message_id"])
        done_msg = i18n.t("signup.completed", lang, title=event["title"])
        clear_view = None
        if overlaps:
            event_to_users: dict[int, list[int]] = {}
            other_events = []
            seen_events: set[int] = set()
            unique_users: set[int] = set()
            for row in overlaps:
                mid = row["message_id"]
                event_to_users.setdefault(mid, []).append(row["user_id"])
                unique_users.add(row["user_id"])
                if mid not in seen_events:
                    seen_events.add(mid)
                    other_events.append(row)
            done_msg += "\n" + i18n.t(
                "signup.complete_overlap_note",
                lang,
                count=len(unique_users),
                activity=event["activity"],
                runs=format_event_links(other_events),
            )
            clear_view = ClearOtherSignupsView(event_to_users, event["activity"], lang)
        if from_drawer:
            await interaction.response.edit_message(content=done_msg, view=clear_view)
        elif clear_view is not None:
            await interaction.response.send_message(
                done_msg, view=clear_view, ephemeral=True
            )
        else:
            await interaction.response.send_message(done_msg, ephemeral=True)
        await self._delete_event_voice(interaction, event)
        await interaction.client.get_cog("Groups").delete_event_listing(event)

    @discord.ui.button(
        label="Cancel event",
        emoji="🗑️",
        style=discord.ButtonStyle.secondary,
        custom_id="aion2:cancel",
        row=1,
    )
    async def cancel_button(self, interaction: discord.Interaction, _):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        event = await self._open_event(interaction)
        if event is None:
            return
        await self._cancel_event(interaction, event, lang)

    async def _cancel_event(
        self,
        interaction: discord.Interaction,
        event,
        lang: str,
        *,
        from_drawer: bool = False,
    ):
        db = interaction.client.db
        is_creator = interaction.user.id == event["creator_id"]
        is_mod = await member_is_moderator(db, interaction.user)
        if not (is_creator or is_mod):
            await interaction.response.send_message(
                i18n.t("signup.only_creator_cancel", lang),
                ephemeral=True,
            )
            return

        await db.set_status(event["message_id"], "cancelled")
        event = await db.get_event(event["message_id"])
        signups = await db.get_signups(event["message_id"])
        classes = await db.get_main_classes(
            event["guild_id"], [s["user_id"] for s in signups]
        )
        forget_event_state(event["message_id"])

        party, waitlist = assign(event["compo"], event["size"], signups)
        mentions = join_mentions(s["user_id"] for s in party + waitlist)
        notice = i18n.t(
            "signup.cancelled",
            lang,
            title=event["title"],
            who=interaction.user.mention,
        ) + (f"\n{mentions}" if mentions else "")

        if from_drawer:
            await interaction.response.edit_message(
                content=i18n.t(
                    "signup.cancelled",
                    lang,
                    title=event["title"],
                    who=interaction.user.mention,
                ),
                view=None,
            )
            await refresh_event_message(interaction.client, event)
            channel = interaction.client.get_channel(event["channel_id"])
            if channel is None:
                channel = await interaction.client.fetch_channel(event["channel_id"])
            await channel.send(
                notice, allowed_mentions=discord.AllowedMentions(users=True)
            )
        else:
            await deliver_event_post(
                interaction.response.edit_message,
                event,
                signups,
                classes,
                lang,
                fallback_view=None,
                guild=interaction.guild,
                layout_card=_post_kind(interaction, event["message_id"]),
            )
            await interaction.followup.send(
                notice,
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        await self._delete_event_voice(interaction, event)
        await archive_event_thread(
            interaction.client, event["guild_id"], event["message_id"]
        )

    async def _delete_event_voice(self, interaction, event):
        """Removes the event's temporary voice channel, if it has one."""
        channel_id = event["voice_channel_id"]
        if not channel_id:
            return
        channel = interaction.client.get_channel(channel_id)
        if channel is not None:
            try:
                await channel.delete()
            except discord.HTTPException:
                pass  # already gone or no permission
        await interaction.client.db.clear_voice_channel(event["message_id"])

    @discord.ui.button(
        label="Edit",
        emoji="✏️",
        style=discord.ButtonStyle.secondary,
        custom_id="aion2:edit",
        row=1,
    )
    async def edit_button(self, interaction: discord.Interaction, _):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        event = await self._open_event(interaction)
        if event is None:
            return

        is_creator = interaction.user.id == event["creator_id"]
        is_mod = await member_is_moderator(db, interaction.user)
        if not (is_creator or is_mod):
            await interaction.response.send_message(
                i18n.t("signup.only_creator_edit", lang), ephemeral=True
            )
            return

        await interaction.response.send_modal(EventEditModal(event, lang))

    @discord.ui.button(
        label="Manage queue",
        emoji="🧮",
        style=discord.ButtonStyle.secondary,
        custom_id="aion2:queue",
        row=1,
    )
    async def queue_button(self, interaction: discord.Interaction, _):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        event = await self._open_event(interaction)
        if event is None:
            return
        await self._open_queue_for_event(interaction, event, lang)

    async def _open_queue_for_event(
        self, interaction: discord.Interaction, event, lang: str
    ):
        db = interaction.client.db
        # Managing the queue is a Kisk-admin action.
        if not await member_is_admin(db, interaction.user):
            await interaction.response.send_message(
                i18n.t("signup.only_admin_manage", lang), ephemeral=True
            )
            return

        signups = await db.get_signups(event["message_id"])
        if not signups:
            # Sent on its own: a new message can't be given `view=None`.
            await interaction.response.send_message(
                i18n.t("signup.manage_empty", lang), ephemeral=True
            )
            return
        await interaction.response.send_message(
            **await _queue_reply(event, signups, lang, first=True),
            ephemeral=True,
        )

    # ----- Shared machinery -----

    async def _join(self, interaction: discord.Interaction, role: str):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        event = await self._open_event(interaction)
        if event is None:
            return

        characters = await db.get_profiles(event["guild_id"], interaction.user.id)
        event_type = await db.get_event_type(event["guild_id"], event["activity"])
        checks_class = event_type is None or bool(event_type["class_check"])
        if has_role_seats(event["compo"]) and characters and checks_class:
            # Seats are per role here, so the character has to fit the seat:
            # a sorcerer in the tank seat keeps a real tank on the waitlist.
            # Members with no registered character are taken at their word,
            # and so is everyone on an event type with the check switched off
            # (raids, by default).
            fitting = [c for c in characters if class_fits_role(c["char_class"], role)]
            if not fitting:
                await interaction.response.send_message(
                    self._class_refusal(event, role, characters, lang),
                    ephemeral=True,
                )
                return
            characters = fitting
        existing = await db.get_signup(event["message_id"], interaction.user.id)
        already_in_this_role = existing is not None and existing["role"] == role

        if already_in_this_role:
            if len(characters) > 1:
                picker = CharacterPicker(
                    self,
                    event,
                    role,
                    characters,
                    current_id=existing["character_id"],
                    switching=True,
                    lang=lang,
                    guild=interaction.guild,
                )
                intro = i18n.t(
                    "signup.pick_switch",
                    lang,
                    emoji=ROLE_EMOJI[role],
                    label=seat_label(role, event["compo"]),
                )
                await interaction.response.send_message(
                    intro, view=picker, ephemeral=True
                )
                return
            await interaction.response.send_message(
                i18n.t(
                    "signup.already_role",
                    lang,
                    emoji=ROLE_EMOJI[role],
                    label=seat_label(role, event["compo"]),
                ),
                ephemeral=True,
            )
            return

        # Always seat immediately in-place so the roster updates right under
        # the player's thumb (no off-screen ephemeral dropdown trap).
        chosen = pick_default_character(characters, role) if characters else None
        switching = existing is not None
        other_open = (
            []
            if switching
            else await db.get_user_other_open_events(
                event["guild_id"],
                interaction.user.id,
                activity=event["activity"],
                exclude_message_id=event["message_id"],
            )
        )
        single_signup = False
        if event_type is not None:
            try:
                single_signup = bool(event_type["single_signup"])
            except (KeyError, IndexError):
                single_signup = False
        if other_open and single_signup:
            switch_view = SwitchRunView(
                self,
                event,
                role,
                chosen,
                characters,
                other_open,
                lang,
                guild=interaction.guild,
            )
            await interaction.response.send_message(
                i18n.t(
                    "signup.single_signup_blocked",
                    lang,
                    activity=event["activity"],
                    runs=format_event_links(other_open),
                ),
                view=switch_view,
                ephemeral=True,
            )
            return

        other_ids = [ev["message_id"] for ev in other_open]
        overlap_note = (
            "\n"
            + i18n.t(
                "signup.overlap_heads_up",
                lang,
                activity=event["activity"],
                runs=format_event_links(other_open),
            )
            if other_open
            else ""
        )

        # Hold the per-event lock STRICTLY for the atomic DB + RAM transition
        # and diff computation (<100 us), never across Discord HTTP calls.
        async with self._locks[event["message_id"]]:
            (
                message,
                _party_before,
                party_after,
                promo_messages,
            ) = await self._perform_join_with_diff(
                interaction, event, role, chosen, lang
            )
            seated_now = any(s["user_id"] == interaction.user.id for s in party_after)

        post_kind = _post_kind(interaction, event["message_id"])
        if len(characters) > 1:
            picker = CharacterPicker(
                self,
                event,
                role,
                characters,
                current_id=chosen["id"],
                switching=True,
                lang=lang,
                guild=interaction.guild,
            )
            if other_ids:
                picker.add_item(
                    LeaveOtherRunsButton(other_ids, event["activity"], lang, row=1)
                )
            reply = (
                f"{message}{overlap_note}\n{i18n.t('signup.pick_switch_hint', lang)}"
            )
            await interaction.response.send_message(reply, view=picker, ephemeral=True)
            await coalesced_refresh_event(
                interaction.client,
                event,
                refresh_fn=refresh_event_message,
                layout_card=post_kind,
            )
        elif not characters:
            quick = QuickClassView(event, role, lang, guild=interaction.guild)
            if other_ids:
                quick.add_item(
                    LeaveOtherRunsButton(other_ids, event["activity"], lang, row=2)
                )
            reply = (
                f"{message}{overlap_note}\n{i18n.t('signup.quick_class_prompt', lang)}"
            )
            await interaction.response.send_message(
                reply,
                view=quick,
                ephemeral=True,
            )
            await coalesced_refresh_event(
                interaction.client,
                event,
                refresh_fn=refresh_event_message,
                layout_card=post_kind,
            )
        elif switching and seated_now:
            # Switching role and still seated with 1 character: the live
            # seat move on the card is the whole answer — no chat clutter.
            await self._update_message(interaction, event)
        elif other_ids:
            await interaction.response.send_message(
                f"{message}{overlap_note}",
                view=LeaveOtherRunsView(other_ids, event["activity"], lang),
                ephemeral=True,
            )
            await coalesced_refresh_event(
                interaction.client,
                event,
                refresh_fn=refresh_event_message,
                layout_card=post_kind,
            )
        else:
            await interaction.response.send_message(message, ephemeral=True)
            await coalesced_refresh_event(
                interaction.client,
                event,
                refresh_fn=refresh_event_message,
                layout_card=post_kind,
            )

        await checkin.sync_prompt(interaction.client, event)
        if promo_messages:
            await checkin.announce(interaction.followup.send, promo_messages)

    @staticmethod
    def _class_refusal(event, role: str, characters: list, lang: str) -> str:
        """Why none of the member's characters can take this seat."""
        compo = event["compo"]
        label = seat_label(role, compo)
        classes = ", ".join(classes_for_role(role))
        if len(characters) > 1:
            return i18n.t(
                "signup.class_refused_many", lang, label=label, classes=classes
            )
        character = characters[0]
        allowed = " / ".join(
            seat_label(r, compo) for r in roles_for_class(character["char_class"])
        )
        return i18n.t(
            "signup.class_refused",
            lang,
            label=label,
            classes=classes,
            name=character["char_name"],
            char_class=character["char_class"],
            allowed=allowed,
        )

    async def _perform_join_with_diff(
        self,
        interaction: discord.Interaction,
        event,
        role: str,
        character,
        lang: str = "en",
    ) -> tuple[str, list, list, list[str]]:
        """Atomic state transition for a sign-up inside `EVENT_LOCKS`.

        Returns `(reply, party_before, party_after, promotion_messages)` using
        one single WAL transaction and minimal `assign()` passes.
        """
        db = interaction.client.db
        signups_before = await db.get_signups(event["message_id"])
        party_before, _ = assign(event["compo"], event["size"], signups_before)
        now = time.time()
        live_checkin = checkin.is_live(event, now)
        if hasattr(db, "join_event_atomic"):
            signups = await db.join_event_atomic(
                event["message_id"],
                interaction.user.id,
                interaction.user.display_name,
                role,
                now,
                character["id"] if character else None,
                char_name=character["char_name"] if character else None,
                char_class=character["char_class"] if character else None,
                mark_rsvp_yes=live_checkin,
            )
        else:
            await db.upsert_signup(
                event["message_id"],
                interaction.user.id,
                interaction.user.display_name,
                role,
                now,
                character["id"] if character else None,
            )
            if live_checkin:
                await db.set_rsvp(event["message_id"], interaction.user.id, YES)
            signups = await db.get_signups(event["message_id"])

        party, waitlist = assign(event["compo"], event["size"], signups)
        who = (
            i18n.t("signup.with_character", lang, name=character["char_name"])
            if character
            else ""
        )
        if any(s["user_id"] == interaction.user.id for s in party):
            message = i18n.t(
                "signup.joined",
                lang,
                emoji=ROLE_EMOJI[role],
                label=seat_label(role, event["compo"]),
                who=who,
            )
        else:
            position = next(
                i
                for i, s in enumerate(waitlist, start=1)
                if s["user_id"] == interaction.user.id
            )
            message = i18n.t(
                "signup.waitlisted",
                lang,
                position=position,
                emoji=ROLE_EMOJI[role],
                label=seat_label(role, event["compo"]),
                who=who,
            )

        confirm_ids = await checkin.unconfirmed_ids(
            interaction.client, event, now, signups=signups
        )
        promo_messages = checkin.change_messages(
            event,
            party_before,
            party,
            [],
            lang,
            skip_user_id=interaction.user.id,
            confirm_ids=confirm_ids,
        )
        return message, party_before, party, promo_messages

    async def perform_join(
        self,
        interaction: discord.Interaction,
        event,
        role: str,
        character,
        lang: str = "en",
    ) -> tuple[str, list]:
        """Signs the member up and returns `(reply, party_before)`."""
        message, party_before, _party, _promos = await self._perform_join_with_diff(
            interaction, event, role, character, lang
        )
        return message, party_before

    async def _open_event(self, interaction: discord.Interaction):
        """Finds the event tied to the clicked message, if it's still open."""
        return await self._load_open_event(interaction, interaction.message.id)

    async def _load_open_event(self, interaction: discord.Interaction, message_id: int):
        """Finds an open event by its message id, else replies ephemerally."""
        lang = await i18n.resolve_lang(interaction.client.db, interaction.guild)
        event = await interaction.client.db.get_event(message_id)
        if event is None:
            await interaction.response.send_message(
                i18n.t("signup.event_gone", lang),
                ephemeral=True,
            )
            return None
        if event["status"] != "open":
            message = (
                i18n.t("signup.event_done", lang)
                if event["status"] == "done"
                else i18n.t("signup.event_cancelled", lang)
            )
            await interaction.response.send_message(message, ephemeral=True)
            return None
        return event

    async def _update_message(self, interaction: discord.Interaction, event) -> list:
        """Updates the event post in place and returns the fresh sign-ups.

        Named `_update_message` on purpose: `_refresh` is an internal discord.py
        View method (`View._refresh(components)`), and shadowing it crashes the
        gateway when Discord refreshes the view on a message update.
        """
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        signups = await db.get_signups(event["message_id"])
        classes = await db.get_main_classes(
            event["guild_id"], [s["user_id"] for s in signups]
        )
        # A fresh view rather than `self`: after a restart `self` is the
        # instance registered at startup, whose labels are the defaults, and
        # sending it would rename this event's buttons.
        fallback = SignupView(lang, event["compo"])
        await deliver_event_post(
            interaction.response.edit_message,
            event,
            signups,
            classes,
            lang,
            fallback_view=fallback,
            guild=interaction.guild,
            layout_card=_post_kind(interaction, event["message_id"]),
        )
        return signups

    async def announce_promoted(
        self, interaction, event, party_before: list, swaps: list | tuple = ()
    ):
        """Publicly notifies players whose seat changed because of this click."""
        client = interaction.client
        signups = await client.db.get_signups(event["message_id"])
        party, _ = assign(event["compo"], event["size"], signups)
        lang = await i18n.resolve_lang(client.db, interaction.guild)
        await checkin.announce(
            interaction.followup.send,
            checkin.change_messages(
                event,
                party_before,
                party,
                list(swaps),
                lang,
                skip_user_id=interaction.user.id,
                confirm_ids=await checkin.unconfirmed_ids(client, event, time.time()),
            ),
        )


def _ranked_signups(signups: list) -> list:
    """Sign-ups in queue order: highest admin priority first, then join order."""
    return sorted(signups, key=signup_priority, reverse=True)


# The panel lists this many sign-ups, the most a Discord dropdown can offer.
QUEUE_PANEL_ROWS = 25


# One section of the card may hold this much text; with a waitlist section
# and up to four party sections the card stays under Discord's 6000 total.
QUEUE_SECTION_LIMIT = 900


def _queue_embed(event, signups: list, lang: str, selected: int | None):
    """The queue as the admin sees it, laid out like the event post.

    One section per role with its seats (or one Party section when the event
    has no role seats), then the waitlist in the order it will be called.
    The picked member is marked, so the buttons' target is never in doubt.
    """
    party, waitlist = assign(event["compo"], event["size"], signups)

    def name_of(s) -> str:
        # Names are typed by members: escaped, a stray * or _ can't break the card.
        name = discord.utils.escape_markdown(s["display_name"])
        if s["char_name"]:
            name += f" · {discord.utils.escape_markdown(s['char_name'])}"
        return name

    def line(s, prefix: str) -> str:
        text = f"{prefix} {name_of(s)}"
        return f"➤ **{text}**" if s["user_id"] == selected else text

    embed = discord.Embed(title=f"🎀 {event['title']}", colour=theme.PINK)
    slots = role_slots(event["compo"], event["size"])
    open_slot = f"♡ *{i18n.t('event.open_slot', lang)}*"
    if slots is not None:
        for role in ROLES:
            members = [s for s in party if s["role"] == role]
            rows = [line(s, "•") for s in members]
            rows += [open_slot] * (slots[role] - len(members))
            embed.add_field(
                name=(
                    f"{ROLE_EMOJI[role]} {seat_label(role, event['compo'])} "
                    f"({len(members)}/{slots[role]})"
                ),
                value=truncate_field("\n".join(rows), QUEUE_SECTION_LIMIT),
                inline=False,
            )
    else:
        rows = [line(s, f"• {ROLE_EMOJI[s['role']]}") for s in party]
        embed.add_field(
            name=f"👥 {i18n.t('event.party', lang)} ({len(party)}/{event['size']})",
            value=truncate_field("\n".join(rows) or open_slot, QUEUE_SECTION_LIMIT),
            inline=False,
        )
    if waitlist:
        rows = [
            line(s, f"{position}. {ROLE_EMOJI[s['role']]}")
            for position, s in enumerate(waitlist, start=1)
        ]
        embed.add_field(
            name=f"⏳ {i18n.t('event.waitlist', lang)} ({len(waitlist)})",
            value=truncate_field("\n".join(rows), QUEUE_SECTION_LIMIT),
            inline=False,
        )

    footer = i18n.t("signup.queue_legend", lang)
    if len(signups) > QUEUE_PANEL_ROWS:
        more = len(signups) - QUEUE_PANEL_ROWS
        footer += " · " + i18n.t("signup.queue_more", lang, n=more)
    embed.set_footer(text=footer)
    return brand(embed)


def _queue_panel(
    event,
    signups: list,
    lang: str,
    selected: int | None = None,
    note: str = "",
    choosing_role: bool = False,
    *,
    build_embed: bool = True,
) -> dict:
    """The admin queue panel as message kwargs (content, embed and view)."""
    prefix = f"{note}\n\n" if note else ""
    if not signups:
        return {
            "content": prefix + i18n.t("signup.manage_empty", lang),
            "embed": None,
            "view": None,
        }
    view = QueueManageView(
        event, signups, lang, selected=selected, choosing_role=choosing_role
    )
    if choosing_role:
        target = next(s for s in signups if s["user_id"] == view.selected)
        content = i18n.t("signup.role_pick", lang, name=target["display_name"])
    else:
        content = i18n.t("signup.manage_intro", lang)
    return {
        "content": prefix + content,
        "embed": _queue_embed(event, signups, lang, view.selected)
        if build_embed
        else None,
        "view": view,
    }


def _draw_queue(event, signups: list, lang: str, selected: int | None) -> bytes:
    """The seat chart for this queue as PNG bytes (see utils.seatchart)."""
    labels = {role: seat_label(role, event["compo"]) for role in ROLES}
    labels.update(
        party=i18n.t("event.party", lang),
        waiting=i18n.t("event.waitlist", lang),
        open=i18n.t("event.open_slot", lang),
        seated=i18n.t("signup.chart_seated", lang),
        more=i18n.t("signup.chart_more", lang),
    )
    return seatchart.render(
        event["title"], event["compo"], event["size"], signups, selected, labels
    )


async def _queue_reply(
    event,
    signups: list,
    lang: str,
    selected: int | None = None,
    note: str = "",
    choosing_role: bool = False,
    *,
    first: bool = False,
) -> dict:
    """The queue panel as message kwargs, with the queue drawn as a picture."""
    want_picture = bool(signups) and seatchart.can_draw(
        event["compo"], event["size"], signups
    )
    panel = _queue_panel(
        event,
        signups,
        lang,
        selected,
        note,
        choosing_role,
        build_embed=not want_picture,
    )
    picture = None
    if panel["view"] is not None and want_picture:
        try:
            # Drawing is CPU work: keep it off the event loop.
            picture = await asyncio.to_thread(
                _draw_queue, event, signups, lang, panel["view"].selected
            )
        except Exception:
            log.warning("Seat chart unavailable, using the text card", exc_info=True)
            panel["embed"] = _queue_embed(event, signups, lang, panel["view"].selected)

    files = []
    if picture is not None:
        # A new name each time, so a client never shows a cached older chart.
        name = f"queue-{event['message_id']}-{time.time_ns()}.png"
        # No title: the event's name is drawn at the top of the picture.
        embed = discord.Embed(colour=theme.PINK)
        embed.set_image(url=f"attachment://{name}")
        embed.set_footer(text=i18n.t("signup.chart_legend", lang))
        panel["embed"] = brand(embed)
        files = [discord.File(io.BytesIO(picture), filename=name)]

    if not first:
        panel["attachments"] = files
    elif files:
        panel["file"] = files[0]
    return panel


class QueueSelect(discord.ui.Select):
    """Picks which sign-up the admin is about to move or remove."""

    def __init__(
        self,
        ranked: list,
        party_ids: set,
        selected: int | None,
        lang: str = "en",
        compo: str | None = None,
    ):
        options = []
        for position, s in enumerate(ranked[:25], start=1):
            in_party = s["user_id"] in party_ids
            tag = i18n.t(
                "signup.in_party" if in_party else "signup.waitlisted_tag", lang
            )
            description = f"{tag} · {seat_label(s['role'], compo)}"
            if s["char_name"]:
                description += f" · {s['char_name']}"
            options.append(
                discord.SelectOption(
                    label=f"{position}. {s['display_name']}"[:100],
                    value=str(s["user_id"]),
                    description=description[:100],
                    default=s["user_id"] == selected,
                )
            )
        super().__init__(
            placeholder=i18n.t("signup.queue_placeholder", lang), options=options
        )

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        signups = await interaction.client.db.get_signups(view.event["message_id"])
        await interaction.response.edit_message(
            **await _queue_reply(view.event, signups, view.lang, int(self.values[0]))
        )


class QueueManageView(ViewErrorMixin, discord.ui.View):
    """Admin-only ephemeral controls over an event's sign-up queue.

    Short-lived and private to one admin, so no persistence is needed. Moving a
    sign-up up or down rewrites the stored priorities (see logic.reorder_priorities);
    removing one takes that member off the event. Either way the public event
    message is redrawn and anyone this pushes into the party is pinged, exactly
    like an automatic promotion.
    """

    _BUTTONS = {
        "queue:up": "signup.btn_up",
        "queue:down": "signup.btn_down",
        "queue:role": "signup.btn_role",
        "queue:remove": "signup.btn_remove",
    }
    # The role buttons shown after "Change role", styled like the sign-up ones.
    _ROLE_STYLES = {
        "tank": discord.ButtonStyle.primary,
        "heal": discord.ButtonStyle.success,
        "dps": discord.ButtonStyle.danger,
    }

    def __init__(
        self,
        event,
        signups: list,
        lang: str = "en",
        selected: int | None = None,
        choosing_role: bool = False,
    ):
        super().__init__(timeout=180)
        self.event = event
        self.lang = lang
        ranked = _ranked_signups(signups)
        party, _waitlist = assign(event["compo"], event["size"], signups)
        party_ids = {s["user_id"] for s in party}
        if selected is None or all(s["user_id"] != selected for s in ranked):
            selected = ranked[0]["user_id"] if ranked else None
        self.selected = selected
        for child in self.children:
            key = self._BUTTONS.get(getattr(child, "custom_id", None))
            if key is not None:
                child.label = i18n.t(key, lang)
        if choosing_role:
            current = next(s["role"] for s in ranked if s["user_id"] == selected)
            self._show_role_buttons(current)
        self.add_item(QueueSelect(ranked, party_ids, selected, lang, event["compo"]))

    def _show_role_buttons(self, current_role: str) -> None:
        """Replaces the move buttons with one button per role, plus Back."""
        for child in list(self.children):
            self.remove_item(child)
        for role in ROLES:
            button = discord.ui.Button(
                label=seat_label(role, self.event["compo"]),
                emoji=ROLE_EMOJI[role],
                style=self._ROLE_STYLES[role],
                custom_id=f"queue:role:{role}",
                disabled=role == current_role,  # already theirs
                row=1,
            )
            button.callback = functools.partial(self._set_role, role=role)
            self.add_item(button)
        back = discord.ui.Button(
            label=i18n.t("signup.btn_back", self.lang),
            emoji="↩️",
            style=discord.ButtonStyle.secondary,
            custom_id="queue:back",
            row=1,
        )
        back.callback = self._back
        self.add_item(back)

    @discord.ui.button(
        emoji="⬆️", style=discord.ButtonStyle.primary, custom_id="queue:up", row=1
    )
    async def up_button(self, interaction: discord.Interaction, _):
        await self._move(interaction, MOVE_UP)

    @discord.ui.button(
        emoji="⬇️", style=discord.ButtonStyle.primary, custom_id="queue:down", row=1
    )
    async def down_button(self, interaction: discord.Interaction, _):
        await self._move(interaction, MOVE_DOWN)

    @discord.ui.button(
        emoji="🔀", style=discord.ButtonStyle.secondary, custom_id="queue:role", row=1
    )
    async def role_button(self, interaction: discord.Interaction, _):
        """Step 1 of a role change: show the three role buttons."""
        signups = await interaction.client.db.get_signups(self.event["message_id"])
        picked = any(s["user_id"] == self.selected for s in signups)
        await interaction.response.edit_message(
            **await _queue_reply(
                self.event,
                signups,
                self.lang,
                self.selected if picked else None,
                choosing_role=picked,  # they left meanwhile: just redraw
            )
        )

    async def _back(self, interaction: discord.Interaction):
        signups = await interaction.client.db.get_signups(self.event["message_id"])
        await interaction.response.edit_message(
            **await _queue_reply(self.event, signups, self.lang, self.selected)
        )

    async def _set_role(self, interaction: discord.Interaction, role: str):
        """Step 2: move the picked member to `role`, keeping their queue place.

        An admin's call, so the class table is not consulted. The seat they
        leave goes to the next in line for it, like any freed seat.
        """
        db = interaction.client.db
        message_id = self.event["message_id"]
        async with SignupView._locks[message_id]:
            signups = await db.get_signups(message_id)
            target = next((s for s in signups if s["user_id"] == self.selected), None)
            if target is None or target["role"] == role:
                no_change = True
            else:
                no_change = False
                party_before, _ = assign(
                    self.event["compo"], self.event["size"], signups
                )
                await db.set_signup_role(message_id, self.selected, role)
                signups = await db.get_signups(message_id)
                await self._confirm_if_seated(interaction.client, party_before, signups)
                swaps = await checkin.run_autofill(
                    interaction.client, self.event, time.time(), signups=signups
                )
                if swaps:
                    signups = await db.get_signups(message_id)
                label = seat_label(role, self.event["compo"])
                note = i18n.t(
                    "signup.role_set",
                    self.lang,
                    name=target["display_name"],
                    emoji=ROLE_EMOJI[role],
                    label=label,
                )
                bumped = self._bumped(party_before, signups)
                if bumped:
                    names = ", ".join(f"**{s['display_name']}**" for s in bumped)
                    note += "\n" + i18n.t(
                        "signup.role_bumped_note", self.lang, names=names
                    )
                moved_notice = self._role_change_notice(signups, role, label)

        if no_change:
            await interaction.response.edit_message(
                **await _queue_reply(
                    self.event,
                    signups,
                    self.lang,
                    self.selected if target is not None else None,
                )
            )
            return

        await interaction.response.edit_message(
            **await _queue_reply(self.event, signups, self.lang, self.selected, note)
        )
        await coalesced_refresh_event(
            interaction.client, self.event, refresh_fn=refresh_event_message
        )
        await checkin.sync_prompt(interaction.client, self.event)
        await self._announce_promoted(
            interaction,
            party_before,
            signups,
            swaps,
            moved=moved_notice,
            bumped=bumped,
        )

    def _bumped(self, party_before: list, signups: list) -> list:
        """Members a role change pushed out of the party, in queue order."""
        party, _ = assign(self.event["compo"], self.event["size"], signups)
        seated = {s["user_id"] for s in party}
        was_seated = {s["user_id"] for s in party_before}
        return [
            s
            for s in _ranked_signups(signups)
            if s["user_id"] in was_seated
            and s["user_id"] not in seated
            and s["user_id"] != self.selected
        ]

    def _role_change_notice(self, signups: list, role: str, label: str) -> str:
        """Tells the moved member their new role and where that leaves them."""
        party, waitlist = assign(self.event["compo"], self.event["size"], signups)
        fields = {
            "mention": f"<@{self.selected}>",
            "emoji": ROLE_EMOJI[role],
            "label": label,
            "title": self.event["title"],
        }
        if any(s["user_id"] == self.selected for s in party):
            return i18n.t("signup.role_changed_party", self.lang, **fields)
        position = next(
            i for i, s in enumerate(waitlist, start=1) if s["user_id"] == self.selected
        )
        return i18n.t(
            "signup.role_changed_waitlist", self.lang, position=position, **fields
        )

    @discord.ui.button(
        emoji="🚫", style=discord.ButtonStyle.danger, custom_id="queue:remove", row=1
    )
    async def remove_button(self, interaction: discord.Interaction, _):
        db = interaction.client.db
        async with SignupView._locks[self.event["message_id"]]:
            signups = await db.get_signups(self.event["message_id"])
            target = next((s for s in signups if s["user_id"] == self.selected), None)
            if target is not None:
                party_before, _ = assign(
                    self.event["compo"], self.event["size"], signups
                )
                await db.remove_signup(self.event["message_id"], self.selected)
                swaps = await checkin.run_autofill(
                    interaction.client, self.event, time.time()
                )
                signups = await db.get_signups(self.event["message_id"])

        if target is None:
            await interaction.response.edit_message(
                **await _queue_reply(self.event, signups, self.lang)
            )
            return

        note = i18n.t("signup.removed", self.lang, name=target["display_name"])
        await interaction.response.edit_message(
            **await _queue_reply(self.event, signups, self.lang, note=note)
        )
        await coalesced_refresh_event(
            interaction.client, self.event, refresh_fn=refresh_event_message
        )
        await checkin.sync_prompt(interaction.client, self.event)
        await self._announce_promoted(interaction, party_before, signups, swaps)

    async def _move(self, interaction: discord.Interaction, direction: str):
        db = interaction.client.db
        async with SignupView._locks[self.event["message_id"]]:
            signups = await db.get_signups(self.event["message_id"])
            ordered_ids = [s["user_id"] for s in _ranked_signups(signups)]
            found = self.selected in ordered_ids
            if found:
                party_before, _ = assign(
                    self.event["compo"], self.event["size"], signups
                )
                priorities = reorder_priorities(ordered_ids, self.selected, direction)
                await db.set_signup_priorities(self.event["message_id"], priorities)
                signups = await db.get_signups(self.event["message_id"])
                await self._confirm_if_seated(interaction.client, party_before, signups)

        if not found:
            await interaction.response.edit_message(
                **await _queue_reply(self.event, signups, self.lang)
            )
            return

        await interaction.response.edit_message(
            **await _queue_reply(self.event, signups, self.lang, self.selected)
        )
        await coalesced_refresh_event(
            interaction.client, self.event, refresh_fn=refresh_event_message
        )
        await checkin.sync_prompt(interaction.client, self.event)
        await self._announce_promoted(interaction, party_before, signups)

    async def _confirm_if_seated(self, client, party_before: list, signups: list):
        """Counts a player an admin just moved into the party as coming.

        While the check-in is out, an unconfirmed seat can be handed to a
        ready waitlisted player. An admin who seats someone by hand has made
        that call already, so the timed pass must not undo it a minute later.
        The panel's event row dates from when it was opened: re-read it.
        """
        event = await client.db.get_event(self.event["message_id"])
        if event is None or not checkin.is_live(event, time.time()):
            return
        party, _ = assign(event["compo"], event["size"], signups)
        was_seated = self.selected in {s["user_id"] for s in party_before}
        if not was_seated and self.selected in {s["user_id"] for s in party}:
            await client.db.set_rsvp(event["message_id"], self.selected, YES)

    async def _announce_promoted(
        self,
        interaction,
        party_before: list,
        signups: list,
        swaps: list | tuple = (),
        moved: str | None = None,
        bumped: list | tuple = (),
    ):
        """Tells the event's channel whose seat changed after an admin action.

        `moved` is the notice for a member whose role the admin changed; it
        already says where they stand, so they get no second ping. `bumped`
        are the members that change pushed back onto the waitlist.
        """
        client = interaction.client
        party, _ = assign(self.event["compo"], self.event["size"], signups)
        messages = checkin.change_messages(
            self.event,
            party_before,
            party,
            list(swaps),
            self.lang,
            skip_user_id=self.selected if moved else None,
            confirm_ids=await checkin.unconfirmed_ids(client, self.event, time.time()),
        )
        if moved:
            messages.insert(0, moved)
        if bumped:
            messages.append(
                i18n.t(
                    "signup.role_bumped",
                    self.lang,
                    mentions=join_mentions([s["user_id"] for s in bumped]),
                    title=self.event["title"],
                )
            )
        if not messages:
            return
        channel = client.get_channel(self.event["channel_id"])
        if channel is None:
            channel = await client.fetch_channel(self.event["channel_id"])
        await checkin.announce(channel.send, messages)


class RetiredButtonsView(ViewErrorMixin, discord.ui.View):
    """Answers the Calendar and Invite LFG buttons left on older listings.

    SignupView no longer has those two buttons, but a listing posted before
    they were dropped keeps showing them until it is next redrawn. A click on
    one redraws the listing with the current buttons instead of failing.
    """

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Calendar", custom_id="aion2:ics")
    async def ics_button(self, interaction: discord.Interaction, _):
        await self._redraw(interaction)

    @discord.ui.button(label="Invite LFG", custom_id="aion2:lfg")
    async def lfg_button(self, interaction: discord.Interaction, _):
        await self._redraw(interaction)

    async def _redraw(self, interaction: discord.Interaction):
        db = interaction.client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        event = await db.get_event(interaction.message.id)
        if event is not None:
            signups = await db.get_signups(event["message_id"])
            classes = await db.get_main_classes(
                event["guild_id"], [s["user_id"] for s in signups]
            )
            await deliver_event_post(
                interaction.response.edit_message,
                event,
                signups,
                classes,
                lang,
                fallback_view=SignupView(lang, event["compo"]),
                guild=interaction.guild,
                layout_card=_post_kind(interaction, event["message_id"]),
            )
        else:
            await interaction.response.edit_message(view=SignupView(lang, None))
        await interaction.followup.send(
            i18n.t("signup.button_retired", lang), ephemeral=True
        )
