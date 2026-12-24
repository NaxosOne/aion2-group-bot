"""Slash commands (/event, /events), the RSVP prompt loop and the bot status."""

import time
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands

from .. import checkin, config, i18n, theme
from ..actions import post_event, publish_event, resolve_channel, type_ping_role
from ..branding import brand
from ..embeds import PRESENCE_ACTIVITY_EMOJI
from ..errors import resilient_tick
from ..logic import COMPO_OPEN, COMPO_STANDARD, COMPO_SUPPORT, assign
from ..scheduler import EventDrivenLoop
from ..utils.mentions import join_mentions, ping_permitted
from ..utils.messages import parse_message_id
from ..utils.permissions import member_is_moderator
from ..utils.recurrence import next_weekly, recurrence_due
from ..utils.text import truncate_field
from ..utils.time_parse import ParseError, parse_when
from ..utils.voice import voice_channel_name, voice_due, voice_is_stale
from ..views import RSVPView
from ..views_common import EVENT_LOCKS, archive_event_thread, forget_event_state

# A temporary voice channel is cleaned up this long after the event's start
# even if nobody pressed Done.
VOICE_CLEANUP_GRACE = 3 * 60 * 60

# The check-in pings the party and, on a second line, the waitlist. Together
# they must stay under Discord's 2000-character message limit.
PARTY_PING_BUDGET = 1300
WAITLIST_PING_BUDGET = 500

# A recurring event's instance is posted this long before its occurrence, so
# players have time to sign up.
RECURRENCE_LEAD = 24 * 60 * 60


async def event_type_autocomplete(interaction: discord.Interaction, current: str):
    """The server's event types matching what's typed so far; staff-only
    types are only offered to moderators."""
    db = interaction.client.db
    is_staff = await member_is_moderator(db, interaction.user)
    needle = current.casefold()
    return [
        app_commands.Choice(name=row["name"], value=row["name"])
        for row in await db.get_event_types(interaction.guild_id)
        if (is_staff or not row["staff_only"]) and needle in row["name"].casefold()
    ][:25]


# `/event comp:` choices with fixed seats: value -> (composition, party size).
# "standard5"/"standard10" are the same standard mode, only the size differs.
FIXED_SETUPS = {
    "standard5": (COMPO_STANDARD, 5),
    "standard10": (COMPO_STANDARD, 10),
    "support10": (COMPO_SUPPORT, 10),
}


def party_setup(choice: str, size: int | None) -> tuple[str, int]:
    """The composition and party size behind a `/event comp:` choice.

    `size` only applies to open parties; the other setups fix their own.
    """
    if choice == COMPO_OPEN:
        return COMPO_OPEN, size or 5
    return FIXED_SETUPS[choice]


