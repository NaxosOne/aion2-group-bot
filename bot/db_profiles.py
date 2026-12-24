"""Storage for member characters, sign-ups and absences.

Mixed into Database (see db.py).
"""

from __future__ import annotations


class ProfilesMixin:
    # ----- Sign-ups -----

    def _fetch_signups(self, message_id: int) -> list[dict]:
        cur = self.conn.sync_execute(
            """SELECT s.*, p.char_name, p.char_class
               FROM signups s LEFT JOIN profiles p ON p.id = s.character_id
               WHERE s.message_id = ? ORDER BY s.joined_at""",
            (message_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        self._signups_cache[message_id] = rows
        return rows

    async def get_signups(self, message_id: int):
        """Sign-ups, oldest first, each carrying its character when one is set."""
        cached = self._signups_cache.get(message_id)
        if cached is not None:
            return list(cached)
        return list(self._fetch_signups(message_id))

    async def get_signups_for_events(
        self, message_ids: list[int]
    ) -> dict[int, list[dict]]:
        """Batched signup lookup for multiple events (eliminates N+1 queries)."""
        result: dict[int, list[dict]] = {}
        missing: list[int] = []
        for mid in message_ids:
            cached = self._signups_cache.get(mid)
            if cached is not None:
                result[mid] = list(cached)
            else:
                result[mid] = []
                missing.append(mid)
        if missing:
            placeholders = ",".join("?" for _ in missing)
            cur = self.conn.sync_execute(
                f"""SELECT s.*, p.char_name, p.char_class
                    FROM signups s LEFT JOIN profiles p ON p.id = s.character_id
                    WHERE s.message_id IN ({placeholders})
                    ORDER BY s.message_id, s.joined_at""",
                tuple(missing),
            )
            grouped: dict[int, list[dict]] = {mid: [] for mid in missing}
            for r in cur.fetchall():
                d = dict(r)
                grouped[d["message_id"]].append(d)
            cur.close()
            for mid, rows in grouped.items():
                self._signups_cache[mid] = rows
                result[mid] = list(rows)
        return result

    async def get_signup(self, message_id: int, user_id: int):
        cached = self._signups_cache.get(message_id)
        if cached is not None:
            for row in cached:
                if row["user_id"] == user_id:
                    return row
            return None
        cur = self.conn.sync_execute(
            "SELECT * FROM signups WHERE message_id = ? AND user_id = ?",
            (message_id, user_id),
        )
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    async def upsert_signup(
        self,
        message_id: int,
        user_id: int,
        display_name: str,
        role: str,
        joined_at: float,
        character_id: int | None = None,
    ) -> None:
        # REPLACE also overwrites joined_at: switching roles sends you to the
        # back of the queue, so you can never bump someone out of the party.
        self.conn.sync_execute(
            """INSERT OR REPLACE INTO signups
               (message_id, user_id, display_name, role, joined_at, character_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (message_id, user_id, display_name, role, joined_at, character_id),
        )
        # A new place in the queue starts unanswered: a check-in answer given
        # for an earlier sign-up (a "no" above all) must not follow the member.
        self.conn.sync_execute(
            "DELETE FROM rsvp WHERE message_id = ? AND user_id = ?",
            (message_id, user_id),
        )
        self.conn.sync_commit()
        self._signups_cache.pop(message_id, None)
        cached_r = self._rsvp_cache.get(message_id)
        if cached_r is not None:
            self._rsvp_cache[message_id] = [
                r for r in cached_r if r["user_id"] != user_id
            ]
        self._notify_guild(self._event_guild_id(message_id))

    async def join_event_atomic(
        self,
        message_id: int,
        user_id: int,
        display_name: str,
        role: str,
        joined_at: float,
        character_id: int | None = None,
        *,
        char_name: str | None = None,
        char_class: str | None = None,
        mark_rsvp_yes: bool = False,
    ) -> list[dict]:
        """Upserts a sign-up (and optional live-checkin YES) in 1 single commit,
        updating RAM caches in place and returning the fresh sign-ups list."""
        self.conn.sync_execute(
            """INSERT OR REPLACE INTO signups
               (message_id, user_id, display_name, role, joined_at, character_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (message_id, user_id, display_name, role, joined_at, character_id),
        )
        if mark_rsvp_yes:
            self.conn.sync_execute(
                """INSERT OR REPLACE INTO rsvp (message_id, user_id, status)
                   VALUES (?, ?, 'yes')""",
                (message_id, user_id),
            )
        else:
            self.conn.sync_execute(
                "DELETE FROM rsvp WHERE message_id = ? AND user_id = ?",
                (message_id, user_id),
            )
        self.conn.sync_commit()

        # Update signups cache surgically when already resident.
        cached_s = self._signups_cache.get(message_id)
        if cached_s is not None and (character_id is None or char_name is not None):
            new_row = {
                "message_id": message_id,
                "user_id": user_id,
                "display_name": display_name,
                "role": role,
                "joined_at": joined_at,
                "character_id": character_id,
                "priority": 0,
                "char_name": char_name,
                "char_class": char_class,
            }
            updated = [s for s in cached_s if s["user_id"] != user_id]
            updated.append(new_row)
            # Keep joined_at ordering (new entry is almost always newest).
            if len(updated) >= 2 and updated[-2]["joined_at"] > joined_at:
                updated.sort(key=lambda s: s["joined_at"])
            self._signups_cache[message_id] = updated
            result = list(updated)
        else:
            self._signups_cache.pop(message_id, None)
            result = list(self._fetch_signups(message_id))

        # Update RSVP cache surgically.
        cached_r = self._rsvp_cache.get(message_id)
        if cached_r is not None:
            updated_r = [r for r in cached_r if r["user_id"] != user_id]
            if mark_rsvp_yes:
                updated_r.append(
                    {"message_id": message_id, "user_id": user_id, "status": "yes"}
                )
            self._rsvp_cache[message_id] = updated_r

        self._notify_guild(self._event_guild_id(message_id))
        return result

    async def set_signup_character(
        self, message_id: int, user_id: int, character_id: int | None
    ) -> bool:
        """Swaps the character brought to an event, keeping the queue position."""
        cur = self.conn.sync_execute(
            "UPDATE signups SET character_id = ? WHERE message_id = ? AND user_id = ?",
            (character_id, message_id, user_id),
        )
        changed = cur.rowcount > 0
        cur.close()
        self.conn.sync_commit()
        if changed:
            self._signups_cache.pop(message_id, None)
        return changed

    async def set_signup_priorities(
        self, message_id: int, priorities: dict[int, int]
    ) -> None:
        """Persist an admin waitlist reorder as per-sign-up priority values."""
        self.conn.sync_executemany(
            "UPDATE signups SET priority = ? WHERE message_id = ? AND user_id = ?",
            [(prio, message_id, uid) for uid, prio in priorities.items()],
        )
        self.conn.sync_commit()
        cached = self._signups_cache.get(message_id)
        if cached is not None:
            for row in cached:
                if row["user_id"] in priorities:
                    row["priority"] = priorities[row["user_id"]]
        self._notify_guild(self._event_guild_id(message_id))

    async def set_signup_role(self, message_id: int, user_id: int, role: str) -> None:
        """Changes a sign-up's role in place (an admin moving a member)."""
        self.conn.sync_execute(
            "UPDATE signups SET role = ? WHERE message_id = ? AND user_id = ?",
            (role, message_id, user_id),
        )
        self.conn.sync_commit()
        cached = self._signups_cache.get(message_id)
        if cached is not None:
            for row in cached:
                if row["user_id"] == user_id:
                    row["role"] = role
                    break
        self._notify_guild(self._event_guild_id(message_id))

    async def remove_signup(self, message_id: int, user_id: int) -> bool:
        """Removes a sign-up, and the member's check-in answer with it."""
        cur = self.conn.sync_execute(
            "DELETE FROM signups WHERE message_id = ? AND user_id = ?",
            (message_id, user_id),
        )
        removed = cur.rowcount > 0
        cur.close()
        self.conn.sync_execute(
            "DELETE FROM rsvp WHERE message_id = ? AND user_id = ?",
            (message_id, user_id),
        )
        self.conn.sync_commit()
        if removed:
            cached_s = self._signups_cache.get(message_id)
            if cached_s is not None:
                self._signups_cache[message_id] = [
                    s for s in cached_s if s["user_id"] != user_id
                ]
            self._notify_guild(self._event_guild_id(message_id))
        cached_r = self._rsvp_cache.get(message_id)
        if cached_r is not None:
            self._rsvp_cache[message_id] = [
                r for r in cached_r if r["user_id"] != user_id
            ]
        return removed

    async def get_user_other_open_events(
        self,
        guild_id: int,
        user_id: int,
        *,
        activity: str,
        exclude_message_id: int,
    ):
        """Other open events of the same activity where `user_id` is signed up."""
        cur = self.conn.sync_execute(
            """SELECT e.* FROM events e
               JOIN signups s ON s.message_id = e.message_id
               WHERE e.guild_id = ? AND e.status = 'open'
                 AND e.activity = ? AND e.message_id != ?
                 AND s.user_id = ?
               ORDER BY e.starts_at IS NULL, e.starts_at, e.message_id""",
            (guild_id, activity, exclude_message_id, user_id),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def get_other_open_signups_for_users(
        self,
        guild_id: int,
        user_ids: list[int],
        *,
        activity: str,
        exclude_message_id: int,
    ):
        """Sign-ups of `user_ids` on other open events of the same activity."""
        if not user_ids:
            return []
        placeholders = ",".join("?" for _ in user_ids)
        cur = self.conn.sync_execute(
            f"""SELECT e.message_id, e.channel_id, e.guild_id, e.title,
                       e.starts_at, s.user_id, s.display_name
                FROM events e
                JOIN signups s ON s.message_id = e.message_id
                WHERE e.guild_id = ? AND e.status = 'open'
                  AND e.activity = ? AND e.message_id != ?
                  AND s.user_id IN ({placeholders})
                ORDER BY e.starts_at IS NULL, e.starts_at, e.message_id, s.joined_at""",
            (guild_id, activity, exclude_message_id, *user_ids),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    # ----- Profiles (the members' characters) -----

    def _invalidate_user_signups_chars(self, user_id: int) -> None:
        """Drops cached signup lists containing `user_id` after character edits."""
        stale = [
            mid
            for mid, rows in list(self._signups_cache._data.items())
            if any(r["user_id"] == user_id for r in rows)
        ]
        for mid in stale:
            self._signups_cache.pop(mid, None)

    async def add_character(
        self,
        guild_id: int,
        user_id: int,
        char_name: str,
        char_class: str,
        role: str,
        make_main: bool = False,
    ) -> int:
        """Registers a character, or updates the one already under that name."""
        cur = self.conn.sync_execute(
            """SELECT id FROM profiles
               WHERE guild_id = ? AND user_id = ? AND char_name = ?""",
            (guild_id, user_id, char_name),
        )
        row = cur.fetchone()
        cur.close()

        if row is None:
            cur = self.conn.sync_execute(
                """INSERT INTO profiles
                       (guild_id, user_id, char_name, char_class, role)
                   VALUES (?, ?, ?, ?, ?)""",
                (guild_id, user_id, char_name, char_class, role),
            )
            character_id, is_first = cur.lastrowid, True
            cur.close()
        else:
            character_id, is_first = row["id"], False
            self.conn.sync_execute(
                """UPDATE profiles SET char_name = ?, char_class = ?, role = ?
                   WHERE id = ?""",
                (char_name, char_class, role, character_id),
            )

        self._profiles_cache.pop((guild_id, user_id), None)
        if make_main or (
            is_first and await self.count_characters(guild_id, user_id) == 1
        ):
            await self._seat_main(guild_id, user_id, character_id)
        self.conn.sync_commit()
        self._profiles_cache.pop((guild_id, user_id), None)
        self._main_class_cache.pop((guild_id, user_id), None)
        self._invalidate_user_signups_chars(user_id)
        self._notify_guild(guild_id)
        return character_id

    async def _seat_main(self, guild_id: int, user_id: int, character_id: int) -> None:
        """Makes `character_id` the one row of that member carrying is_main."""
        self.conn.sync_execute(
            "UPDATE profiles SET is_main = (id = ?) WHERE guild_id = ? AND user_id = ?",
            (character_id, guild_id, user_id),
        )

    async def _reseat_main(self, guild_id: int, user_id: int) -> None:
        """Keeps a main seated after a deletion."""
        cur = self.conn.sync_execute(
            """SELECT id FROM profiles WHERE guild_id = ? AND user_id = ?
               ORDER BY is_main DESC, id LIMIT 1""",
            (guild_id, user_id),
        )
        row = cur.fetchone()
        cur.close()
        if row is not None:
            await self._seat_main(guild_id, user_id, row["id"])

    async def set_main_character(
        self, guild_id: int, user_id: int, character_id: int
    ) -> bool:
        """Promotes one of the member's own characters to main."""
        if await self.get_character(guild_id, user_id, character_id) is None:
            return False
        await self._seat_main(guild_id, user_id, character_id)
        self.conn.sync_commit()
        self._profiles_cache.pop((guild_id, user_id), None)
        self._main_class_cache.pop((guild_id, user_id), None)
        self._notify_guild(guild_id)
        return True

    async def rename_character(
        self, guild_id: int, user_id: int, character_id: int, new_name: str
    ) -> bool:
        """Renames one of the member's own characters. False if missing or duplicate."""
        row = await self.get_character(guild_id, user_id, character_id)
        if row is None:
            return False
        cur = self.conn.sync_execute(
            """SELECT id FROM profiles
               WHERE guild_id = ? AND user_id = ? AND char_name = ? AND id != ?""",
            (guild_id, user_id, new_name, character_id),
        )
        dup = cur.fetchone() is not None
        cur.close()
        if dup:
            return False
        self.conn.sync_execute(
            "UPDATE profiles SET char_name = ? WHERE id = ?",
            (new_name, character_id),
        )
        self.conn.sync_commit()
        self._profiles_cache.pop((guild_id, user_id), None)
        self._invalidate_user_signups_chars(user_id)
        return True

    async def count_characters(self, guild_id: int, user_id: int) -> int:
        cached = self._profiles_cache.get((guild_id, user_id))
        if cached is not None:
            return len(cached)
        cur = self.conn.sync_execute(
            "SELECT COUNT(*) AS n FROM profiles WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        n = cur.fetchone()["n"]
        cur.close()
        return n

    async def get_profiles(self, guild_id: int, user_id: int):
        """A member's characters: main first, then by class, then by name."""
        key = (guild_id, user_id)
        cached = self._profiles_cache.get(key)
        if cached is not None:
            return list(cached)
        cur = self.conn.sync_execute(
            """SELECT * FROM profiles WHERE guild_id = ? AND user_id = ?
               ORDER BY is_main DESC, char_class, char_name""",
            (guild_id, user_id),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        self._profiles_cache[key] = rows
        return list(rows)

    async def get_character(self, guild_id: int, user_id: int, character_id: int):
        """One character, scoped to its owner so ids can't be borrowed."""
        cached = self._profiles_cache.get((guild_id, user_id))
        if cached is not None:
            for row in cached:
                if row["id"] == character_id:
                    return row
            return None
        cur = self.conn.sync_execute(
            "SELECT * FROM profiles WHERE id = ? AND guild_id = ? AND user_id = ?",
            (character_id, guild_id, user_id),
        )
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    async def profile_user_ids(self, guild_id: int) -> list:
        """Every member with at least one character on this server."""
        cur = self.conn.sync_execute(
            "SELECT DISTINCT user_id FROM profiles WHERE guild_id = ?", (guild_id,)
        )
        ids = [row["user_id"] for row in cur.fetchall()]
        cur.close()
        return ids

    async def all_profiles(self, guild_id: int):
        cur = self.conn.sync_execute(
            """SELECT * FROM profiles WHERE guild_id = ?
               ORDER BY user_id, is_main DESC, char_class, char_name""",
            (guild_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    async def roster_counts(self, guild_id: int) -> tuple[int, dict[str, int]]:
        """SQL-aggregated (member_count, {tank, heal, dps}) for the dashboard."""
        cur = self.conn.sync_execute(
            """SELECT COUNT(DISTINCT user_id),
                      COALESCE(SUM(CASE WHEN is_main = 1 AND role = 'tank'
                                        THEN 1 ELSE 0 END), 0),
                      COALESCE(SUM(CASE WHEN is_main = 1 AND role = 'heal'
                                        THEN 1 ELSE 0 END), 0),
                      COALESCE(SUM(CASE WHEN is_main = 1 AND role = 'dps'
                                        THEN 1 ELSE 0 END), 0)
               FROM profiles WHERE guild_id = ?""",
            (guild_id,),
        )
        row = cur.fetchone()
        cur.close()
        return row[0], {"tank": row[1], "heal": row[2], "dps": row[3]}

    async def has_main_profile(self, guild_id: int, user_id: int) -> bool:
        """Whether the member has registered a character at all (onboarded)."""
        cached = self._profiles_cache.get((guild_id, user_id))
        if cached is not None:
            return any(r["is_main"] == 1 for r in cached)
        cur = self.conn.sync_execute(
            """SELECT 1 FROM profiles
               WHERE guild_id = ? AND user_id = ? AND is_main = 1 LIMIT 1""",
            (guild_id, user_id),
        )
        found = cur.fetchone() is not None
        cur.close()
        return found

    async def delete_profile(
        self, guild_id: int, user_id: int, character_id: int | None = None
    ) -> int:
        """Deletes one character, or every one of them. Returns the row count."""
        if character_id is None:
            cur = self.conn.sync_execute(
                "DELETE FROM profiles WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
        else:
            cur = self.conn.sync_execute(
                "DELETE FROM profiles WHERE guild_id = ? AND user_id = ? AND id = ?",
                (guild_id, user_id, character_id),
            )
        count = cur.rowcount
        cur.close()
        await self._reseat_main(guild_id, user_id)
        self.conn.sync_commit()
        self._profiles_cache.pop((guild_id, user_id), None)
        self._main_class_cache.pop((guild_id, user_id), None)
        if count:
            self._invalidate_user_signups_chars(user_id)
            self._notify_guild(guild_id)
        return count

    async def purge_member(self, guild_id: int, user_id: int) -> None:
        """Removes every trace of a member from a guild (they left/were removed)."""
        self.conn.sync_execute(
            "DELETE FROM profiles WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        self.conn.sync_execute(
            "DELETE FROM absences WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        self.conn.sync_execute(
            """DELETE FROM signups WHERE user_id = ? AND message_id IN
               (SELECT message_id FROM events WHERE guild_id = ?)""",
            (user_id, guild_id),
        )
        self.conn.sync_execute(
            """DELETE FROM poll_votes WHERE user_id = ? AND message_id IN
               (SELECT message_id FROM polls WHERE guild_id = ?)""",
            (user_id, guild_id),
        )
        self.conn.sync_execute(
            """DELETE FROM dispo_marks WHERE user_id = ? AND message_id IN
               (SELECT message_id FROM dispos WHERE guild_id = ?)""",
            (user_id, guild_id),
        )
        self.conn.sync_execute(
            """DELETE FROM rsvp WHERE user_id = ? AND message_id IN
               (SELECT message_id FROM events WHERE guild_id = ?)""",
            (user_id, guild_id),
        )
        self.conn.sync_execute(
            "DELETE FROM lfg_entries WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        self.conn.sync_execute(
            "DELETE FROM available_now WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        self.conn.sync_commit()
        self._profiles_cache.pop((guild_id, user_id), None)
        self._main_class_cache.pop((guild_id, user_id), None)
        self._invalidate_user_signups_chars(user_id)
        stale_r = [
            mid
            for mid, rows in list(self._rsvp_cache._data.items())
            if any(r["user_id"] == user_id for r in rows)
        ]
        for mid in stale_r:
            self._rsvp_cache.pop(mid, None)
        self._notify_guild(guild_id)

    async def get_main_classes(self, guild_id: int, user_ids: list) -> dict:
        """{user_id: main character's class}, for members who signed up
        without naming a character."""
        if not user_ids:
            return {}
        sentinel = object()
        result: dict[int, str] = {}
        missing: list[int] = []
        for uid in dict.fromkeys(user_ids):
            key = (guild_id, uid)
            mc = self._main_class_cache.get(key, sentinel)
            if mc is not sentinel:
                if mc is not None:
                    result[uid] = mc
                continue
            cached = self._profiles_cache.get(key)
            if cached is not None:
                found_cls = next(
                    (row["char_class"] for row in cached if row["is_main"] == 1),
                    None,
                )
                self._main_class_cache[key] = found_cls
                if found_cls is not None:
                    result[uid] = found_cls
            else:
                missing.append(uid)
        if missing:
            placeholders = ",".join("?" for _ in missing)
            cur = self.conn.sync_execute(
                f"""SELECT user_id, char_class FROM profiles
                    WHERE guild_id = ? AND is_main = 1
                      AND user_id IN ({placeholders})""",
                (guild_id, *missing),
            )
            fetched = {row["user_id"]: row["char_class"] for row in cur.fetchall()}
            cur.close()
            for uid in missing:
                cls = fetched.get(uid)
                self._main_class_cache[(guild_id, uid)] = cls
                if cls is not None:
                    result[uid] = cls
        return result

    # ----- Absences -----

    async def add_absence(
        self,
        guild_id: int,
        user_id: int,
        starts_on: int,
        ends_on: int,
        reason: str | None,
    ) -> None:
        self.conn.sync_execute(
            """INSERT INTO absences (guild_id, user_id, starts_on, ends_on, reason)
               VALUES (?, ?, ?, ?, ?)""",
            (guild_id, user_id, starts_on, ends_on, reason),
        )
        self.conn.sync_commit()
        self._notify_guild(guild_id)

    async def clear_absences(self, guild_id: int, user_id: int, now_ts: int) -> int:
        """Cancels a member's current or upcoming absences. Returns the count."""
        cur = self.conn.sync_execute(
            "DELETE FROM absences WHERE guild_id = ? AND user_id = ? AND ends_on >= ?",
            (guild_id, user_id, now_ts),
        )
        count = cur.rowcount
        cur.close()
        self.conn.sync_commit()
        if count:
            self._notify_guild(guild_id)
        return count

    async def list_absences(self, guild_id: int, now_ts: int):
        """Current or upcoming absences of the guild, sorted by start date."""
        cur = self.conn.sync_execute(
            """SELECT * FROM absences WHERE guild_id = ? AND ends_on >= ?
               ORDER BY starts_on""",
            (guild_id, now_ts),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows
