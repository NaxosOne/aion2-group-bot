"""Storage for the boss timers board (/timers).

One board per server, a row per timer the server has touched (a ping role, a
custom respawn time or schedule, a reported spawn), and the short-lived ping
messages the bot still has to delete.
"""

from __future__ import annotations

TIMERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS timer_boards (
    guild_id     INTEGER PRIMARY KEY,
    channel_id   INTEGER,
    message_id   INTEGER,                  -- the board; edited in place
    timezone     TEXT,                     -- game server clock (IANA name)
    lead_minutes INTEGER                   -- how long before a spawn to ping
);

CREATE TABLE IF NOT EXISTS boss_timers (
    guild_id        INTEGER NOT NULL,
    key             TEXT    NOT NULL,      -- see utils.boss_timers.TIMERS
    role_id         INTEGER,               -- role pinged before a spawn
    respawn_minutes INTEGER,               -- field boss: custom respawn time
    schedule        TEXT,                  -- clock timer: custom schedule
    spawn_at        INTEGER,               -- field boss: reported next spawn
    set_by          INTEGER,               -- member who reported it
    pinged_for      INTEGER,               -- spawn time the last ping was for
    PRIMARY KEY (guild_id, key)
);

CREATE TABLE IF NOT EXISTS timer_pings (
    message_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    delete_at  INTEGER NOT NULL
);
"""

_CONFIG_COLUMNS = ("role_id", "respawn_minutes", "schedule")
_MISSING = object()


class TimersMixin:
    """Boss timers. Mixed into Database (uses self.conn)."""

    # ----- The board and its settings -----

    async def get_timer_board(self, guild_id: int):
        cached = self._timer_boards_cache.get(guild_id, _MISSING)
        if cached is not _MISSING:
            return cached
        cur = self.conn.sync_execute(
            "SELECT * FROM timer_boards WHERE guild_id = ?", (guild_id,)
        )
        row = cur.fetchone()
        cur.close()
        result = dict(row) if row is not None else None
        self._timer_boards_cache[guild_id] = result
        return result

    async def set_timer_board(
        self, guild_id: int, channel_id: int | None, message_id: int | None
    ) -> None:
        self.conn.sync_execute(
            """INSERT INTO timer_boards (guild_id, channel_id, message_id)
               VALUES (?, ?, ?)
               ON CONFLICT(guild_id) DO UPDATE SET
                   channel_id = excluded.channel_id,
                   message_id = excluded.message_id""",
            (guild_id, channel_id, message_id),
        )
        self.conn.sync_commit()
        self._timer_boards_cache.pop(guild_id, None)
        self._notify_schedule()

    async def set_timer_settings(
        self,
        guild_id: int,
        *,
        timezone: str | None = None,
        lead_minutes: int | None = None,
    ) -> None:
        """Changes the settings given; the others keep their value."""
        self.conn.sync_execute(
            "INSERT OR IGNORE INTO timer_boards (guild_id) VALUES (?)", (guild_id,)
        )
        self.conn.sync_execute(
            """UPDATE timer_boards SET
                   timezone = COALESCE(?, timezone),
                   lead_minutes = COALESCE(?, lead_minutes)
               WHERE guild_id = ?""",
            (timezone, lead_minutes, guild_id),
        )
        self.conn.sync_commit()
        self._timer_boards_cache.pop(guild_id, None)
        self._notify_schedule()

    async def timer_boards(self):
        """Every posted board (for the refresh and ping loop)."""
        cur = self.conn.sync_execute(
            "SELECT * FROM timer_boards WHERE message_id IS NOT NULL"
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        for r in rows:
            self._timer_boards_cache[r["guild_id"]] = r
        return rows

    # ----- Timers -----

    async def get_boss_timers(self, guild_id: int) -> dict:
        """The server's stored timer rows, by key. Untouched timers have none."""
        cached = self._boss_timers_cache.get(guild_id)
        if cached is not None:
            return dict(cached)
        cur = self.conn.sync_execute(
            "SELECT * FROM boss_timers WHERE guild_id = ?", (guild_id,)
        )
        rows = {row["key"]: dict(row) for row in cur.fetchall()}
        cur.close()
        self._boss_timers_cache[guild_id] = rows
        return dict(rows)

    def _ensure_boss_timer(self, guild_id: int, key: str) -> None:
        self.conn.sync_execute(
            "INSERT OR IGNORE INTO boss_timers (guild_id, key) VALUES (?, ?)",
            (guild_id, key),
        )

    async def set_boss_spawn(
        self, guild_id: int, key: str, spawn_at: int, user_id: int
    ) -> None:
        """Records a member's report of when a field boss spawns next."""
        self._ensure_boss_timer(guild_id, key)
        self.conn.sync_execute(
            "UPDATE boss_timers SET spawn_at = ?, set_by = ? "
            "WHERE guild_id = ? AND key = ?",
            (spawn_at, user_id, guild_id, key),
        )
        self.conn.sync_commit()
        self._boss_timers_cache.pop(guild_id, None)
        self._notify_schedule()

    async def clear_boss_spawns(self, guild_id: int, keys) -> None:
        """Forgets the reported spawn of the given field bosses."""
        key_list = list(keys)
        if not key_list:
            return
        placeholders = ",".join("?" for _ in key_list)
        self.conn.sync_execute(
            f"UPDATE boss_timers SET spawn_at = NULL, set_by = NULL "
            f"WHERE guild_id = ? AND key IN ({placeholders})",
            (guild_id, *key_list),
        )
        self.conn.sync_commit()
        self._boss_timers_cache.pop(guild_id, None)
        self._notify_schedule()

    async def set_boss_timer_config(self, guild_id: int, key: str, **changes) -> None:
        """Sets role_id, respawn_minutes and/or schedule (None clears one)."""
        unknown = set(changes) - set(_CONFIG_COLUMNS)
        if unknown:
            raise ValueError(f"not a timer setting: {sorted(unknown)}")
        if not changes:
            return
        self._ensure_boss_timer(guild_id, key)
        assignments = ", ".join(f"{col} = ?" for col in changes)
        self.conn.sync_execute(
            f"UPDATE boss_timers SET {assignments} WHERE guild_id = ? AND key = ?",
            (*changes.values(), guild_id, key),
        )
        self.conn.sync_commit()
        self._boss_timers_cache.pop(guild_id, None)
        self._notify_schedule()

    async def claim_boss_ping(self, guild_id: int, key: str, spawn_at: int) -> bool:
        """Atomically claims the ping for one spawn. False if already sent."""
        cur = self.conn.sync_execute(
            """INSERT INTO boss_timers (guild_id, key, pinged_for) VALUES (?, ?, ?)
               ON CONFLICT(guild_id, key) DO UPDATE SET
                   pinged_for = excluded.pinged_for
               WHERE boss_timers.pinged_for IS NOT excluded.pinged_for""",
            (guild_id, key, spawn_at),
        )
        changed = cur.rowcount > 0
        cur.close()
        self.conn.sync_commit()
        if changed:
            self._boss_timers_cache.pop(guild_id, None)
        return changed

    # ----- Ping messages awaiting deletion -----

    async def add_timer_ping(
        self, message_id: int, channel_id: int, delete_at: int
    ) -> None:
        self.conn.sync_execute(
            "INSERT OR REPLACE INTO timer_pings (message_id, channel_id, delete_at) "
            "VALUES (?, ?, ?)",
            (message_id, channel_id, delete_at),
        )
        self.conn.sync_commit()
        self._notify_schedule()

    async def due_timer_pings(self, now_ts: int):
        cur = self.conn.sync_execute(
            "SELECT * FROM timer_pings WHERE delete_at <= ?", (now_ts,)
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def remove_timer_ping(self, message_id: int) -> None:
        self.conn.sync_execute(
            "DELETE FROM timer_pings WHERE message_id = ?", (message_id,)
        )
        self.conn.sync_commit()
