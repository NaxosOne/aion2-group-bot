"""Cross-event sign-up conflict helpers: switching runs and clearing cleared players.

Addresses two recurring raid-night headaches:
  1. A member who is already signed up for another open run of the same event
     type sees a heads-up with a 1-tap button to drop their other spot (or,
     when the event type enables `single_signup`, a 1-tap Switch button instead
     of double-booking).
  2. When an officer completes a run, if any cleared party members are still
     signed up on other upcoming open runs of the same type, the completion
     confirmation offers a 1-tap button to remove them from those other sheets
     (and promote anyone waiting there).
"""

import time

import discord

from . import checkin, i18n
from .errors import ViewErrorMixin
from .logic import assign
from .views_common import EVENT_LOCKS, coalesced_refresh_event, refresh_event_message
from .views_quick_profile import QuickClassView


def format_event_links(events) -> str:
    """Clickable jump links (with short date when scheduled) for open events."""
    parts = []
    for ev in events:
        url = (
            f"https://discord.com/channels/{ev['guild_id']}"
            f"/{ev['channel_id']}/{ev['message_id']}"
        )
        part = f"[**{ev['title']}**]({url})"
        if ev["starts_at"]:
            part += f" (<t:{ev['starts_at']}:d>)"
        parts.append(part)
    return ", ".join(parts)


async def remove_users_from_events(
    client, event_ids_to_users: dict[int, list[int]], lang: str
) -> list[tuple[str, int]]:
    """Removes users from open events, redrawing cards and promoting waitlists.

    Each event is mutated under its own per-event lock so concurrent clicks on
    those listings stay consistent. Returns `[(event_title, removed_count)]`
    for every event where at least one sign-up was actually removed.
    """
    db = client.db
    summary: list[tuple[str, int]] = []
    for msg_id, user_ids in event_ids_to_users.items():
        unique_ids = list(dict.fromkeys(user_ids))
        if not unique_ids:
            continue
        async with EVENT_LOCKS[msg_id]:
            event = await db.get_event(msg_id)
            if event is None or event["status"] != "open":
                continue
            signups_before = await db.get_signups(msg_id)
            party_before, _ = assign(event["compo"], event["size"], signups_before)
            removed = 0
            for uid in unique_ids:
                if await db.remove_signup(msg_id, uid):
                    removed += 1
            if not removed:
                continue
            now = time.time()
            swaps = await checkin.run_autofill(client, event, now)
            signups_after = await db.get_signups(msg_id)
            party_after, _ = assign(event["compo"], event["size"], signups_after)
            messages = checkin.change_messages(
                event,
                party_before,
                party_after,
                list(swaps),
                lang,
                confirm_ids=await checkin.unconfirmed_ids(
                    client, event, now, signups=signups_after
                ),
            )
        try:
            await coalesced_refresh_event(
                client, event, refresh_fn=refresh_event_message
            )
        except discord.HTTPException:
            pass
        await checkin.sync_prompt(client, event)
        if messages:
            channel = client.get_channel(event["channel_id"])
            if channel is None:
                try:
                    channel = await client.fetch_channel(event["channel_id"])
                except discord.HTTPException:
                    channel = None
            if channel is not None:
                await checkin.announce(channel.send, messages)
        summary.append((event["title"], removed))
    return summary


class LeaveOtherRunsButton(discord.ui.Button):
    """1-tap button to drop the caller's sign-up on other open same-type runs."""

    def __init__(
        self,
        other_event_ids: list[int],
        activity: str,
        lang: str,
        *,
        row: int | None = None,
    ):
        super().__init__(
            label=i18n.t("signup.btn_leave_other_runs", lang, activity=activity)[:80],
            emoji="👋",
            style=discord.ButtonStyle.secondary,
            row=row,
        )
        self.other_event_ids = list(other_event_ids)
        self.lang = lang

    async def callback(self, interaction: discord.Interaction):
        summary = await remove_users_from_events(
            interaction.client,
            {oid: [interaction.user.id] for oid in self.other_event_ids},
            self.lang,
        )
        if summary:
            note = i18n.t(
                "signup.left_other_runs",
                self.lang,
                runs=", ".join(f"**{title}**" for title, _ in summary),
            )
        else:
            note = i18n.t("signup.left_other_runs_none", self.lang)

        parent = self.view
        if isinstance(parent, LeaveOtherRunsView):
            await interaction.response.edit_message(content=note, view=None)
            return
        if parent is not None:
            parent.remove_item(self)
        existing_text = getattr(interaction.message, "content", "") or ""
        new_content = f"{existing_text}\n\n{note}" if existing_text else note
        next_view = parent if (parent is not None and parent.children) else None
        await interaction.response.edit_message(content=new_content, view=next_view)


class LeaveOtherRunsView(ViewErrorMixin, discord.ui.View):
    """Standalone ephemeral view holding only the 'leave other runs' button."""

    def __init__(self, other_event_ids: list[int], activity: str, lang: str):
        super().__init__(timeout=300)
        self.add_item(LeaveOtherRunsButton(other_event_ids, activity, lang))


class SwitchRunView(ViewErrorMixin, discord.ui.View):
    """Shown when `single_signup` is enabled and the player is in another run."""

    def __init__(
        self,
        signups,
        target_event,
        role: str,
        chosen_char,
        characters: list,
        other_events: list,
        lang: str,
        *,
        guild=None,
    ):
        super().__init__(timeout=300)
        self.signups = signups
        self.target_event = target_event
        self.role = role
        self.chosen_char = chosen_char
        self.characters = list(characters)
        self.other_events = list(other_events)
        self.lang = lang
        self.guild = guild

        btn = discord.ui.Button(
            label=i18n.t("signup.btn_switch_run", lang)[:80],
            emoji="🔁",
            style=discord.ButtonStyle.primary,
        )
        btn.callback = self._on_switch
        self.add_item(btn)

    async def _on_switch(self, interaction: discord.Interaction):
        from .views import CharacterPicker

        db = interaction.client.db
        target = await db.get_event(self.target_event["message_id"])
        if target is None:
            await interaction.response.edit_message(
                content=i18n.t("signup.event_gone", self.lang), view=None
            )
            return
        if target["status"] != "open":
            key = (
                "signup.event_done"
                if target["status"] == "done"
                else "signup.event_cancelled"
            )
            await interaction.response.edit_message(
                content=i18n.t(key, self.lang), view=None
            )
            return

        left = await remove_users_from_events(
            interaction.client,
            {ev["message_id"]: [interaction.user.id] for ev in self.other_events},
            self.lang,
        )

        async with EVENT_LOCKS[target["message_id"]]:
            (
                message,
                party_before,
                party_after,
                promo_messages,
            ) = await self.signups._perform_join_with_diff(
                interaction, target, self.role, self.chosen_char, self.lang
            )
        if left:
            message += "\n" + i18n.t(
                "signup.left_other_runs",
                self.lang,
                runs=", ".join(f"**{title}**" for title, _ in left),
            )
        next_view = None
        if len(self.characters) > 1:
            next_view = CharacterPicker(
                self.signups,
                target,
                self.role,
                self.characters,
                current_id=self.chosen_char["id"],
                switching=True,
                lang=self.lang,
                guild=self.guild,
            )
            message += f"\n{i18n.t('signup.pick_switch_hint', self.lang)}"
        elif not self.characters:
            next_view = QuickClassView(target, self.role, self.lang, guild=self.guild)
            message += f"\n{i18n.t('signup.quick_class_prompt', self.lang)}"
        await interaction.response.edit_message(content=message, view=next_view)
        await coalesced_refresh_event(
            interaction.client, target, refresh_fn=refresh_event_message
        )
        await checkin.sync_prompt(interaction.client, target)
        if promo_messages:
            await checkin.announce(interaction.followup.send, promo_messages)


class ClearOtherSignupsView(ViewErrorMixin, discord.ui.View):
    """Offered on event completion to remove cleared players from other runs."""

    def __init__(self, event_to_users: dict[int, list[int]], activity: str, lang: str):
        super().__init__(timeout=600)
        self.event_to_users = {k: list(v) for k, v in event_to_users.items()}
        self.activity = activity
        self.lang = lang

        btn = discord.ui.Button(
            label=i18n.t("signup.btn_clear_other_runs", lang, activity=activity)[:80],
            emoji="🧹",
            style=discord.ButtonStyle.primary,
        )
        btn.callback = self._on_clear
        self.add_item(btn)

    async def _on_clear(self, interaction: discord.Interaction):
        summary = await remove_users_from_events(
            interaction.client, self.event_to_users, self.lang
        )
        if summary:
            total = sum(count for _, count in summary)
            runs = ", ".join(f"**{title}** ({count})" for title, count in summary)
            content = i18n.t(
                "signup.cleared_other_runs", self.lang, count=total, runs=runs
            )
        else:
            content = i18n.t("signup.cleared_other_runs_none", self.lang)
        await interaction.response.edit_message(content=content, view=None)