@app_commands.guild_only()
class Groups(commands.Cog):
    """Creating and listing events, plus RSVP prompts and the bot status."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._last_presence: str | None = None
        self._scheduler = EventDrivenLoop(
            bot,
            "groups",
            self._run_due_jobs,
            self._next_wakeup,
            max_sleep=600.0,
        )

    async def cog_load(self):
        if hasattr(self.bot.db, "add_schedule_change_listener"):
            self.bot.db.add_schedule_change_listener(self._scheduler.notify)
        self._scheduler.start()

    async def cog_unload(self):
        if hasattr(self.bot.db, "remove_schedule_change_listener"):
            self.bot.db.remove_schedule_change_listener(self._scheduler.notify)
        self._scheduler.cancel()

    async def _run_due_jobs(self) -> None:
        await self.rsvp_prompts()
        await self.checkin_autofill()
        await self.voice_channels()
        await self.recurring_events()
        await self.cleanup_events()
        await self.status()

    def _next_wakeup(self, now: float) -> float | None:
        if not hasattr(self.bot.db, "next_group_deadline"):
            return now + 60.0
        return self.bot.db.next_group_deadline(
            int(now),
            rsvp_window_s=config.RSVP_MINUTES * 60,
            checkin_lead_s=config.RSVP_DEADLINE_MINUTES * 60,
            voice_lead_s=config.REMINDER_MINUTES * 60,
            voice_grace_s=VOICE_CLEANUP_GRACE,
            cleanup_grace_s=config.EVENT_CLEANUP_HOURS * 3600,
            recurrence_lead_s=RECURRENCE_LEAD,
        )

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        """Cancels an event whose message was deleted.

        Uses the O(1) in-memory open-event set so 99.99% of normal Discord
        message deletions never touch SQLite.
        """
        db = self.bot.db
        if hasattr(db, "is_open_event_cached") and not db.is_open_event_cached(
            payload.message_id
        ):
            return
        event = await db.get_event(payload.message_id)
        if event is not None and event["status"] == "open":
            await db.set_status(payload.message_id, "cancelled")
            forget_event_state(payload.message_id)
            await archive_event_thread(self.bot, event["guild_id"], event["message_id"])

    # ----- /event -----

    @app_commands.command(
        name="event", description="Create a group call (dungeon, PvP...)"
    )
    @app_commands.rename(activity="type")
    @app_commands.describe(
        title="Name of the event (e.g. “Fire Temple HM”)",
        activity="Type of event",
        comp="Party of 5, party of 10 (raid/battleground), or open.",
        when=(
            "E.g. “8pm”, “tomorrow 8pm”, “Fri 10pm”, “Dec 6 8pm PST”. "
            "Empty = right now."
        ),
        size="Number of slots in open mode (default: 5). Ignored for standard parties.",
        description="Extra info: required level, voice channel, etc.",
        ping="Optional: a role to notify (e.g. @Aion2). @everyone is moderators only.",
        repeat="Repeat this event automatically (moderators). Needs a time.",
        groups="Split into this many groups for a siege (Open parties only).",
    )
    @app_commands.choices(
        repeat=[
            app_commands.Choice(name="Weekly", value="weekly"),
        ],
        comp=[
            app_commands.Choice(
                name="Party of 5 — 1 tank / 1 heal / 3 DPS", value="standard5"
            ),
            app_commands.Choice(
                name="Party of 10 (raid/BG) — 2 tanks / 2 heals / 6 DPS",
                value="standard10",
            ),
            app_commands.Choice(
                name="Party of 10 (support) — 2 tanks / 4 support / 4 DPS",
                value="support10",
            ),
            app_commands.Choice(name="Open — no role limits", value=COMPO_OPEN),
        ],
    )
    @app_commands.autocomplete(activity=event_type_autocomplete)
    async def event(
        self,
        interaction: discord.Interaction,
        title: app_commands.Range[str, 1, 100],
        activity: str,
        comp: app_commands.Choice[str],
        when: str | None = None,
        size: app_commands.Range[int, 2, 25] | None = None,
        description: app_commands.Range[str, 1, 500] | None = None,
        ping: discord.Role | None = None,
        repeat: app_commands.Choice[str] | None = None,
        groups: app_commands.Range[int, 2, 8] | None = None,
    ):
        lang = await i18n.resolve_lang(self.bot.db, interaction.guild)
        # Typed rather than picked from the autocomplete: only the server's
        # own types are accepted (see /eventtypes).
        event_type = await self.bot.db.get_event_type(interaction.guild_id, activity)
        if event_type is None:
            await interaction.response.send_message(
                i18n.t("eventtypes.unknown", lang, name=activity), ephemeral=True
            )
            return
        activity = event_type["name"]
        starts_at = None
        if when:
            try:
                starts_at = int(
                    parse_when(when, config.TIMEZONE, lang=lang).timestamp()
                )
            except ParseError as err:
                await interaction.response.send_message(str(err), ephemeral=True)
                return

        comp_mode, party_size = party_setup(comp.value, size)

        # Multi-group sieges are a flat Open roster shown split into groups;
        # `size` is then the per-group size, so the total is size × groups.
        group_count = 1
        if groups is not None:
            if comp.value != COMPO_OPEN:
                await interaction.response.send_message(
                    i18n.t("siege.open_only", lang), ephemeral=True
                )
                return
            group_count = groups
            party_size = party_size * groups

        if repeat is not None:
            await self._create_recurrence(
                interaction,
                lang,
                title=title,
                activity=activity,
                comp_mode=comp_mode,
                size=party_size,
                starts_at=starts_at,
                description=description,
                ping=ping,
                groups=group_count,
            )
            return

        await publish_event(
            interaction,
            title=title,
            activity=activity,
            comp_mode=comp_mode,
            size=party_size,
            starts_at=starts_at,
            description=description,
            ping_role=ping,
            groups=group_count,
        )

    async def _create_recurrence(
        self,
        interaction,
        lang,
        *,
        title,
        activity,
        comp_mode,
        size,
        starts_at,
        description,
        ping,
        groups=1,
    ):
        """Stores a weekly recurrence; the loop posts each instance in advance."""
        if not await member_is_moderator(self.bot.db, interaction.user):
            await interaction.response.send_message(
                i18n.t("recurring.mod_only", lang), ephemeral=True
            )
            return
        if starts_at is None:
            await interaction.response.send_message(
                i18n.t("recurring.needs_time", lang), ephemeral=True
            )
            return
        if ping is None:
            ping = type_ping_role(
                interaction.guild,
                await self.bot.db.get_event_type(interaction.guild_id, activity),
            )
        if ping is not None and not ping_permitted(
            is_default_role=ping.is_default(),
            is_moderator=True,  # already a moderator by the check above
        ):
            await interaction.response.send_message(
                i18n.t("event.mod_only_everyone", lang), ephemeral=True
            )
            return
        channel = await resolve_channel(interaction, "event_channel_id")
        await self.bot.db.create_recurrence(
            guild_id=interaction.guild_id,
            channel_id=channel.id,
            creator_id=interaction.user.id,
            creator_name=interaction.user.display_name,
            title=title,
            activity=activity,
            description=description,
            compo=comp_mode,
            size=size,
            ping_role_id=ping.id if ping else None,
            next_at=starts_at,
            groups=groups,
        )
        await interaction.response.send_message(
            i18n.t("recurring.created", lang, title=title, when=f"<t:{starts_at}:F>"),
            ephemeral=True,
        )

    # ----- /recurring: manage recurring events -----

    recurring = app_commands.Group(
        name="recurring", description="Manage recurring events (moderators)"
    )

    @recurring.command(name="list", description="List this server's recurring events")
    async def recurring_list(self, interaction: discord.Interaction):
        lang = await i18n.resolve_lang(self.bot.db, interaction.guild)
        recs = await self.bot.db.list_recurrences(interaction.guild_id)
        if not recs:
            await interaction.response.send_message(
                i18n.t("recurring.list_empty", lang), ephemeral=True
            )
            return
        lines = [
            i18n.t(
                "recurring.list_line",
                lang,
                id=r["id"],
                title=r["title"],
                when=f"<t:{r['next_at']}:F>",
            )
            for r in recs
        ]
        await interaction.response.send_message(
            truncate_field(
                i18n.t("recurring.list_header", lang) + "\n" + "\n".join(lines),
                2000,
            ),
            ephemeral=True,
        )

    @recurring.command(name="stop", description="Stop a recurring event by id")
    @app_commands.describe(id="The recurrence id (from /recurring list)")
    async def recurring_stop(self, interaction: discord.Interaction, id: int):
        lang = await i18n.resolve_lang(self.bot.db, interaction.guild)
        if not await member_is_moderator(self.bot.db, interaction.user):
            await interaction.response.send_message(
                i18n.t("recurring.mod_only", lang), ephemeral=True
            )
            return
        stopped = await self.bot.db.deactivate_recurrence(id, interaction.guild_id)
        key = "recurring.stopped" if stopped else "recurring.not_found"
        await interaction.response.send_message(
            i18n.t(key, lang, id=id), ephemeral=True
        )

    # ----- /events -----

    @app_commands.command(
        name="events", description="See the upcoming events on this server"
    )
    async def events(self, interaction: discord.Interaction):
        lang = await i18n.resolve_lang(self.bot.db, interaction.guild)
        events = await self.bot.db.upcoming_events(
            interaction.guild_id, int(time.time())
        )
        if not events:
            await interaction.response.send_message(
                i18n.t("events.none", lang),
                ephemeral=True,
            )
            return

        db = self.bot.db
        signups_by_event = (
            await db.get_signups_for_events([ev["message_id"] for ev in events])
            if hasattr(db, "get_signups_for_events")
            else {
                ev["message_id"]: await db.get_signups(ev["message_id"])
                for ev in events
            }
        )
        lines = []
        for ev in events:
            signups = signups_by_event.get(ev["message_id"], [])
            party, waitlist = assign(ev["compo"], ev["size"], signups)
            when = (
                f"<t:{ev['starts_at']}:R>"
                if ev["starts_at"]
                else i18n.t("events.no_time", lang)
            )
            link = (
                f"https://discord.com/channels/{ev['guild_id']}"
                f"/{ev['channel_id']}/{ev['message_id']}"
            )
            line = i18n.t(
                "events.line",
                lang,
                title=ev["title"],
                link=link,
                activity=ev["activity"],
                when=when,
                signed=len(party),
                size=ev["size"],
            )
            if waitlist:
                line += i18n.t("events.waitlist_suffix", lang, n=len(waitlist))
            lines.append(line)

        embed = discord.Embed(
            title=i18n.t("events.title", lang),
            description=truncate_field("\n".join(lines), 4096),
            colour=theme.PINK,
        )
        brand(embed)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ----- /rsvp: post the "are you coming?" prompt on demand -----

    @app_commands.command(
        name="rsvp",
        description="Post the 'are you coming?' prompt for an event now (moderators)",
    )
    @app_commands.describe(event="The event message — paste its link or ID")
    @app_commands.default_permissions(manage_messages=True)
    async def rsvp(self, interaction: discord.Interaction, event: str):
        lang = await i18n.resolve_lang(self.bot.db, interaction.guild)
        message_id = parse_message_id(event)
        if message_id is None:
            await interaction.response.send_message(
                i18n.t("rsvp.need_id", lang), ephemeral=True
            )
            return
        ev = await self.bot.db.get_event(message_id)
        if ev is None or ev["guild_id"] != interaction.guild_id:
            await interaction.response.send_message(
                i18n.t("rsvp.not_found_here", lang), ephemeral=True
            )
            return
        signups = await self.bot.db.get_signups(ev["message_id"])
        party, waitlist = assign(ev["compo"], ev["size"], signups)
        if not party:
            await interaction.response.send_message(
                i18n.t("rsvp.nobody_signed_up", lang), ephemeral=True
            )
            return
        # Under the event lock, so the event cannot move to another message
        # (see actions.repost_event) between posting the prompt and saving it.
        async with EVENT_LOCKS[ev["message_id"]]:
            if await self.bot.db.get_event(ev["message_id"]) is None:
                await interaction.response.send_message(
                    i18n.t("rsvp.not_found_here", lang), ephemeral=True
                )
                return
            try:
                prompt = await self._send_rsvp(ev, party, waitlist)
            except discord.HTTPException:
                await interaction.response.send_message(
                    i18n.t("rsvp.post_failed", lang), ephemeral=True
                )
                return
            await self.bot.db.mark_rsvp_sent(ev["message_id"])
            await self.bot.db.set_rsvp_prompt_id(ev["message_id"], prompt.id)
        await interaction.response.send_message(
            i18n.t("rsvp.posted", lang, link=prompt.jump_url), ephemeral=True
        )

    # ----- RSVP prompts ("are you coming?") -----

    @resilient_tick
    async def rsvp_prompts(self):
        now = int(time.time())
        events = await self.bot.db.events_to_rsvp(now, config.RSVP_MINUTES * 60)
        for ev in events:
            # Under the event lock, so the event cannot move to another message
            # (see actions.repost_event) between the claim and saving the prompt.
            async with EVENT_LOCKS[ev["message_id"]]:
                await self._post_due_rsvp(ev, now)

    async def _post_due_rsvp(self, ev, now: int) -> None:
        # Atomic claim (posted at most once): skip if cancelled/completed
        # or already claimed between the due-query and now.
        if not await self.bot.db.mark_rsvp_sent(ev["message_id"]):
            return
        if ev["starts_at"] < now:
            return  # already started: nothing to ask
        try:
            signups = await self.bot.db.get_signups(ev["message_id"])
            party, waitlist = assign(ev["compo"], ev["size"], signups)
            if not party:
                return  # nobody signed up
            # Re-read right before sending: a cancellation landing after the
            # claim must not still ping the party for a cancelled event.
            event = await self.bot.db.get_event(ev["message_id"])
            if event is None or event["status"] != "open":
                return
            prompt = await self._send_rsvp(event, party, waitlist)
            await self.bot.db.set_rsvp_prompt_id(event["message_id"], prompt.id)
        except discord.HTTPException:
            pass  # channel deleted or permissions revoked: skip

    async def _channel(self, channel_id: int):
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            channel = await self.bot.fetch_channel(channel_id)
        return channel

    async def _rsvp_channel(self, ev):
        """The configured RSVP channel if set, else the event's own channel."""
        return await checkin.rsvp_channel(self.bot, ev)

    async def _send_rsvp(self, ev, party, waitlist=()):
        """Posts the check-in, pinging the party and then the waitlist.

        The waitlist is asked too: a waitlisted member who says they are
        coming is who takes a seat nobody confirmed.
        """
        lang = await i18n.resolve_lang(self.bot.db, self.bot.get_guild(ev["guild_id"]))
        channel = await self._rsvp_channel(ev)
        embed = await checkin.build_prompt_embed(
            self.bot, ev, lang, posted_at=time.time()
        )
        content = join_mentions((s["user_id"] for s in party), PARTY_PING_BUDGET)
        standby = join_mentions((s["user_id"] for s in waitlist), WAITLIST_PING_BUDGET)
        if standby:
            content += "\n" + i18n.t("rsvp.waitlist_ping", lang, mentions=standby)
        return await channel.send(
            content=content or None,
            embed=embed,
            view=RSVPView(lang),
            allowed_mentions=discord.AllowedMentions(users=True),
        )

    # ----- Check-in follow-up: unanswered seats go to the waitlist -----

    @resilient_tick
    async def checkin_autofill(self):
        lead = config.RSVP_DEADLINE_MINUTES * 60
        if lead <= 0:
            return  # switched off
        now = int(time.time())
        for ev in await self.bot.db.events_in_checkin(now, lead):
            try:
                await checkin.timed_pass(self.bot, ev["message_id"], now)
            except discord.HTTPException:
                pass  # channel deleted or permissions revoked: skip

    # ----- Temporary voice channels -----

    @resilient_tick
    async def voice_channels(self):
        now = int(time.time())
        lead = config.REMINDER_MINUTES * 60
        await self._open_due_voice(now, lead)
        await self._cleanup_stale_voice(now)

    async def _open_due_voice(self, now: int, lead: int):
        events = await self.bot.db.events_due_for_voice(now, lead, VOICE_CLEANUP_GRACE)
        for ev in events:
            if not voice_due(ev["starts_at"], now, lead):
                continue
            guild = self.bot.get_guild(ev["guild_id"])
            if guild is None:
                continue
            settings = await self.bot.db.get_settings(ev["guild_id"])
            category_id = settings["voice_category_id"] if settings else None
            if not category_id:
                continue  # temporary voice channels not enabled for this guild
            category = guild.get_channel(category_id)
            if not isinstance(category, discord.CategoryChannel):
                continue
            # Under the event lock, so the event cannot move to another message
            # (see actions.repost_event) between the claim and saving the channel.
            async with EVENT_LOCKS[ev["message_id"]]:
                # Claim atomically so two ticks can't create the channel twice.
                if not await self.bot.db.mark_voice_created(ev["message_id"]):
                    continue
                try:
                    channel = await guild.create_voice_channel(
                        voice_channel_name(ev["title"]), category=category
                    )
                except discord.HTTPException:
                    continue  # missing Manage Channels or similar: skip
                await self.bot.db.set_voice_channel(ev["message_id"], channel.id)

    async def _cleanup_stale_voice(self, now: int):
        events = await self.bot.db.events_with_stale_voice(now, VOICE_CLEANUP_GRACE)
        for ev in events:
            if not voice_is_stale(
                ev["status"], ev["starts_at"], now, VOICE_CLEANUP_GRACE
            ):
                continue
            await self._delete_voice(ev["message_id"], ev["voice_channel_id"])

    async def _delete_voice(self, message_id: int, channel_id: int):
        channel = self.bot.get_channel(channel_id)
        if channel is not None:
            try:
                await channel.delete()
            except discord.HTTPException:
                pass  # already gone or no permission
        await self.bot.db.clear_voice_channel(message_id)

    # ----- Cleaning up past events -----

    @resilient_tick
    async def cleanup_events(self):
        """Removes the messages of events that ended over EVENT_CLEANUP_HOURS ago,
        so past events don't pile up in the channel."""
        if config.EVENT_CLEANUP_HOURS <= 0:
            return  # cleanup disabled
        now = int(time.time())
        grace = config.EVENT_CLEANUP_HOURS * 3600
        for ev in await self.bot.db.events_to_clean(now, grace):
            await self.delete_event_listing(ev)

    async def delete_event_listing(self, ev):
        """Deletes the event's message, its RSVP prompt if any, then its row.
        Used by the cleanup loop and by the Done button. Best-effort: a missing
        message or permission is ignored, and the row is dropped regardless so
        it is not retried forever."""
        channel = self.bot.get_channel(ev["channel_id"])
        if channel is not None:
            try:
                await channel.get_partial_message(ev["message_id"]).delete()
            except discord.HTTPException:
                pass  # already gone or missing Manage Messages
        if ev["rsvp_prompt_id"]:
            try:
                rsvp_channel = await self._rsvp_channel(ev)
                message = rsvp_channel.get_partial_message(ev["rsvp_prompt_id"])
                await message.delete()
            except discord.HTTPException:
                pass
        await archive_event_thread(self.bot, ev["guild_id"], ev["message_id"])
        forget_event_state(ev["message_id"])
        await self.bot.db.delete_event(ev["message_id"])

    # ----- Recurring events -----

    @resilient_tick
    async def recurring_events(self):
        now = int(time.time())
        for rec in await self.bot.db.recurrences_due(now, RECURRENCE_LEAD):
            if not recurrence_due(rec["next_at"], now, RECURRENCE_LEAD):
                continue
            occurrence = rec["next_at"]
            # Claim atomically: advance to the next occurrence so only the
            # winning tick posts this instance.
            if not await self.bot.db.advance_recurrence(
                rec["id"], occurrence, next_weekly(occurrence, now)
            ):
                continue
            try:
                await self._post_recurring_instance(rec, occurrence)
            except Exception:
                continue  # channel gone/permissions/persist: skip this instance

    async def _post_recurring_instance(self, rec, occurrence: int):
        guild = self.bot.get_guild(rec["guild_id"])
        if guild is None:
            return
        channel = guild.get_channel(rec["channel_id"])
        if channel is None or not hasattr(channel, "send"):
            return
        lang = await i18n.resolve_lang(self.bot.db, guild)
        ping_role = guild.get_role(rec["ping_role_id"]) if rec["ping_role_id"] else None
        event = {
            "channel_id": channel.id,
            "guild_id": rec["guild_id"],
            "creator_id": rec["creator_id"],
            "creator_name": rec["creator_name"],
            "title": rec["title"],
            "activity": rec["activity"],
            "description": rec["description"],
            "compo": rec["compo"],
            "size": rec["size"],
            "starts_at": occurrence,
            "status": "open",
            "groups": rec["groups"],
        }
        await post_event(self.bot, channel, event, lang, ping_role)

    # ----- Bot status: the next event -----

    DAYS_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    MONTHS_SHORT = (
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    )

    def _short_when(self, ts: int) -> str:
        """E.g. "today 21:00", "tomorrow 20:30", "Sat Aug 30 21:00"."""
        dt = datetime.fromtimestamp(ts, config.TIMEZONE)
        today = datetime.now(config.TIMEZONE).date()
        hm = dt.strftime("%H:%M")
        days_away = (dt.date() - today).days
        if days_away == 0:
            return f"today {hm}"
        if days_away == 1:
            return f"tomorrow {hm}"
        month = self.MONTHS_SHORT[dt.month - 1]
        return f"{self.DAYS_SHORT[dt.weekday()]} {month} {dt.day} {hm}"

    @resilient_tick
    async def status(self):
        ev = await self.bot.db.next_upcoming_event(int(time.time()))
        if ev:
            # Unicode only: the presence is plain text to Discord, so a
            # custom emoji would read as "<:rift:154256...> Rift — 18:00".
            emoji = PRESENCE_ACTIVITY_EMOJI.get(
                ev["activity"], config.DEFAULT_EMOJI_ACTIVITY["Other"]
            )
            text = f"{emoji} {ev['title']} — {self._short_when(ev['starts_at'])}"[:100]
        else:
            text = "/event to start a group"
        if text == self._last_presence:
            return
        try:
            await self.bot.change_presence(activity=discord.Game(name=text))
            self._last_presence = text
        except discord.HTTPException:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(Groups(bot))
