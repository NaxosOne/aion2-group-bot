"""Legion dashboard (/dashboard): an at-a-glance overview for organisers.

A moderator posts one dashboard per server; it then refreshes itself on a short
timer, so upcoming events, the LFG pool, absences, recurring series and roster
health stay current without anyone re-running a command. Read-only (no buttons),
so nothing to persist as a view. Implements ROADMAP Phase 4 — Legion dashboard.
"""

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from .. import i18n, theme
from ..branding import brand
from ..embeds import ROLE_EMOJI, activity_emoji
from ..errors import resilient_tick
from ..logic import ROLES, assign, missing_slots
from ..scheduler import EventDrivenLoop
from ..utils.dashboard import roster_stats
from ..utils.text import truncate_field

log = logging.getLogger(__name__)

# The dashboard shows the soonest events and a slice of the absences; the counts
# in the field titles always reflect the full totals.
MAX_EVENTS = 6
MAX_ABSENCES = 20
REFRESH_MINUTES = 2


def build_dashboard_embed(
    events: list,
    total_events: int,
    lfg_count: int,
    available_count: int,
    absences: list,
    recurring_count: int,
    profiles: list,
    lang: str,
    now: int,
    *,
    roster_summary: tuple[int, dict] | None = None,
) -> discord.Embed:
    """The organiser overview. ``events`` is the displayed slice as
    ``(event_row, signups)`` pairs; ``total_events`` is the full open count."""
    embed = discord.Embed(
        title="📊 " + i18n.t("dashboard.title", lang),
        description=i18n.t("dashboard.subtitle", lang),
        colour=theme.PINK,
    )
    brand(embed)

    # Upcoming events, with fill and the roles still short.
    if events:
        lines = []
        for event, signups in events:
            party, _ = assign(event["compo"], event["size"], signups)
            if event["starts_at"]:
                when = f"<t:{event['starts_at']}:R>"
            else:
                when = i18n.t("dashboard.no_time", lang)
            emoji = activity_emoji(event)
            line = (
                f"{emoji} **{event['title']}** — {when} · {len(party)}/{event['size']}"
            )
            missing = missing_slots(event["compo"], event["size"], signups)
            if missing:
                needs = " ".join(
                    f"{ROLE_EMOJI[role]}{missing[role]}"
                    for role in ROLES
                    if role in missing
                )
                line += f" · ⚠️ {needs}"
            lines.append(line)
        events_value = truncate_field("\n".join(lines))
    else:
        events_value = i18n.t("dashboard.no_events", lang)
    embed.add_field(
        name=f"📅 {i18n.t('dashboard.events', lang)} ({total_events})",
        value=events_value,
        inline=False,
    )

    embed.add_field(
        name=f"🔎 {i18n.t('dashboard.lfg', lang)}",
        value=i18n.t(
            "dashboard.lfg_line", lang, looking=lfg_count, available=available_count
        ),
        inline=True,
    )
    embed.add_field(
        name=f"🔁 {i18n.t('dashboard.recurring', lang)}",
        value=str(recurring_count),
        inline=True,
    )

    if absences:
        away = " ".join(f"<@{row['user_id']}>" for row in absences[:MAX_ABSENCES])
        absences_value = truncate_field(away)
    else:
        absences_value = i18n.t("dashboard.no_absences", lang)
    embed.add_field(
        name=f"🏖️ {i18n.t('dashboard.absences', lang)} ({len(absences)})",
        value=absences_value,
        inline=False,
    )

    members, distribution = (
        roster_summary if roster_summary is not None else roster_stats(profiles)
    )
    split = (
        f"{ROLE_EMOJI['tank']} {distribution['tank']}  "
        f"{ROLE_EMOJI['heal']} {distribution['heal']}  "
        f"{ROLE_EMOJI['dps']} {distribution['dps']}"
    )
    header = i18n.t("dashboard.roster_members", lang, members=members)
    roster_value = f"{header}\n{split}"
    embed.add_field(
        name=f"👥 {i18n.t('dashboard.roster', lang)}",
        value=roster_value,
        inline=False,
    )

    embed.set_footer(text=i18n.t("dashboard.footer", lang, updated=f"<t:{now}:R>"))
    return embed


def _embed_content_signature(embed: discord.Embed) -> tuple:
    """Content signature excluding the live footer timestamp, to skip no-op edits."""
    return (
        embed.title,
        embed.description,
        tuple((f.name, f.value, f.inline) for f in embed.fields),
    )


async def _build_from_db(db, guild_id: int, lang: str) -> discord.Embed:
    """Gathers the guild's live state via batched/aggregated SQL and renders."""
    now = int(time.time())
    events_rows = await db.upcoming_events(guild_id, now)
    shown_rows = events_rows[:MAX_EVENTS]
    if hasattr(db, "get_signups_for_events"):
        signups_map = await db.get_signups_for_events(
            [ev["message_id"] for ev in shown_rows]
        )
        events = [(ev, signups_map.get(ev["message_id"], [])) for ev in shown_rows]
    else:
        events = [
            (event, await db.get_signups(event["message_id"])) for event in shown_rows
        ]
    lfg_count = (
        await db.count_lfg_pool(guild_id, now)
        if hasattr(db, "count_lfg_pool")
        else len(await db.get_lfg_pool(guild_id, now))
    )
    available_count = (
        await db.count_available(guild_id, now)
        if hasattr(db, "count_available")
        else len(await db.get_available(guild_id, now))
    )
    absences = await db.list_absences(guild_id, now)
    recurring_count = (
        await db.count_recurrences(guild_id)
        if hasattr(db, "count_recurrences")
        else len(await db.list_recurrences(guild_id))
    )
    roster_summary = (
        await db.roster_counts(guild_id) if hasattr(db, "roster_counts") else None
    )
    profiles = [] if roster_summary is not None else await db.all_profiles(guild_id)
    return build_dashboard_embed(
        events,
        len(events_rows),
        lfg_count,
        available_count,
        absences,
        recurring_count,
        profiles,
        lang,
        now,
        roster_summary=roster_summary,
    )


async def refresh_dashboard(
    client,
    guild_id: int,
    lang: str,
    *,
    stored: tuple[int, int] | None = None,
    last_sigs: dict[int, tuple] | None = None,
) -> None:
    """Redraws the guild's dashboard in place when its content changed."""
    if stored is None:
        stored = await client.db.get_dashboard(guild_id)
    if stored is None:
        return
    channel_id, message_id = stored
    embed = await _build_from_db(client.db, guild_id, lang)
    sig = _embed_content_signature(embed)
    if last_sigs is not None and last_sigs.get(guild_id) == sig:
        return
    channel = client.get_channel(channel_id)
    if channel is None:
        try:
            channel = await client.fetch_channel(channel_id)
        except discord.HTTPException:
            return
    try:
        await channel.get_partial_message(message_id).edit(embed=embed)
        if last_sigs is not None:
            last_sigs[guild_id] = sig
    except discord.NotFound:
        if last_sigs is not None:
            last_sigs.pop(guild_id, None)
    except discord.HTTPException:
        pass  # message deleted or permissions revoked


@app_commands.guild_only()
class Dashboard(commands.Cog):
    """The /dashboard command and its dirty-driven auto-refresh loop."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._dirty_guilds: set[int] = set()
        self._last_sigs: dict[int, tuple] = {}
        self._bootstrapped = False
        self._scheduler = EventDrivenLoop(
            bot,
            "dashboard",
            self.refresh_loop,
            self._next_wakeup,
            max_sleep=600.0,
            min_sleep=2.0,  # coalesce rapid bursts of guild changes
        )

    def _mark_dirty(self, guild_id: int) -> None:
        self._dirty_guilds.add(guild_id)
        self._scheduler.notify()

    def _next_wakeup(self, now: float) -> float | None:
        if self._dirty_guilds:
            return now + 2.0
        # Wake when the next scheduled event starts or LFG entry expires.
        deadlines: list[int] = []
        if hasattr(self.bot.db, "next_lfg_expiry"):
            exp = self.bot.db.next_lfg_expiry()
            if exp is not None:
                deadlines.append(exp)
        return float(min(deadlines)) if deadlines else None

    async def cog_load(self):
        if hasattr(self.bot.db, "add_guild_change_listener"):
            self.bot.db.add_guild_change_listener(self._mark_dirty)
        self._scheduler.start()

    async def cog_unload(self):
        if hasattr(self.bot.db, "remove_guild_change_listener"):
            self.bot.db.remove_guild_change_listener(self._mark_dirty)
        self._scheduler.cancel()

    @app_commands.command(
        name="dashboard",
        description="Post the legion dashboard here, or refresh it (moderators)",
    )
    @app_commands.default_permissions(manage_messages=True)
    async def dashboard(self, interaction: discord.Interaction):
        db = self.bot.db
        lang = await i18n.resolve_lang(db, interaction.guild)
        embed = await _build_from_db(db, interaction.guild_id, lang)

        # Refresh the remembered dashboard in place (mirrors /panel).
        stored = await db.get_dashboard(interaction.guild_id)
        if stored is not None:
            channel_id, message_id = stored
            channel = self.bot.get_channel(channel_id)
            if channel is not None:
                try:
                    message = await channel.fetch_message(message_id)
                    await message.edit(embed=embed)
                    self._last_sigs[interaction.guild_id] = _embed_content_signature(
                        embed
                    )
                    await interaction.response.send_message(
                        i18n.t("dashboard.refreshed", lang, link=message.jump_url),
                        ephemeral=True,
                    )
                    return
                except discord.NotFound:
                    pass  # deleted: fall through and post a fresh one
                except discord.Forbidden:
                    await interaction.response.send_message(
                        i18n.t("dashboard.forbidden", lang), ephemeral=True
                    )
                    return

        message = await interaction.channel.send(embed=embed)
        await db.set_dashboard(interaction.guild_id, interaction.channel_id, message.id)
        self._last_sigs[interaction.guild_id] = _embed_content_signature(embed)
        await interaction.response.send_message(
            i18n.t("dashboard.posted", lang, link=message.jump_url), ephemeral=True
        )

    @resilient_tick
    async def refresh_loop(self):
        """Refreshes only dashboards whose guild state changed (or on startup)."""
        dirty = set(self._dirty_guilds)
        self._dirty_guilds.clear()
        check_all = not self._bootstrapped or not dirty
        self._bootstrapped = True
        for row in await self.bot.db.guilds_with_dashboard():
            gid = row["guild_id"]
            if not check_all and gid not in dirty:
                continue
            try:
                guild = self.bot.get_guild(gid)
                lang = await i18n.resolve_lang(self.bot.db, guild)
                await refresh_dashboard(
                    self.bot,
                    gid,
                    lang,
                    stored=(row["dashboard_channel_id"], row["dashboard_message_id"]),
                    last_sigs=self._last_sigs,
                )
            except Exception:
                log.exception("Failed to refresh the dashboard for guild %s", gid)


async def setup(bot: commands.Bot):
    await bot.add_cog(Dashboard(bot))
