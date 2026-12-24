"""Storage for the LFG pool, available-now status and the legion dashboard.

Mixed into Database (see db.py).
"""

from __future__ import annotations


class BoardsMixin:
    # ----- Looking for group (/lfg) -----

    async def set_lfg_looking(
        self,
        guild_id: int,
        user_id: int,
        activity: str,
        role: str,
        note: str | None,
        expires_at: int,
    ) -> None:
        """Adds a member to the pool for an activity, or refreshes their entry."""
        self.conn.sync_execute(
            """INSERT INTO lfg_entries
                   (guild_id, user_id, activity, role, note, expires_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(guild_id, user_id, activity) DO UPDATE SET
                   role = excluded.role,
                   note = excluded.note,
                   expires_at = excluded.expires_at""",
            (guild_id, user_id, activity, role, note, expires_at),
        )
        self.conn.sync_commit()
        self._notify_guild(guild_id)
        self._notify_schedule()

    async def remove_lfg(
        self, guild_id: int, user_id: int, activity: str | None = None
    ) -> int:
        """Drops a member's entries — one activity, or all of them."""
        if activity is None:
            cur = self.conn.sync_execute(
                "DELETE FROM lfg_entries WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
        else:
            cur = self.conn.sync_execute(
                "DELETE FROM lfg_entries "
                "WHERE guild_id = ? AND user_id = ? AND activity = ?",
                (guild_id, user_id, activity),
            )
        count = cur.rowcount
        cur.close()
        self.conn.sync_commit()
        if count:
            self._notify_guild(guild_id)
        return count

    async def get_lfg_pool(self, guild_id: int, now_ts: int):
        """The guild's live pool (expired entries excluded), soonest expiry first
        within each activity."""
        cur = self.conn.sync_execute(
            """SELECT * FROM lfg_entries
               WHERE guild_id = ? AND expires_at > ?
               ORDER BY activity, expires_at, rowid""",
            (guild_id, now_ts),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def count_lfg_pool(self, guild_id: int, now_ts: int) -> int:
        cur = self.conn.sync_execute(
            "SELECT COUNT(*) FROM lfg_entries WHERE guild_id = ? AND expires_at > ?",
            (guild_id, now_ts),
        )
        count = cur.fetchone()[0]
        cur.close()
        return count

    async def prune_lfg(self, now_ts: int) -> int:
        """Deletes every expired entry across all guilds. Returns the row count."""
        cur = self.conn.sync_execute(
            "DELETE FROM lfg_entries WHERE expires_at <= ?", (now_ts,)
        )
        count = cur.rowcount
        cur.close()
        self.conn.sync_commit()
        return count

    async def prune_lfg_guilds(self, now_ts: int) -> set[int]:
        """Deletes expired LFG + available entries and returns affected guild IDs."""
        cur1 = self.conn.sync_execute(
            "SELECT DISTINCT guild_id FROM lfg_entries WHERE expires_at <= ?",
            (now_ts,),
        )
        gids = {r[0] for r in cur1.fetchall()}
        cur1.close()
        cur2 = self.conn.sync_execute(
            "SELECT DISTINCT guild_id FROM available_now WHERE expires_at <= ?",
            (now_ts,),
        )
        gids.update(r[0] for r in cur2.fetchall())
        cur2.close()
        if not gids:
            return gids
        self.conn.sync_execute(
            "DELETE FROM lfg_entries WHERE expires_at <= ?", (now_ts,)
        )
        self.conn.sync_execute(
            "DELETE FROM available_now WHERE expires_at <= ?", (now_ts,)
        )
        self.conn.sync_commit()
        for gid in gids:
            self._notify_guild(gid)
        return gids

    async def get_lfg_board(self, guild_id: int) -> tuple[int, int] | None:
        """The (channel_id, message_id) of the guild's LFG board, or None."""
        row = await self.get_settings(guild_id)
        if row is None or row["lfg_channel_id"] is None:
            return None
        return row["lfg_channel_id"], row["lfg_message_id"]

    async def set_lfg_board(
        self, guild_id: int, channel_id: int | None, message_id: int | None
    ) -> None:
        """Remembers where the LFG board lives so /lfg board can edit it."""
        self.conn.sync_execute(
            """INSERT INTO guild_settings
                   (guild_id, lfg_channel_id, lfg_message_id)
               VALUES (?, ?, ?)
               ON CONFLICT(guild_id) DO UPDATE SET
                   lfg_channel_id = excluded.lfg_channel_id,
                   lfg_message_id = excluded.lfg_message_id""",
            (guild_id, channel_id, message_id),
        )
        self.conn.sync_commit()
        self._settings_cache.pop(guild_id, None)

    async def guilds_with_lfg_board(self):
        """Guilds that have posted an LFG board (for the pruning refresh loop)."""
        cur = self.conn.sync_execute(
            "SELECT guild_id, lfg_channel_id, lfg_message_id FROM guild_settings "
            "WHERE lfg_message_id IS NOT NULL"
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    # ----- Available now (shown on the LFG board) -----

    async def set_available(self, guild_id: int, user_id: int, expires_at: int) -> None:
        """Marks a member available (or refreshes their window)."""
        self.conn.sync_execute(
            """INSERT INTO available_now (guild_id, user_id, expires_at)
               VALUES (?, ?, ?)
               ON CONFLICT(guild_id, user_id) DO UPDATE SET
                   expires_at = excluded.expires_at""",
            (guild_id, user_id, expires_at),
        )
        self.conn.sync_commit()
        self._notify_guild(guild_id)
        self._notify_schedule()

    async def remove_available(self, guild_id: int, user_id: int) -> int:
        """Clears a member's available status. Returns the number of rows removed."""
        cur = self.conn.sync_execute(
            "DELETE FROM available_now WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        count = cur.rowcount
        cur.close()
        self.conn.sync_commit()
        if count:
            self._notify_guild(guild_id)
        return count

    async def toggle_available(
        self, guild_id: int, user_id: int, now_ts: int, expires_at: int
    ) -> bool:
        """Flips a member's available status. Returns True if now available."""
        cur = self.conn.sync_execute(
            "SELECT expires_at FROM available_now WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        row = cur.fetchone()
        cur.close()
        if row is not None and row["expires_at"] > now_ts:
            await self.remove_available(guild_id, user_id)
            return False
        await self.set_available(guild_id, user_id, expires_at)
        return True

    async def get_available(self, guild_id: int, now_ts: int):
        """The guild's live "available now" members, soonest expiry first."""
        cur = self.conn.sync_execute(
            """SELECT * FROM available_now
               WHERE guild_id = ? AND expires_at > ?
               ORDER BY expires_at, rowid""",
            (guild_id, now_ts),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def count_available(self, guild_id: int, now_ts: int) -> int:
        cur = self.conn.sync_execute(
            "SELECT COUNT(*) FROM available_now WHERE guild_id = ? AND expires_at > ?",
            (guild_id, now_ts),
        )
        count = cur.fetchone()[0]
        cur.close()
        return count

    async def prune_available(self, now_ts: int) -> int:
        """Deletes every lapsed available status. Returns the row count."""
        cur = self.conn.sync_execute(
            "DELETE FROM available_now WHERE expires_at <= ?", (now_ts,)
        )
        count = cur.rowcount
        cur.close()
        self.conn.sync_commit()
        return count

    # ----- Legion dashboard (/dashboard) -----

    async def get_dashboard(self, guild_id: int) -> tuple[int, int] | None:
        """The (channel_id, message_id) of the guild's dashboard, or None."""
        row = await self.get_settings(guild_id)
        if row is None or row["dashboard_channel_id"] is None:
            return None
        return row["dashboard_channel_id"], row["dashboard_message_id"]

    async def set_dashboard(
        self, guild_id: int, channel_id: int | None, message_id: int | None
    ) -> None:
        """Remembers where the dashboard lives so it can be refreshed in place."""
        self.conn.sync_execute(
            """INSERT INTO guild_settings
                   (guild_id, dashboard_channel_id, dashboard_message_id)
               VALUES (?, ?, ?)
               ON CONFLICT(guild_id) DO UPDATE SET
                   dashboard_channel_id = excluded.dashboard_channel_id,
                   dashboard_message_id = excluded.dashboard_message_id""",
            (guild_id, channel_id, message_id),
        )
        self.conn.sync_commit()
        self._settings_cache.pop(guild_id, None)

    async def guilds_with_dashboard(self):
        """Guilds that have posted a dashboard (for the auto-refresh loop)."""
        cur = self.conn.sync_execute(
            "SELECT guild_id, dashboard_channel_id, dashboard_message_id "
            "FROM guild_settings WHERE dashboard_message_id IS NOT NULL"
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows
