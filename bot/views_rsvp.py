"""The two buttons under an are-you-coming RSVP prompt."""

import time

import discord

from . import checkin, i18n
from .embeds import same_role_note
from .errors import ViewErrorMixin
from .logic import assign
from .redraw import PROMPT_REDRAWER
from .utils.rsvp import NO, YES
from .views_common import EVENT_LOCKS, coalesced_refresh_event, refresh_event_message


class RSVPView(ViewErrorMixin, discord.ui.View):
    """The two buttons under an 'are you coming?' prompt.

    Persistent (fixed custom_ids). The prompt is a separate message, so its
    buttons find their event through `events.rsvp_prompt_id`.

    Anyone signed up may answer, party or waitlist. "Can't make it" gives the
    seat up at once; a waitlisted "I'm coming" marks the member as ready to
    take a seat nobody confirmed (see `checkin.run_autofill`).
    """

    _LABELS = {
        "rsvp:yes": "rsvp.btn_coming",
        "rsvp:no": "rsvp.btn_not_coming",
    }

    def __init__(self, lang: str = "en"):
        super().__init__(timeout=None)
        for child in self.children:
            key = self._LABELS.get(getattr(child, "custom_id", None))
            if key is not None:
                child.label = i18n.t(key, lang)

    @discord.ui.button(
        label="I'm coming",
        emoji="✅",
        style=discord.ButtonStyle.success,
        custom_id="rsvp:yes",
    )
    async def coming(self, interaction: discord.Interaction, _):
        await self._respond(interaction, YES)

    @discord.ui.button(
        label="Can't make it",
        emoji="❌",
        style=discord.ButtonStyle.secondary,
        custom_id="rsvp:no",
    )
    async def not_coming(self, interaction: discord.Interaction, _):
        await self._respond(interaction, NO)

    async def _respond(self, interaction: discord.Interaction, status: str):
        client = interaction.client
        db = client.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        found = await db.get_event_by_rsvp_prompt(interaction.message.id)
        if found is None:
            await interaction.response.send_message(
                i18n.t("rsvp.inactive", lang), ephemeral=True
            )
            return

        message_id = found["message_id"]
        user_id = interaction.user.id
        # Acknowledge now: a check-in pings everyone at once, the taps queue on
        # the event's lock, and Discord drops a click left unanswered for three
        # seconds. Everything after this goes through follow-ups and edits.
        await interaction.response.defer()
        async with EVENT_LOCKS[message_id]:
            # Re-read under the lock: the event may have been cancelled,
            # completed or given a newer prompt since the click. A reschedule
            # wipes the answers and re-arms the check-in (rsvp_sent = 0); until
            # the new prompt is posted, this one is for the old time and must
            # not take answers that could move a seat.
            event = await db.get_event(message_id)
            if (
                event is None
                or event["status"] != "open"
                or not event["rsvp_sent"]
                or event["rsvp_prompt_id"] != interaction.message.id
            ):
                inactive = True
            else:
                inactive = False
                signups = await db.get_signups(message_id)
                not_signed = user_id not in {s["user_id"] for s in signups}
                if not not_signed:
                    party_before, _ = assign(event["compo"], event["size"], signups)
                    now = time.time()
                    if hasattr(db, "rsvp_respond_atomic"):
                        await db.rsvp_respond_atomic(
                            message_id, user_id, status, remove_signup=(status == NO)
                        )
                    else:
                        if status == NO:
                            await db.remove_signup(message_id, user_id)
                        await db.set_rsvp(message_id, user_id, status)
                    signups_mid = await db.get_signups(message_id)
                    rsvps_mid = await db.get_rsvps(message_id)
                    swaps = await checkin.run_autofill(
                        client, event, now, signups=signups_mid, rsvps=rsvps_mid
                    )
                    signups_after = (
                        await db.get_signups(message_id) if swaps else signups_mid
                    )
                    confirm_ids = await checkin.unconfirmed_ids(
                        client, event, now, signups=signups_after, rsvps=rsvps_mid
                    )
                    party_after, waitlist_after = assign(
                        event["compo"], event["size"], signups_after
                    )
                    changed = [s["user_id"] for s in party_before] != [
                        s["user_id"] for s in party_after
                    ]
                    promo_messages = checkin.change_messages(
                        event,
                        party_before,
                        party_after,
                        swaps,
                        lang,
                        skip_user_id=user_id,
                        confirm_ids=confirm_ids,
                    )
                    ack = self._ack(event, status, user_id, waitlist_after, lang)

        # All Discord HTTP calls run AFTER releasing EVENT_LOCKS[message_id],
        # with prompt & card edits coalesced across bursts.
        if inactive:
            await interaction.followup.send(
                i18n.t("rsvp.inactive", lang), ephemeral=True
            )
            return
        if not_signed:
            await interaction.followup.send(
                i18n.t("rsvp.sign_up_first", lang), ephemeral=True
            )
            return

        async def _edit_prompt() -> None:
            embed = await checkin.build_prompt_embed(client, event, lang)
            await interaction.edit_original_response(embed=embed, view=self)

        await PROMPT_REDRAWER.request(message_id, _edit_prompt)

        if changed or status == NO:
            try:
                await coalesced_refresh_event(
                    client, event, refresh_fn=refresh_event_message
                )
            except discord.HTTPException:
                pass  # event message gone or not editable: the answer stands
        if promo_messages:
            await checkin.announce(interaction.followup.send, promo_messages)
        if ack:
            try:
                await interaction.followup.send(ack, ephemeral=True)
            except discord.HTTPException:
                pass

    @staticmethod
    def _ack(event, status: str, user_id: int, waitlist: list, lang: str) -> str | None:
        """The private note for the member who answered, or None.

        A party member who confirms sees themselves move to "Coming" and needs
        nothing more. Declining costs the seat, and a waitlisted yes has no
        visible effect yet, so both get a line saying what happens next.
        """
        if status == NO:
            return i18n.t("rsvp.ack_declined", lang, title=event["title"])
        position = next(
            (i for i, s in enumerate(waitlist, start=1) if s["user_id"] == user_id),
            None,
        )
        if position is None:
            return None  # in the party, or just given a seat (announced publicly)
        deadline = checkin.prompt_deadline(event)
        key = "rsvp.ack_ready" if deadline else "rsvp.ack_ready_no_deadline"
        note = i18n.t(key, lang, title=event["title"], position=position, ts=deadline)
        role_rule = same_role_note(event, lang)
        if deadline and role_rule:
            note += " " + role_rule
        return note
