"""SQLite storage: events, sign-ups, profiles, absences, polls, availability.

Each event is keyed by the ID of the Discord message that displays it, so
the buttons can find their event again even after a restart.

Hot read-mostly tables (`guild_settings`, `event_types`, `open_event_ids`,
`timer_boards`, `boss_timers`) and active events/signups/RSVPs/profiles use a
strict write-through in-memory cache backed by WAL-mode SQLite with targeted
secondary and partial indexes. Every write commits durably to SQLite and
updates RAM atomically; external raw SQL writes through `self.conn` (such as
in tests) invalidate caches automatically.

Note: a few table/column names are in French (dispos, dispo_marks,
dispo_channel_id...) — they are kept as-is for compatibility with databases
created by earlier versions.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable

from .db_boards import BoardsMixin
from .db_conn import FastConnection, LRUCache
from .db_event_types import EVENT_TYPES_SCHEMA, EventTypesMixin
from .db_profiles import ProfilesMixin
from .db_timers import TIMERS_SCHEMA, TimersMixin

_DISCORD_EPOCH_MS = 1420070400000
_MAX_SQLITE_INT = (1 << 62) - 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    message_id    INTEGER PRIMARY KEY,
    channel_id    INTEGER NOT NULL,
    guild_id      INTEGER NOT NULL,
    creator_id    INTEGER NOT NULL,
    creator_name  TEXT    NOT NULL,
    title         TEXT    NOT NULL,
    activity      TEXT    NOT NULL,               -- Dungeon / PvP / ...
    description   TEXT,
    compo         TEXT    NOT NULL,               -- 'standard', 'support' or 'open'
    size          INTEGER NOT NULL,
    starts_at     INTEGER,                        -- UTC timestamp, NULL = no schedule
    status        TEXT    NOT NULL DEFAULT 'open',-- 'open', 'cancelled' or 'done'
    reminder_sent INTEGER NOT NULL DEFAULT 0,
    rsvp_sent     INTEGER NOT NULL DEFAULT 0,      -- 'are you coming?' prompt posted
    rsvp_prompt_id INTEGER,                        -- message id of that prompt
    voice_created INTEGER NOT NULL DEFAULT 0,      -- temp voice channel claimed
    voice_channel_id INTEGER,                      -- its channel, NULL once cleaned up
    groups        INTEGER NOT NULL DEFAULT 1,      -- display groups; 1 = single party
    emoji         TEXT,                            -- the event type's emoji when posted
    is_card       INTEGER                          -- 1=v2 card, 0=embed, NULL=unknown
);

CREATE TABLE IF NOT EXISTS signups (
    message_id   INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    display_name TEXT    NOT NULL,
    role         TEXT    NOT NULL,                -- 'tank', 'heal' or 'dps'
    joined_at    REAL    NOT NULL,
    character_id INTEGER,                         -- profiles.id, NULL = unspecified
    priority     INTEGER NOT NULL DEFAULT 0,      -- admin reorder; 0 = first-come order
    PRIMARY KEY (message_id, user_id)
);

-- One row per character: a member registers a main and as many alts as
-- they like. Exactly one of their rows carries is_main = 1.
CREATE TABLE IF NOT EXISTS profiles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    char_name  TEXT    NOT NULL COLLATE NOCASE,
    char_class TEXT    NOT NULL,
    role       TEXT    NOT NULL,                  -- 'tank', 'heal' or 'dps'
    is_main    INTEGER NOT NULL DEFAULT 0,
    UNIQUE (guild_id, user_id, char_name)
);

CREATE TABLE IF NOT EXISTS absences (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    starts_on INTEGER NOT NULL,                   -- timestamp of first day at 00:00
    ends_on   INTEGER NOT NULL,                   -- timestamp of last day at 23:59
    reason    TEXT
);

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id           INTEGER PRIMARY KEY,
    welcome_channel_id INTEGER,                   -- channel greeting newcomers
    dispo_channel_id   INTEGER,                   -- weekly availability channel
    dispo_last_posted  INTEGER NOT NULL DEFAULT 0,
    event_channel_id   INTEGER,                   -- where events are posted
    absence_channel_id INTEGER,                   -- where absences are posted
    panel_channel_id   INTEGER,                   -- channel of the quick-actions panel
    panel_message_id   INTEGER,                   -- its message; /panel refreshes it
    admin_role_id      INTEGER,                   -- role treated as a Kisk admin
    voice_category_id  INTEGER,                   -- category for temp voice channels
    lfg_channel_id     INTEGER,                   -- channel of the LFG board
    lfg_message_id     INTEGER,                   -- its message; /lfg board edits it
    dashboard_channel_id INTEGER,                 -- channel of the legion dashboard
    dashboard_message_id INTEGER                  -- its message; auto-refreshed
);

CREATE TABLE IF NOT EXISTS polls (
    message_id INTEGER PRIMARY KEY,
    guild_id   INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    creator_id INTEGER NOT NULL,
    question   TEXT    NOT NULL,
    options    TEXT    NOT NULL,                  -- JSON list of choices
    status     TEXT    NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS poll_votes (
    message_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    choice     INTEGER NOT NULL,
    PRIMARY KEY (message_id, user_id)
);

CREATE TABLE IF NOT EXISTS dispos (
    message_id INTEGER PRIMARY KEY,
    guild_id   INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    week_label TEXT    NOT NULL                   -- e.g. "week of 31/08"
);

CREATE TABLE IF NOT EXISTS dispo_marks (
    message_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    day        INTEGER NOT NULL,                  -- 0 = Monday ... 6 = Sunday
    PRIMARY KEY (message_id, user_id, day)
);

CREATE TABLE IF NOT EXISTS rsvp (
    message_id INTEGER NOT NULL,                  -- the event's message id
    user_id    INTEGER NOT NULL,
    status     TEXT    NOT NULL,                  -- 'yes' or 'no'
    PRIMARY KEY (message_id, user_id)
);

CREATE TABLE IF NOT EXISTS lfg_entries (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    activity   TEXT    NOT NULL,                  -- Dungeon / Raid / PvP / ...
    role       TEXT    NOT NULL,                  -- 'tank', 'heal' or 'dps'
    note       TEXT,                              -- optional free text
    expires_at INTEGER NOT NULL,                  -- UTC timestamp; pruned past this
    PRIMARY KEY (guild_id, user_id, activity)
);

CREATE TABLE IF NOT EXISTS available_now (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,                  -- UTC timestamp; pruned past this
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS recurrences (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id      INTEGER NOT NULL,
    channel_id    INTEGER NOT NULL,
    creator_id    INTEGER NOT NULL,
    creator_name  TEXT    NOT NULL,
    title         TEXT    NOT NULL,
    activity      TEXT    NOT NULL,
    description   TEXT,
    compo         TEXT    NOT NULL,
    size          INTEGER NOT NULL,
    ping_role_id  INTEGER,
    next_at       INTEGER NOT NULL,               -- next occurrence (UTC)
    active        INTEGER NOT NULL DEFAULT 1,
    groups        INTEGER NOT NULL DEFAULT 1       -- siege display groups; 1 = single
);

CREATE TABLE IF NOT EXISTS applications (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id        INTEGER NOT NULL,
    user_id         INTEGER NOT NULL,
    char_name       TEXT    NOT NULL,
    char_class      TEXT    NOT NULL,
    role            TEXT    NOT NULL,
    level_cp        TEXT,
    experience      TEXT,
    availability    TEXT,
    motivation      TEXT,
    status          TEXT    NOT NULL DEFAULT 'pending',  -- pending/accepted/rejected
    reviewer_id     INTEGER,
    reason          TEXT,
    channel_id      INTEGER,                             -- discussion channel
    card_message_id INTEGER,                             -- fiche in officers' channel
    created_at      INTEGER NOT NULL,
    decided_at      INTEGER
);
"""

# Targeted secondary and partial indexes eliminating full table scans and
# temporary B-tree sorts across all hot queries and background checks.
INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_events_guild_status_start
    ON events(guild_id, status, starts_at);
CREATE INDEX IF NOT EXISTS idx_events_open_start
    ON events(starts_at) WHERE status = 'open' AND starts_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_open_rsvp
    ON events(rsvp_sent, starts_at) WHERE status = 'open' AND starts_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_open_voice
    ON events(voice_created, starts_at) WHERE status = 'open' AND starts_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_voice_channel
    ON events(voice_channel_id) WHERE voice_channel_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_rsvp_prompt
    ON events(rsvp_prompt_id) WHERE rsvp_prompt_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_starts_at
    ON events(starts_at) WHERE starts_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_closed_msg
    ON events(message_id) WHERE status != 'open';
CREATE INDEX IF NOT EXISTS idx_signups_msg_joined
    ON signups(message_id, joined_at);
CREATE INDEX IF NOT EXISTS idx_signups_user_msg
    ON signups(user_id, message_id);
CREATE INDEX IF NOT EXISTS idx_profiles_guild_user_order
    ON profiles(guild_id, user_id, is_main DESC, char_class, char_name);
CREATE INDEX IF NOT EXISTS idx_profiles_guild_main
    ON profiles(guild_id, user_id) WHERE is_main = 1;
CREATE INDEX IF NOT EXISTS idx_absences_guild_ends
    ON absences(guild_id, ends_on, starts_on);
CREATE INDEX IF NOT EXISTS idx_absences_guild_user_ends
    ON absences(guild_id, user_id, ends_on);
CREATE INDEX IF NOT EXISTS idx_recurrences_active_next
    ON recurrences(next_at) WHERE active = 1;
CREATE INDEX IF NOT EXISTS idx_recurrences_guild_active
    ON recurrences(guild_id, next_at) WHERE active = 1;
CREATE INDEX IF NOT EXISTS idx_applications_pending
    ON applications(guild_id, user_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_lfg_expires
    ON lfg_entries(expires_at);
CREATE INDEX IF NOT EXISTS idx_lfg_guild_expires
    ON lfg_entries(guild_id, expires_at);
CREATE INDEX IF NOT EXISTS idx_avail_expires
    ON available_now(expires_at);
CREATE INDEX IF NOT EXISTS idx_avail_guild_expires
    ON available_now(guild_id, expires_at);
CREATE INDEX IF NOT EXISTS idx_timer_pings_delete_at
    ON timer_pings(delete_at);
CREATE INDEX IF NOT EXISTS idx_polls_guild
    ON polls(guild_id);
CREATE INDEX IF NOT EXISTS idx_poll_votes_user
    ON poll_votes(user_id, message_id);
CREATE INDEX IF NOT EXISTS idx_dispos_guild
    ON dispos(guild_id);
CREATE INDEX IF NOT EXISTS idx_dispo_marks_user
    ON dispo_marks(user_id, message_id);
CREATE INDEX IF NOT EXISTS idx_rsvp_user
    ON rsvp(user_id, message_id);
"""

_MISSING = object()


class Database(ProfilesMixin, BoardsMixin, EventTypesMixin, TimersMixin):
    def __init__(self, path: str):
        self.path = path
        self.conn: FastConnection | None = None
        # Bounded write-through caches (rebuilt cleanly from SQLite on restart).
        self._settings_cache: LRUCache[int, dict | None] = LRUCache(2048)
        self._event_types_cache: LRUCache[int, list[dict]] = LRUCache(2048)
        self._events_cache: LRUCache[int, dict | None] = LRUCache(2048)
        self._rsvp_prompt_map: LRUCache[int, int] = LRUCache(2048)
        self._signups_cache: LRUCache[int, list[dict]] = LRUCache(1024)
        self._rsvp_cache: LRUCache[int, list[dict]] = LRUCache(1024)
        self._profiles_cache: LRUCache[tuple[int, int], list[dict]] = LRUCache(4096)
        self._main_class_cache: LRUCache[tuple[int, int], str | None] = LRUCache(8192)
        self._timer_boards_cache: LRUCache[int, dict | None] = LRUCache(2048)
        self._boss_timers_cache: LRUCache[int, dict[str, dict]] = LRUCache(2048)
        self._open_event_ids: set[int] | None = None
        # Optional listeners notified on mutations (dashboard dirty-tracking
        # and the unified event-driven scheduler).
        self._guild_change_listeners: list[Callable[[int], None]] = []
        self._schedule_change_listeners: list[Callable[[], None]] = []

    def add_guild_change_listener(self, cb: Callable[[int], None]) -> None:
        if cb not in self._guild_change_listeners:
            self._guild_change_listeners.append(cb)

    def remove_guild_change_listener(self, cb: Callable[[int], None]) -> None:
        if cb in self._guild_change_listeners:
            self._guild_change_listeners.remove(cb)

    def add_schedule_change_listener(self, cb: Callable[[], None]) -> None:
        if cb not in self._schedule_change_listeners:
            self._schedule_change_listeners.append(cb)

    def remove_schedule_change_listener(self, cb: Callable[[], None]) -> None:
        if cb in self._schedule_change_listeners:
            self._schedule_change_listeners.remove(cb)

    def _notify_guild(self, guild_id: int | None) -> None:
        if guild_id is None:
            return
        for cb in self._guild_change_listeners:
            cb(guild_id)

    def _notify_schedule(self) -> None:
        for cb in self._schedule_change_listeners:
            cb()

    def _clear_caches(self) -> None:
        """Drops all in-memory read caches (called on raw `db.conn` writes)."""
        self._settings_cache.clear()
        self._event_types_cache.clear()
        self._events_cache.clear()
        self._rsvp_prompt_map.clear()
        self._signups_cache.clear()
        self._rsvp_cache.clear()
        self._profiles_cache.clear()
        self._main_class_cache.clear()
        self._timer_boards_cache.clear()
        self._boss_timers_cache.clear()
        self._open_event_ids = None

    def _load_open_event_ids(self) -> set[int]:
        cur = self.conn.sync_execute(
            "SELECT message_id FROM events WHERE status = 'open'"
        )
        ids = {row[0] for row in cur.fetchall()}
        cur.close()
        self._open_event_ids = ids
        return ids

    def is_open_event_cached(self, message_id: int) -> bool:
        """O(1) check whether `message_id` is currently an open event."""
        ids = self._open_event_ids
        if ids is None:
            ids = self._load_open_event_ids()
        return message_id in ids

    async def connect(self) -> None:
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self.conn = FastConnection(self.path, on_external_write=self._clear_caches)
        self._retire_slot_profiles()
        self.conn.sync_executescript(SCHEMA)
        self.conn.sync_executescript(EVENT_TYPES_SCHEMA)
        self.conn.sync_executescript(TIMERS_SCHEMA)
        self._add_missing_columns()
        self._import_slot_profiles()
        self.conn.sync_executescript(INDEXES_SQL)
        self.conn.sync_commit()
        self._clear_caches()
        self._load_open_event_ids()

    def _add_missing_columns(self) -> None:
        """Brings a database created by an earlier version up to date.

        CREATE TABLE IF NOT EXISTS leaves existing tables untouched, so
        columns added later have to be applied by hand.
        """
        added = {
            "guild_settings": {
                "event_channel_id": "INTEGER",
                "absence_channel_id": "INTEGER",
                "member_role_id": "INTEGER",  # role that means "validated member"
                "rsvp_channel_id": "INTEGER",  # where RSVP prompts are posted
                "language": "TEXT",  # 'fr' | 'en' | NULL = auto
                "panel_channel_id": "INTEGER",  # quick-actions panel location
                "panel_message_id": "INTEGER",  # so /panel refreshes it in place
                "admin_role_id": "INTEGER",  # role treated as a Kisk admin
                "voice_category_id": "INTEGER",  # category for temp voice channels
                "lfg_channel_id": "INTEGER",  # LFG board location
                "lfg_message_id": "INTEGER",  # so /lfg board refreshes it in place
                "dashboard_channel_id": "INTEGER",  # legion dashboard location
                "dashboard_message_id": "INTEGER",  # auto-refreshed in place
                "recruit_channel_id": "INTEGER",  # officers' recruitment review channel
            },
            "signups": {
                "character_id": "INTEGER",  # which character the member brings
                "priority": "INTEGER NOT NULL DEFAULT 0",  # admin waitlist reorder
            },
            "events": {
                "rsvp_sent": "INTEGER NOT NULL DEFAULT 0",
                "rsvp_prompt_id": "INTEGER",
                "voice_created": "INTEGER NOT NULL DEFAULT 0",
                "voice_channel_id": "INTEGER",
                "groups": "INTEGER NOT NULL DEFAULT 1",
                "emoji": "TEXT",  # the event type's emoji when posted
                "is_card": "INTEGER",  # 1=v2 card, 0=legacy embed, NULL=unknown
            },
            "recurrences": {
                "groups": "INTEGER NOT NULL DEFAULT 1",  # siege split, threaded
            },
            "event_types": {
                "class_check": "INTEGER NOT NULL DEFAULT 1",  # 0 = any class
                "single_signup": "INTEGER NOT NULL DEFAULT 0",  # 1 = one open run
            },
        }
        for table, columns in added.items():
            cur = self.conn.sync_execute(f"PRAGMA table_info({table})")
            existing = {row["name"] for row in cur.fetchall()}
            cur.close()
            for name, kind in columns.items():
                if name not in existing:
                    self.conn.sync_execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {kind}"
                    )
                    if (table, name) == ("event_types", "class_check"):
                        # Once, as the column arrives: raid types that servers
                        # already have start with the check off, like the
                        # default Raid type does for a new server. Admins
                        # change it afterwards with /eventtypes add.
                        self.conn.sync_execute(
                            """UPDATE event_types SET class_check = 0
                               WHERE name LIKE '%raid%'"""
                        )

    def _retire_slot_profiles(self) -> None:
        """Step 1 of the main/alt -> many-characters migration."""
        cur = self.conn.sync_execute("PRAGMA table_info(profiles)")
        columns = {row["name"] for row in cur.fetchall()}
        cur.close()
        if "slot" in columns:  # empty on a fresh database: nothing to migrate
            self.conn.sync_execute("ALTER TABLE profiles RENAME TO profiles_slots")

    def _import_slot_profiles(self) -> None:
        """Step 2: copy the retired rows into the new table, then drop it."""
        cur = self.conn.sync_execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            ("profiles_slots",),
        )
        exists = cur.fetchone() is not None
        cur.close()
        if not exists:
            return
        self.conn.sync_execute(
            """INSERT OR IGNORE INTO profiles
                   (guild_id, user_id, char_name, char_class, role, is_main)
               SELECT guild_id, user_id, char_name, char_class, role, slot = 'main'
               FROM profiles_slots ORDER BY slot DESC"""
        )
        self.conn.sync_execute(
            """UPDATE profiles SET is_main = 1 WHERE id IN (
                   SELECT MIN(id) FROM profiles
                   GROUP BY guild_id, user_id HAVING MAX(is_main) = 0)"""
        )
        self.conn.sync_execute("DROP TABLE profiles_slots")

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    # ----- Events -----

    def _fetch_event_dict(self, message_id: int) -> dict | None:
        cur = self.conn.sync_execute(
            "SELECT * FROM events WHERE message_id = ?", (message_id,)
        )
        row = cur.fetchone()
        cur.close()
        result = dict(row) if row is not None else None
        self._events_cache[message_id] = result
        if result is not None and result.get("rsvp_prompt_id"):
            self._rsvp_prompt_map[result["rsvp_prompt_id"]] = message_id
        return result

    def _event_guild_id(self, message_id: int) -> int | None:
        cached = self._events_cache.get(message_id, _MISSING)
        if cached is not _MISSING:
            return cached["guild_id"] if cached is not None else None
        row = self._fetch_event_dict(message_id)
        return row["guild_id"] if row is not None else None

    async def create_event(self, **fields) -> None:
        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        self.conn.sync_execute(
            f"INSERT INTO events ({columns}) VALUES ({placeholders})",
            tuple(fields.values()),
        )
        self.conn.sync_commit()
        mid = fields["message_id"]
        self._events_cache.pop(mid, None)
        self._signups_cache[mid] = []
        self._rsvp_cache[mid] = []
        status = fields.get("status", "open")
        if self._open_event_ids is not None:
            if status == "open":
                self._open_event_ids.add(mid)
            else:
                self._open_event_ids.discard(mid)
        self._notify_guild(fields.get("guild_id"))
        self._notify_schedule()

    async def get_event(self, message_id: int):
        cached = self._events_cache.get(message_id, _MISSING)
        if cached is not _MISSING:
            return cached
        return self._fetch_event_dict(message_id)

    async def set_event_is_card(self, message_id: int, is_card: bool) -> None:
        """Persists whether an event post uses Components v2 (`is_card = 1`) or
        a legacy embed (`is_card = 0`), avoiding extra `fetch_message` calls."""
        val = 1 if is_card else 0
        self.conn.sync_execute(
            "UPDATE events SET is_card = ? WHERE message_id = ?",
            (val, message_id),
        )
        self.conn.sync_commit()
        cached = self._events_cache.get(message_id, _MISSING)
        if cached is not _MISSING and cached is not None:
            cached["is_card"] = val

    async def update_event_details(
        self,
        message_id: int,
        *,
        title: str,
        starts_at: int | None,
        description: str | None,
        rearm_notifications: bool = False,
    ) -> None:
        """Edits a posted event's text fields (title, schedule, description)."""
        gid = self._event_guild_id(message_id)
        if rearm_notifications:
            self.conn.sync_execute(
                """UPDATE events
                   SET title = ?, starts_at = ?, description = ?,
                       reminder_sent = 0, rsvp_sent = 0
                   WHERE message_id = ?""",
                (title, starts_at, description, message_id),
            )
            self.conn.sync_execute(
                "DELETE FROM rsvp WHERE message_id = ?", (message_id,)
            )
            self._rsvp_cache[message_id] = []
        else:
            self.conn.sync_execute(
                """UPDATE events SET title = ?, starts_at = ?, description = ?
                   WHERE message_id = ?""",
                (title, starts_at, description, message_id),
            )
        self.conn.sync_commit()
        self._events_cache.pop(message_id, None)
        self._notify_guild(gid)
        self._notify_schedule()

    async def set_status(self, message_id: int, status: str) -> None:
        gid = self._event_guild_id(message_id)
        self.conn.sync_execute(
            "UPDATE events SET status = ? WHERE message_id = ?", (status, message_id)
        )
        self.conn.sync_commit()
        cached = self._events_cache.get(message_id, _MISSING)
        if cached is not _MISSING and cached is not None:
            cached["status"] = status
        if self._open_event_ids is not None:
            if status == "open":
                self._open_event_ids.add(message_id)
            else:
                self._open_event_ids.discard(message_id)
        self._notify_guild(gid)
        self._notify_schedule()

    async def get_open_events(self, guild_id: int):
        """Every still-open event of the guild, for redeploying their messages."""
        cur = self.conn.sync_execute(
            "SELECT * FROM events WHERE guild_id = ? AND status = 'open'",
            (guild_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        for r in rows:
            self._events_cache[r["message_id"]] = r
        return rows

    async def events_to_clean(self, now_ts: int, grace_s: int):
        """Events whose channel message should be removed: over by grace_s.

        A scheduled event is judged by starts_at; an already closed event is
        judged by its own age, read from the message's snowflake. Rewritten as
        a `UNION ALL` over indexed ranges so SQLite never scans the whole table.
        """
        cutoff = now_ts - grace_s
        ms_cutoff = cutoff * 1000 - _DISCORD_EPOCH_MS
        if ms_cutoff <= 0:
            msg_cutoff = 0
        elif ms_cutoff >= (_MAX_SQLITE_INT >> 22):
            msg_cutoff = _MAX_SQLITE_INT
        else:
            msg_cutoff = ms_cutoff << 22
        cur = self.conn.sync_execute(
            """SELECT * FROM events
               WHERE starts_at IS NOT NULL AND starts_at < ?
               UNION ALL
               SELECT * FROM events
               WHERE status != 'open'
                 AND message_id < ?
                 AND (starts_at IS NULL OR starts_at >= ?)""",
            (cutoff, msg_cutoff, cutoff),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def delete_event(self, message_id: int) -> None:
        """Removes an event and its sign-ups / RSVP responses, once its channel
        message has been (or is being) cleaned up."""
        gid = self._event_guild_id(message_id)
        cached = self._events_cache.get(message_id, _MISSING)
        if (
            cached is not _MISSING
            and cached is not None
            and cached.get("rsvp_prompt_id")
        ):
            self._rsvp_prompt_map.pop(cached["rsvp_prompt_id"], None)
        self.conn.sync_execute(
            "DELETE FROM signups WHERE message_id = ?", (message_id,)
        )
        self.conn.sync_execute("DELETE FROM rsvp WHERE message_id = ?", (message_id,))
        self.conn.sync_execute("DELETE FROM events WHERE message_id = ?", (message_id,))
        self.conn.sync_commit()
        self._events_cache.pop(message_id, None)
        self._signups_cache.pop(message_id, None)
        self._rsvp_cache.pop(message_id, None)
        if self._open_event_ids is not None:
            self._open_event_ids.discard(message_id)
        self._notify_guild(gid)
        self._notify_schedule()

    async def rekey_event(self, old_message_id: int, new_message_id: int) -> None:
        """Moves an event, its sign-ups and its check-in answers to a new message."""
        old, new = int(old_message_id), int(new_message_id)
        gid = self._event_guild_id(old)
        try:
            self.conn.sync_executescript(
                f"""BEGIN IMMEDIATE;
                    UPDATE events  SET message_id = {new} WHERE message_id = {old};
                    UPDATE signups SET message_id = {new} WHERE message_id = {old};
                    UPDATE rsvp    SET message_id = {new} WHERE message_id = {old};
                    COMMIT;"""
            )
        except Exception:
            self.conn.sync_rollback()
            raise
        old_ev = self._events_cache.pop(old, _MISSING)
        self._events_cache.pop(new, None)
        self._signups_cache.pop(old, None)
        self._signups_cache.pop(new, None)
        self._rsvp_cache.pop(old, None)
        self._rsvp_cache.pop(new, None)
        if (
            old_ev is not _MISSING
            and old_ev is not None
            and old_ev.get("rsvp_prompt_id")
        ):
            self._rsvp_prompt_map[old_ev["rsvp_prompt_id"]] = new
        if self._open_event_ids is not None and old in self._open_event_ids:
            self._open_event_ids.discard(old)
            self._open_event_ids.add(new)
        self._notify_guild(gid)

    async def adopt_stragglers(self, old_message_id: int, new_message_id: int) -> None:
        """Carries over rows written under an event's old message after it moved."""
        old, new = int(old_message_id), int(new_message_id)
        try:
            self.conn.sync_executescript(
                f"""BEGIN IMMEDIATE;
                    UPDATE OR IGNORE signups SET message_id = {new}
                        WHERE message_id = {old};
                    UPDATE OR IGNORE rsvp SET message_id = {new}
                        WHERE message_id = {old};
                    DELETE FROM signups WHERE message_id = {old};
                    DELETE FROM rsvp WHERE message_id = {old};
                    COMMIT;"""
            )
        except Exception:
            self.conn.sync_rollback()
            raise
        self._signups_cache.pop(old, None)
        self._signups_cache.pop(new, None)
        self._rsvp_cache.pop(old, None)
        self._rsvp_cache.pop(new, None)

    async def get_panel(self, guild_id: int) -> tuple[int, int] | None:
        """The (channel_id, message_id) of the guild's panel, or None if unset."""
        row = await self.get_settings(guild_id)
        if row is None or row["panel_channel_id"] is None:
            return None
        return row["panel_channel_id"], row["panel_message_id"]

    async def set_panel(
        self, guild_id: int, channel_id: int | None, message_id: int | None
    ) -> None:
        """Remembers where the quick-actions panel lives so /panel can edit it."""
        self.conn.sync_execute(
            """INSERT INTO guild_settings
                   (guild_id, panel_channel_id, panel_message_id)
               VALUES (?, ?, ?)
               ON CONFLICT(guild_id) DO UPDATE SET
                   panel_channel_id = excluded.panel_channel_id,
                   panel_message_id = excluded.panel_message_id""",
            (guild_id, channel_id, message_id),
        )
        self.conn.sync_commit()
        self._settings_cache.pop(guild_id, None)

    async def upcoming_events(self, guild_id: int, now_ts: int):
        """Open events of the guild: unscheduled, or not started yet."""
        cur = self.conn.sync_execute(
            """SELECT * FROM events
               WHERE guild_id = ? AND status = 'open'
                 AND (starts_at IS NULL OR starts_at >= ?)
               ORDER BY starts_at IS NULL, starts_at""",
            (guild_id, now_ts),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        for r in rows:
            self._events_cache[r["message_id"]] = r
        return rows

    async def next_upcoming_event(self, now_ts: int):
        """The next scheduled event across all guilds (for the bot status)."""
        cur = self.conn.sync_execute(
            """SELECT * FROM events
               WHERE status = 'open' AND starts_at IS NOT NULL AND starts_at >= ?
               ORDER BY starts_at LIMIT 1""",
            (now_ts,),
        )
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    async def events_to_remind(self, now_ts: int, window_s: int):
        """Open events whose reminder is due (start within window_s seconds)."""
        cur = self.conn.sync_execute(
            """SELECT * FROM events
               WHERE status = 'open' AND reminder_sent = 0
                 AND starts_at IS NOT NULL AND starts_at <= ?""",
            (now_ts + window_s,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def mark_reminded(self, message_id: int) -> bool:
        """Atomically claims the reminder for a still-open event."""
        cur = self.conn.sync_execute(
            "UPDATE events SET reminder_sent = 1 "
            "WHERE message_id = ? AND status = 'open' AND reminder_sent = 0",
            (message_id,),
        )
        changed = cur.rowcount > 0
        cur.close()
        self.conn.sync_commit()
        if changed:
            cached = self._events_cache.get(message_id, _MISSING)
            if cached is not _MISSING and cached is not None:
                cached["reminder_sent"] = 1
        return changed

    # ----- Temporary voice channels -----

    async def events_due_for_voice(self, now_ts: int, lead_s: int, grace_s: int):
        """Open scheduled events whose temp voice channel should be created now."""
        cur = self.conn.sync_execute(
            """SELECT * FROM events
               WHERE status = 'open' AND starts_at IS NOT NULL
                 AND voice_created = 0
                 AND starts_at <= ? AND starts_at > ?""",
            (now_ts + lead_s, now_ts - grace_s),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def mark_voice_created(self, message_id: int) -> bool:
        """Atomically claims the voice-channel creation for an open event."""
        cur = self.conn.sync_execute(
            "UPDATE events SET voice_created = 1 "
            "WHERE message_id = ? AND status = 'open' AND voice_created = 0",
            (message_id,),
        )
        changed = cur.rowcount > 0
        cur.close()
        self.conn.sync_commit()
        if changed:
            cached = self._events_cache.get(message_id, _MISSING)
            if cached is not _MISSING and cached is not None:
                cached["voice_created"] = 1
        return changed

    async def set_voice_channel(self, message_id: int, channel_id: int) -> None:
        self.conn.sync_execute(
            "UPDATE events SET voice_channel_id = ? WHERE message_id = ?",
            (channel_id, message_id),
        )
        self.conn.sync_commit()
        cached = self._events_cache.get(message_id, _MISSING)
        if cached is not _MISSING and cached is not None:
            cached["voice_channel_id"] = channel_id
        self._notify_schedule()

    async def clear_voice_channel(self, message_id: int) -> None:
        """Forgets the channel (kept voice_created = 1 so it isn't recreated)."""
        self.conn.sync_execute(
            "UPDATE events SET voice_channel_id = NULL WHERE message_id = ?",
            (message_id,),
        )
        self.conn.sync_commit()
        cached = self._events_cache.get(message_id, _MISSING)
        if cached is not _MISSING and cached is not None:
            cached["voice_channel_id"] = None

    async def events_with_stale_voice(self, now_ts: int, grace_s: int):
        """Events whose temp voice channel should be cleaned up."""
        cur = self.conn.sync_execute(
            """SELECT * FROM events
               WHERE voice_channel_id IS NOT NULL
                 AND (status IN ('done', 'cancelled') OR starts_at < ?)""",
            (now_ts - grace_s,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    # ----- Recurring events -----

    async def create_recurrence(self, **fields) -> int:
        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        cur = self.conn.sync_execute(
            f"INSERT INTO recurrences ({columns}) VALUES ({placeholders})",
            tuple(fields.values()),
        )
        rec_id = cur.lastrowid
        cur.close()
        self.conn.sync_commit()
        self._notify_guild(fields.get("guild_id"))
        self._notify_schedule()
        return rec_id

    async def recurrences_due(self, now_ts: int, lead_s: int):
        """Active recurrences whose next occurrence is within the lead window."""
        cur = self.conn.sync_execute(
            "SELECT * FROM recurrences WHERE active = 1 AND next_at <= ?",
            (now_ts + lead_s,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def advance_recurrence(
        self, recurrence_id: int, old_next_at: int, new_next_at: int
    ) -> bool:
        """Atomically moves a recurrence to its next occurrence."""
        cur = self.conn.sync_execute(
            "UPDATE recurrences SET next_at = ? "
            "WHERE id = ? AND next_at = ? AND active = 1",
            (new_next_at, recurrence_id, old_next_at),
        )
        changed = cur.rowcount > 0
        cur.close()
        self.conn.sync_commit()
        if changed:
            self._notify_schedule()
        return changed

    async def list_recurrences(self, guild_id: int):
        cur = self.conn.sync_execute(
            "SELECT * FROM recurrences WHERE guild_id = ? AND active = 1 "
            "ORDER BY next_at",
            (guild_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def count_recurrences(self, guild_id: int) -> int:
        cur = self.conn.sync_execute(
            "SELECT COUNT(*) FROM recurrences WHERE guild_id = ? AND active = 1",
            (guild_id,),
        )
        count = cur.fetchone()[0]
        cur.close()
        return count

    async def deactivate_recurrence(self, recurrence_id: int, guild_id: int) -> bool:
        cur = self.conn.sync_execute(
            "UPDATE recurrences SET active = 0 WHERE id = ? AND guild_id = ?",
            (recurrence_id, guild_id),
        )
        changed = cur.rowcount > 0
        cur.close()
        self.conn.sync_commit()
        if changed:
            self._notify_guild(guild_id)
            self._notify_schedule()
        return changed

    # ----- Recruitment -----

    async def create_application(self, **fields) -> int:
        fields.setdefault("created_at", int(time.time()))
        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        cur = self.conn.sync_execute(
            f"INSERT INTO applications ({columns}) VALUES ({placeholders})",
            tuple(fields.values()),
        )
        app_id = cur.lastrowid
        cur.close()
        self.conn.sync_commit()
        return app_id

    async def get_application(self, app_id: int):
        cur = self.conn.sync_execute(
            "SELECT * FROM applications WHERE id = ?", (app_id,)
        )
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    async def get_pending_application(self, guild_id: int, user_id: int):
        cur = self.conn.sync_execute(
            """SELECT * FROM applications
               WHERE guild_id = ? AND user_id = ? AND status = 'pending'""",
            (guild_id, user_id),
        )
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    async def set_application_card(
        self, app_id: int, channel_id: int, card_message_id: int
    ) -> None:
        self.conn.sync_execute(
            "UPDATE applications SET channel_id = ?, card_message_id = ? WHERE id = ?",
            (channel_id, card_message_id, app_id),
        )
        self.conn.sync_commit()

    async def set_application_status(
        self, app_id: int, status: str, *, reviewer_id: int | None, reason: str | None
    ) -> bool:
        """Decide a still-pending application. False if already decided."""
        cur = self.conn.sync_execute(
            """UPDATE applications
               SET status = ?, reviewer_id = ?, reason = ?, decided_at = ?
               WHERE id = ? AND status = 'pending'""",
            (status, reviewer_id, reason, int(time.time()), app_id),
        )
        changed = cur.rowcount > 0
        cur.close()
        self.conn.sync_commit()
        return changed

    async def delete_application(self, app_id: int) -> None:
        self.conn.sync_execute("DELETE FROM applications WHERE id = ?", (app_id,))
        self.conn.sync_commit()

    # ----- RSVP ("are you coming?" before the event) -----

    async def events_to_rsvp(self, now_ts: int, window_s: int):
        """Scheduled open events whose RSVP prompt is due and not yet sent."""
        cur = self.conn.sync_execute(
            """SELECT * FROM events
               WHERE status = 'open' AND rsvp_sent = 0
                 AND starts_at IS NOT NULL AND starts_at <= ?""",
            (now_ts + window_s,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def mark_rsvp_sent(self, message_id: int) -> bool:
        """Atomically claims the RSVP prompt for a still-open event."""
        cur = self.conn.sync_execute(
            "UPDATE events SET rsvp_sent = 1 "
            "WHERE message_id = ? AND status = 'open' AND rsvp_sent = 0",
            (message_id,),
        )
        changed = cur.rowcount > 0
        cur.close()
        self.conn.sync_commit()
        if changed:
            cached = self._events_cache.get(message_id, _MISSING)
            if cached is not _MISSING and cached is not None:
                cached["rsvp_sent"] = 1
        return changed

    async def events_in_checkin(self, now_ts: int, lead_s: int):
        """Open events with a check-in posted that start within `lead_s`."""
        cur = self.conn.sync_execute(
            """SELECT * FROM events
               WHERE status = 'open' AND rsvp_sent = 1
                 AND rsvp_prompt_id IS NOT NULL
                 AND starts_at IS NOT NULL AND starts_at > ? AND starts_at <= ?""",
            (now_ts, now_ts + lead_s),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def set_rsvp_prompt_id(self, message_id: int, prompt_id: int) -> None:
        self.conn.sync_execute(
            "UPDATE events SET rsvp_prompt_id = ? WHERE message_id = ?",
            (prompt_id, message_id),
        )
        self.conn.sync_commit()
        cached = self._events_cache.get(message_id, _MISSING)
        if cached is not _MISSING and cached is not None:
            cached["rsvp_prompt_id"] = prompt_id
        self._rsvp_prompt_map[prompt_id] = message_id
        self._notify_schedule()

    async def get_event_by_rsvp_prompt(self, prompt_id: int):
        """The event a given RSVP prompt message belongs to (for its buttons)."""
        mapped_mid = self._rsvp_prompt_map.get(prompt_id)
        if mapped_mid is not None:
            ev = await self.get_event(mapped_mid)
            if ev is not None and ev.get("rsvp_prompt_id") == prompt_id:
                return ev
            self._rsvp_prompt_map.pop(prompt_id, None)
        cur = self.conn.sync_execute(
            "SELECT * FROM events WHERE rsvp_prompt_id = ?", (prompt_id,)
        )
        row = cur.fetchone()
        cur.close()
        if row is None:
            return None
        ev = dict(row)
        self._events_cache[ev["message_id"]] = ev
        self._rsvp_prompt_map[prompt_id] = ev["message_id"]
        return ev

    async def set_rsvp(self, message_id: int, user_id: int, status: str) -> None:
        self.conn.sync_execute(
            """INSERT OR REPLACE INTO rsvp (message_id, user_id, status)
               VALUES (?, ?, ?)""",
            (message_id, user_id, status),
        )
        self.conn.sync_commit()
        cached = self._rsvp_cache.get(message_id)
        if cached is not None:
            updated = [r for r in cached if r["user_id"] != user_id]
            updated.append(
                {"message_id": message_id, "user_id": user_id, "status": status}
            )
            self._rsvp_cache[message_id] = updated

    async def rsvp_respond_atomic(
        self,
        message_id: int,
        user_id: int,
        status: str,
        *,
        remove_signup: bool = False,
    ) -> None:
        """Records a check-in answer (and drops the seat on decline) in 1 commit."""
        if remove_signup:
            self.conn.sync_execute(
                "DELETE FROM signups WHERE message_id = ? AND user_id = ?",
                (message_id, user_id),
            )
        self.conn.sync_execute(
            """INSERT OR REPLACE INTO rsvp (message_id, user_id, status)
               VALUES (?, ?, ?)""",
            (message_id, user_id, status),
        )
        self.conn.sync_commit()
        if remove_signup:
            cached_s = self._signups_cache.get(message_id)
            if cached_s is not None:
                self._signups_cache[message_id] = [
                    s for s in cached_s if s["user_id"] != user_id
                ]
            self._notify_guild(self._event_guild_id(message_id))
        cached_r = self._rsvp_cache.get(message_id)
        if cached_r is not None:
            updated = [r for r in cached_r if r["user_id"] != user_id]
            updated.append(
                {"message_id": message_id, "user_id": user_id, "status": status}
            )
            self._rsvp_cache[message_id] = updated

    async def get_rsvps(self, message_id: int):
        cached = self._rsvp_cache.get(message_id)
        if cached is not None:
            return list(cached)
        cur = self.conn.sync_execute(
            "SELECT * FROM rsvp WHERE message_id = ?", (message_id,)
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        self._rsvp_cache[message_id] = rows
        return list(rows)

    # ----- Per-guild settings -----

    async def get_settings(self, guild_id: int):
        cached = self._settings_cache.get(guild_id, _MISSING)
        if cached is not _MISSING:
            return cached
        cur = self.conn.sync_execute(
            "SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)
        )
        row = cur.fetchone()
        cur.close()
        result = dict(row) if row is not None else None
        self._settings_cache[guild_id] = result
        return result

    async def set_setting(self, guild_id: int, column: str, value) -> None:
        # `column` always comes from the code (never from user input).
        self.conn.sync_execute(
            f"""INSERT INTO guild_settings (guild_id, {column}) VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET {column} = excluded.{column}""",
            (guild_id, value),
        )
        self.conn.sync_commit()
        self._settings_cache.pop(guild_id, None)
        self._notify_guild(guild_id)
        self._notify_schedule()

    async def get_language(self, guild_id: int) -> str | None:
        row = await self.get_settings(guild_id)
        return row["language"] if row else None

    async def set_language(self, guild_id: int, lang: str | None) -> None:
        await self.set_setting(guild_id, "language", lang)

    async def guilds_with_availability(self):
        """Guilds where the weekly availability board is enabled."""
        cur = self.conn.sync_execute(
            "SELECT * FROM guild_settings WHERE dispo_channel_id IS NOT NULL"
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    # ----- Scheduler deadline introspection (indexed MIN queries) -----

    def next_group_deadline(
        self,
        now_ts: int,
        *,
        rsvp_window_s: int,
        checkin_lead_s: int,
        voice_lead_s: int,
        voice_grace_s: int,
        cleanup_grace_s: int,
        recurrence_lead_s: int,
    ) -> int | None:
        """Earliest UTC timestamp when any Groups background action is due."""
        deadlines: list[int] = []

        # 1. Next RSVP prompt due: starts_at - rsvp_window_s
        cur = self.conn.sync_execute(
            """SELECT MIN(starts_at) FROM events
               WHERE status = 'open' AND rsvp_sent = 0
                 AND starts_at IS NOT NULL"""
        )
        v = cur.fetchone()[0]
        cur.close()
        if v is not None:
            deadlines.append(v - rsvp_window_s)

        # 2. Next check-in autofill window: starts_at - checkin_lead_s (while open)
        if checkin_lead_s > 0:
            cur = self.conn.sync_execute(
                """SELECT MIN(starts_at) FROM events
                   WHERE status = 'open' AND rsvp_sent = 1
                     AND rsvp_prompt_id IS NOT NULL
                     AND starts_at IS NOT NULL AND starts_at > ?""",
                (now_ts,),
            )
            v = cur.fetchone()[0]
            cur.close()
            if v is not None:
                # Inside an active check-in window, re-check at deadline or soon.
                deadlines.append(max(now_ts + 15, v - checkin_lead_s))

        # 3. Next voice channel creation: starts_at - voice_lead_s
        cur = self.conn.sync_execute(
            """SELECT MIN(starts_at) FROM events
               WHERE status = 'open' AND voice_created = 0
                 AND starts_at IS NOT NULL AND starts_at > ?""",
            (now_ts - voice_grace_s,),
        )
        v = cur.fetchone()[0]
        cur.close()
        if v is not None:
            deadlines.append(v - voice_lead_s)

        # 4. Next stale voice cleanup
        cur = self.conn.sync_execute(
            """SELECT MIN(CASE WHEN status IN ('done', 'cancelled') THEN 0
                               ELSE COALESCE(starts_at, 0) + ? END)
               FROM events WHERE voice_channel_id IS NOT NULL""",
            (voice_grace_s,),
        )
        v = cur.fetchone()[0]
        cur.close()
        if v is not None:
            deadlines.append(v)

        # 5. Next recurring event due: next_at - recurrence_lead_s
        cur = self.conn.sync_execute(
            "SELECT MIN(next_at) FROM recurrences WHERE active = 1"
        )
        v = cur.fetchone()[0]
        cur.close()
        if v is not None:
            deadlines.append(v - recurrence_lead_s)

        # 6. Next past event cleanup: starts_at + cleanup_grace_s
        if cleanup_grace_s > 0:
            cur = self.conn.sync_execute(
                "SELECT MIN(starts_at) FROM events WHERE starts_at IS NOT NULL"
            )
            v = cur.fetchone()[0]
            cur.close()
            if v is not None:
                deadlines.append(v + cleanup_grace_s)

        # 7. Next upcoming event start (for bot status & dashboard updates)
        cur = self.conn.sync_execute(
            """SELECT MIN(starts_at) FROM events
               WHERE status = 'open' AND starts_at IS NOT NULL AND starts_at >= ?""",
            (now_ts,),
        )
        v = cur.fetchone()[0]
        cur.close()
        if v is not None:
            deadlines.append(v)

        return min(deadlines) if deadlines else None

    def next_lfg_expiry(self) -> int | None:
        """Earliest UTC timestamp when any LFG or available-now entry expires."""
        c1 = self.conn.sync_execute("SELECT MIN(expires_at) FROM lfg_entries")
        v1 = c1.fetchone()[0]
        c1.close()
        c2 = self.conn.sync_execute("SELECT MIN(expires_at) FROM available_now")
        v2 = c2.fetchone()[0]
        c2.close()
        vals = [v for v in (v1, v2) if v is not None]
        return min(vals) if vals else None

    def next_timer_ping_delete(self) -> int | None:
        cur = self.conn.sync_execute("SELECT MIN(delete_at) FROM timer_pings")
        v = cur.fetchone()[0]
        cur.close()
        return v

    # ----- Polls (/vote) -----

    async def create_poll(
        self,
        message_id: int,
        guild_id: int,
        channel_id: int,
        creator_id: int,
        question: str,
        options_json: str,
    ) -> None:
        self.conn.sync_execute(
            """INSERT INTO polls
               (message_id, guild_id, channel_id, creator_id, question, options)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (message_id, guild_id, channel_id, creator_id, question, options_json),
        )
        self.conn.sync_commit()

    async def get_poll(self, message_id: int):
        cur = self.conn.sync_execute(
            "SELECT * FROM polls WHERE message_id = ?", (message_id,)
        )
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    async def set_poll_status(self, message_id: int, status: str) -> None:
        self.conn.sync_execute(
            "UPDATE polls SET status = ? WHERE message_id = ?", (status, message_id)
        )
        self.conn.sync_commit()

    async def set_vote(self, message_id: int, user_id: int, choice: int) -> None:
        self.conn.sync_execute(
            """INSERT OR REPLACE INTO poll_votes (message_id, user_id, choice)
               VALUES (?, ?, ?)""",
            (message_id, user_id, choice),
        )
        self.conn.sync_commit()

    async def get_votes(self, message_id: int):
        cur = self.conn.sync_execute(
            "SELECT * FROM poll_votes WHERE message_id = ? ORDER BY rowid",
            (message_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    # ----- Weekly availability (/availability) -----

    async def create_availability(
        self, message_id: int, guild_id: int, channel_id: int, week_label: str
    ) -> None:
        self.conn.sync_execute(
            """INSERT INTO dispos (message_id, guild_id, channel_id, week_label)
               VALUES (?, ?, ?, ?)""",
            (message_id, guild_id, channel_id, week_label),
        )
        self.conn.sync_commit()

    async def get_availability(self, message_id: int):
        cur = self.conn.sync_execute(
            "SELECT * FROM dispos WHERE message_id = ?", (message_id,)
        )
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    async def toggle_availability(
        self, message_id: int, user_id: int, day: int
    ) -> bool:
        """Ticks/unticks a day. Returns True if the day was just ticked."""
        cur = self.conn.sync_execute(
            "DELETE FROM dispo_marks WHERE message_id = ? AND user_id = ? AND day = ?",
            (message_id, user_id, day),
        )
        deleted = cur.rowcount > 0
        cur.close()
        if deleted:
            self.conn.sync_commit()
            return False
        self.conn.sync_execute(
            "INSERT INTO dispo_marks (message_id, user_id, day) VALUES (?, ?, ?)",
            (message_id, user_id, day),
        )
        self.conn.sync_commit()
        return True

    async def clear_availability(self, message_id: int, user_id: int) -> None:
        """Removes every day a member ticked on a board."""
        self.conn.sync_execute(
            "DELETE FROM dispo_marks WHERE message_id = ? AND user_id = ?",
            (message_id, user_id),
        )
        self.conn.sync_commit()

    async def get_availability_marks(self, message_id: int):
        cur = self.conn.sync_execute(
            "SELECT * FROM dispo_marks WHERE message_id = ? ORDER BY rowid",
            (message_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows
