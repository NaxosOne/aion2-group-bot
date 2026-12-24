"""Performance, scalability, concurrency, cache-consistency, and leak tests.

Locks in the architectural invariants across all 5 optimization phases:
  1. Zero full-table scans on all hot SQLite queries + WAL/PRAGMA config.
  2. Write-through RAM cache crash recovery & raw-conn invalidation parity.
  3. Non-blocking burst concurrency (50 concurrent sign-ups + 30 RSVPs) with
     leading/trailing coalescing and zero lock-across-HTTP stalls.
  4. Event-driven scheduler deadlines, dirty-tracked dashboard, presence dedup,
     and O(1) message-delete filtering.
  5. Seat chart cache hit, O(N) autofill parity, and zero lock/cache leaks.

Run: pytest
"""

from __future__ import annotations

import asyncio
import io
import sqlite3
import time
from types import SimpleNamespace

import pytest

from bot import views, views_common, views_rsvp
from bot.cogs import dashboard as dashboard_cog
from bot.cogs.groups import Groups
from bot.db import Database
from bot.logic import COMPO_OPEN, COMPO_STANDARD, COMPO_SUPPORT
from bot.redraw import EVENT_REDRAWER, PROMPT_REDRAWER
from bot.scheduler import EventDrivenLoop
from bot.utils import rsvp as rsvp_utils
from bot.utils import seatchart

GUILD = 42


def _seed_event(db: Database, mid: int, *, starts_at: int | None = None, **extra):
    base = {
        "message_id": mid,
        "channel_id": 200,
        "guild_id": GUILD,
        "creator_id": 1,
        "creator_name": "Seia",
        "title": f"Raid {mid}",
        "activity": "Raid",
        "description": "Bring scrolls",
        "compo": COMPO_SUPPORT,
        "size": 10,
        "starts_at": starts_at,
        "status": "open",
        "groups": 1,
        "emoji": "🐉",
        "is_card": 1,
    }
    base.update(extra)
    return db.create_event(**base)


def test_wal_and_pragmas_configured_on_disk_db(tmp_path):
    async def go():
        db = Database(str(tmp_path / "pragmas.db"))
        await db.connect()
        try:
            mode = (await db.conn.execute_fetchall("PRAGMA journal_mode"))[0][0]
            sync = (await db.conn.execute_fetchall("PRAGMA synchronous"))[0][0]
            temp = (await db.conn.execute_fetchall("PRAGMA temp_store"))[0][0]
            auto_cp = (await db.conn.execute_fetchall("PRAGMA wal_autocheckpoint"))[0][
                0
            ]
            return mode.lower(), sync, temp, auto_cp
        finally:
            await db.close()

    assert asyncio.run(go()) == ("wal", 1, 2, 0)


def test_all_hot_queries_use_indexes_no_full_table_scans(tmp_path):
    async def go():
        path = str(tmp_path / "explain.db")
        db = Database(path)
        await db.connect()
        now = int(time.time())
        # Populate enough rows across multiple guilds so SQLite's cost model
        # chooses index searches over trivial 1-page scans after ANALYZE.
        for g in range(1, 6):
            gid = GUILD + g - 1
            for i in range(40):
                mid = g * 10000 + i
                status = "open" if i < 5 else "done"
                starts = now + 3600 + i * 60 if i < 5 else now - 90000 - i
                db.conn.sync_execute(
                    """INSERT INTO events (
                        message_id, channel_id, guild_id, creator_id, creator_name,
                        title, activity, compo, size, starts_at, status, rsvp_sent,
                        rsvp_prompt_id, voice_created, voice_channel_id
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        mid,
                        200,
                        gid,
                        1,
                        "Seia",
                        f"Ev{mid}",
                        "Raid",
                        COMPO_SUPPORT,
                        10,
                        starts,
                        status,
                        1 if i == 0 else 0,
                        900000 + mid if i == 0 else None,
                        0,
                        800000 + mid if i == 1 else None,
                    ),
                )
                for u in range(1, 6):
                    db.conn.sync_execute(
                        "INSERT INTO signups VALUES (?,?,?,?,?,?,?)",
                        (mid, gid * 1000 + u, f"P{u}", "dps", float(now + u), None, 0),
                    )
            for u in range(1, 50):
                uid = gid * 1000 + u
                db.conn.sync_execute(
                    "INSERT INTO profiles "
                    "(guild_id, user_id, char_name, char_class, role, is_main) "
                    "VALUES (?,?,?,?,?,?)",
                    (gid, uid, f"C{u}", "Templar", "tank", 1),
                )
                db.conn.sync_execute(
                    "INSERT INTO absences "
                    "(guild_id, user_id, starts_on, ends_on, reason) "
                    "VALUES (?,?,?,?,?)",
                    (gid, uid, now - 100, now + 3600 * (u % 3 - 1), "away"),
                )
                db.conn.sync_execute(
                    "INSERT INTO applications "
                    "(guild_id, user_id, char_name, char_class, role, "
                    "status, created_at) VALUES (?,?,?,?,?,?,?)",
                    (
                        gid,
                        uid,
                        f"A{u}",
                        "Templar",
                        "tank",
                        "pending" if u == 1 else "accepted",
                        now,
                    ),
                )
                db.conn.sync_execute(
                    "INSERT INTO lfg_entries VALUES (?,?,?,?,?,?)",
                    (
                        gid,
                        uid,
                        "Dungeon",
                        "tank",
                        None,
                        now + (3600 if u % 2 else -3600),
                    ),
                )
                db.conn.sync_execute(
                    "INSERT INTO timer_pings VALUES (?,?,?)",
                    (gid * 10000 + u, 200, now + (600 if u % 2 else -600)),
                )
            for r in range(10):
                db.conn.sync_execute(
                    """INSERT INTO recurrences (
                        guild_id, channel_id, creator_id, creator_name, title, activity,
                        compo, size, next_at, active
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        gid,
                        200,
                        1,
                        "Seia",
                        f"W{r}",
                        "Raid",
                        COMPO_STANDARD,
                        10,
                        now + 7200 + r * 100,
                        1 if r < 2 else 0,
                    ),
                )
        db.conn.sync_commit()
        await db.close()

        conn = sqlite3.connect(path)
        conn.execute("ANALYZE")
        cutoff = now - 86400
        sample_mid = 10000
        sample_uid = GUILD * 1000 + 1
        queries = {
            "get_open_events": (
                "SELECT * FROM events WHERE guild_id = ? AND status = 'open'",
                (GUILD,),
            ),
            "upcoming_events": (
                "SELECT * FROM events WHERE guild_id = ? AND status = 'open' "
                "AND (starts_at IS NULL OR starts_at >= ?) "
                "ORDER BY starts_at IS NULL, starts_at",
                (GUILD, now),
            ),
            "next_upcoming_event": (
                "SELECT * FROM events WHERE status = 'open' "
                "AND starts_at IS NOT NULL AND starts_at >= ? "
                "ORDER BY starts_at LIMIT 1",
                (now,),
            ),
            "events_to_rsvp": (
                "SELECT * FROM events WHERE status = 'open' AND rsvp_sent = 0 "
                "AND starts_at IS NOT NULL AND starts_at <= ?",
                (now + 3600,),
            ),
            "events_in_checkin": (
                "SELECT * FROM events WHERE status = 'open' AND rsvp_sent = 1 "
                "AND rsvp_prompt_id IS NOT NULL AND starts_at IS NOT NULL "
                "AND starts_at > ? AND starts_at <= ?",
                (now, now + 900),
            ),
            "events_due_for_voice": (
                "SELECT * FROM events WHERE status = 'open' "
                "AND starts_at IS NOT NULL AND voice_created = 0 "
                "AND starts_at <= ? AND starts_at > ?",
                (now + 900, now - 10800),
            ),
            "events_with_stale_voice": (
                "SELECT * FROM events WHERE voice_channel_id IS NOT NULL "
                "AND (status IN ('done', 'cancelled') OR starts_at < ?)",
                (now - 10800,),
            ),
            "get_event_by_rsvp_prompt": (
                "SELECT * FROM events WHERE rsvp_prompt_id = ?",
                (900000 + sample_mid,),
            ),
            "events_to_clean": (
                "SELECT * FROM events WHERE starts_at IS NOT NULL AND starts_at < ? "
                "UNION ALL "
                "SELECT * FROM events WHERE status != 'open' AND message_id < ? "
                "AND (starts_at IS NULL OR starts_at >= ?)",
                (cutoff, 1000, cutoff),
            ),
            "get_signups": (
                "SELECT s.*, p.char_name, p.char_class FROM signups s "
                "LEFT JOIN profiles p ON p.id = s.character_id "
                "WHERE s.message_id = ? ORDER BY s.joined_at",
                (sample_mid,),
            ),
            "get_user_other_open_events": (
                "SELECT e.* FROM events e "
                "JOIN signups s ON s.message_id = e.message_id "
                "WHERE e.guild_id = ? AND e.status = 'open' AND e.activity = ? "
                "AND e.message_id != ? AND s.user_id = ?",
                (GUILD, "Raid", 9999, sample_uid),
            ),
            "get_main_classes": (
                "SELECT user_id, char_class FROM profiles "
                "WHERE guild_id = ? AND is_main = 1 AND user_id IN (?, ?)",
                (GUILD, sample_uid, sample_uid + 1),
            ),
            "all_profiles": (
                "SELECT * FROM profiles WHERE guild_id = ? "
                "ORDER BY user_id, is_main DESC, char_class, char_name",
                (GUILD,),
            ),
            "list_absences": (
                "SELECT * FROM absences WHERE guild_id = ? AND ends_on >= ? "
                "ORDER BY starts_on",
                (GUILD, now),
            ),
            "recurrences_due": (
                "SELECT * FROM recurrences WHERE active = 1 AND next_at <= ?",
                (now + 86400,),
            ),
            "get_pending_application": (
                "SELECT * FROM applications "
                "WHERE guild_id = ? AND user_id = ? AND status = 'pending'",
                (GUILD, sample_uid),
            ),
            "prune_lfg": (
                "DELETE FROM lfg_entries WHERE expires_at <= ?",
                (now,),
            ),
            "due_timer_pings": (
                "SELECT * FROM timer_pings WHERE delete_at <= ?",
                (now,),
            ),
        }
        scans = {}
        for name, (sql, params) in queries.items():
            plan = "; ".join(
                r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)
            )
            if "SCAN " in plan:
                scans[name] = plan
        conn.close()
        return scans

    assert asyncio.run(go()) == {}


def test_write_through_cache_crash_recovery_and_external_write_parity(tmp_path):
    async def go():
        path = str(tmp_path / "recovery.db")
        db1 = Database(path)
        await db1.connect()
        now = int(time.time())
        await db1.set_language(GUILD, "fr")
        await db1.upsert_event_type(GUILD, "Siege", emoji="⚔️", single_signup=True)
        cid = await db1.add_character(GUILD, 77, "Aegis", "Templar", "tank")
        await _seed_event(db1, 500, starts_at=now + 3600)
        await db1.join_event_atomic(
            500,
            77,
            "Kael",
            "tank",
            float(now),
            cid,
            char_name="Aegis",
            char_class="Templar",
            mark_rsvp_yes=True,
        )
        await db1.set_timer_board(GUILD, 200, 900)
        await db1.set_boss_spawn(GUILD, "gartua", now + 1800, 77)

        snap_hot = (
            await db1.get_language(GUILD),
            await db1.event_is_single_signup(GUILD, "Siege"),
            await db1.get_event(500),
            await db1.get_signups(500),
            await db1.get_rsvps(500),
            await db1.get_profiles(GUILD, 77),
            await db1.get_timer_board(GUILD),
            await db1.get_boss_timers(GUILD),
            db1.is_open_event_cached(500),
        )

        # Raw SQL write through db.conn must invalidate RAM cache immediately.
        await db1.conn.execute(
            "UPDATE events SET title = 'Renamed' WHERE message_id = 500"
        )
        await db1.conn.commit()
        assert (await db1.get_event(500))["title"] == "Renamed"
        await db1.conn.execute(
            "UPDATE events SET title = 'Raid 500' WHERE message_id = 500"
        )
        await db1.conn.commit()
        await db1.close()

        # Reopen fresh Database from disk (simulating restart / crash recovery).
        db2 = Database(path)
        await db2.connect()
        try:
            snap_cold = (
                await db2.get_language(GUILD),
                await db2.event_is_single_signup(GUILD, "Siege"),
                await db2.get_event(500),
                await db2.get_signups(500),
                await db2.get_rsvps(500),
                await db2.get_profiles(GUILD, 77),
                await db2.get_timer_board(GUILD),
                await db2.get_boss_timers(GUILD),
                db2.is_open_event_cached(500),
            )
            assert snap_cold == snap_hot
        finally:
            await db2.close()

    asyncio.run(go())


def test_on_raw_message_delete_skips_sql_for_non_event_messages(tmp_path):
    async def go():
        db = Database(str(tmp_path / "del.db"))
        await db.connect()
        try:
            await _seed_event(db, 100)
            assert db.is_open_event_cached(100) is True
            assert db.is_open_event_cached(999999) is False

            # Spy on sync_execute to verify zero SQL calls on non-event deletes.
            sql_calls = 0
            orig = db.conn.sync_execute

            def spy(sql, params=()):
                nonlocal sql_calls
                sql_calls += 1
                return orig(sql, params)

            db.conn.sync_execute = spy
            cog = Groups(SimpleNamespace(db=db))
            for mid in range(2000, 2200):
                await cog.on_raw_message_delete(SimpleNamespace(message_id=mid))
            assert sql_calls == 0

            # Deleting an open event DOES cancel it and evicts its cached ID.
            db.conn.sync_execute = orig
            await cog.on_raw_message_delete(SimpleNamespace(message_id=100))
            assert db.is_open_event_cached(100) is False
            assert (await db.get_event(100))["status"] == "cancelled"
        finally:
            await db.close()

    asyncio.run(go())


def test_raid_night_50_concurrent_signups_coalesce_and_never_block_ack(
    tmp_path, monkeypatch
):
    async def go():
        db = Database(str(tmp_path / "burst.db"))
        await db.connect()
        try:
            await _seed_event(db, 700, compo=COMPO_OPEN, size=25, starts_at=None)
            patch_calls = 0
            patch_seen_counts: list[int] = []
            lock_held_during_ack: list[bool] = []
            lock_held_during_patch: list[bool] = []

            async def slow_refresh(client, event):
                nonlocal patch_calls
                lock_held_during_patch.append(views_common.EVENT_LOCKS[700].locked())
                patch_calls += 1
                # Simulate Discord REST PATCH latency so concurrent clicks
                # arrive while the first edit is in flight.
                await asyncio.sleep(0.05)
                patch_seen_counts.append(len(await client.db.get_signups(700)))

            monkeypatch.setattr(views, "refresh_event_message", slow_refresh)

            guild = SimpleNamespace(
                id=GUILD, preferred_locale="en-US", emojis=(), get_member=lambda _: None
            )
            client = SimpleNamespace(db=db, get_guild=lambda _: guild)
            sv = views.SignupView("en")

            async def click(uid: int):
                async def send_message(*_a, **_kw):
                    lock_held_during_ack.append(views_common.EVENT_LOCKS[700].locked())
                    await asyncio.sleep(0.005)

                async def followup_send(*_a, **_kw):
                    pass

                ix = SimpleNamespace(
                    client=client,
                    guild=guild,
                    guild_id=GUILD,
                    user=SimpleNamespace(id=uid, display_name=f"Player{uid}"),
                    message=SimpleNamespace(
                        id=700, flags=SimpleNamespace(components_v2=True)
                    ),
                    response=SimpleNamespace(send_message=send_message),
                    followup=SimpleNamespace(send=followup_send),
                )
                await sv._join(ix, "dps")

            await asyncio.gather(*(click(i) for i in range(1, 51)))
            await EVENT_REDRAWER.drain(700)

            signups = await db.get_signups(700)
            assert len(signups) == 50
            # Lock was NEVER held during any interaction ack or Discord PATCH.
            assert any(lock_held_during_ack) is False
            assert any(lock_held_during_patch) is False
            # 50 simultaneous sign-ups collapsed into at most 3 PATCHes!
            assert 1 <= patch_calls <= 3
            # The final coalesced PATCH saw all 50 players.
            assert patch_seen_counts[-1] == 50
        finally:
            views_common.forget_event_state(700)
            await db.close()

    asyncio.run(go())


def test_rsvp_30_concurrent_responses_coalesce_without_lock_across_http(
    tmp_path, monkeypatch
):
    async def go():
        db = Database(str(tmp_path / "rsvp_burst.db"))
        await db.connect()
        try:
            now = int(time.time())
            await _seed_event(db, 800, compo=COMPO_OPEN, size=30, starts_at=now + 3600)
            await db.mark_rsvp_sent(800)
            await db.set_rsvp_prompt_id(800, 801)
            for uid in range(1, 31):
                await db.upsert_signup(800, uid, f"P{uid}", "dps", float(uid))

            prompt_edits = 0
            lock_during_edit: list[bool] = []
            monkeypatch.setattr(views_rsvp, "refresh_event_message", _noop)

            guild = SimpleNamespace(id=GUILD, preferred_locale="en-US")
            client = SimpleNamespace(db=db, get_guild=lambda _: guild)
            view = views_rsvp.RSVPView("en")

            async def tap(uid: int):
                async def defer():
                    pass

                async def edit_original(**_kw):
                    nonlocal prompt_edits
                    lock_during_edit.append(views_common.EVENT_LOCKS[800].locked())
                    prompt_edits += 1
                    await asyncio.sleep(0.04)

                async def followup_send(*_a, **_kw):
                    pass

                ix = SimpleNamespace(
                    client=client,
                    guild=guild,
                    user=SimpleNamespace(id=uid, display_name=f"P{uid}"),
                    message=SimpleNamespace(id=801),
                    response=SimpleNamespace(defer=defer),
                    edit_original_response=edit_original,
                    followup=SimpleNamespace(send=followup_send),
                )
                await view._respond(ix, rsvp_utils.YES)

            await asyncio.gather(*(tap(i) for i in range(1, 31)))
            await PROMPT_REDRAWER.drain(800)

            rsvps = await db.get_rsvps(800)
            assert len(rsvps) == 30
            assert any(lock_during_edit) is False
            assert 1 <= prompt_edits <= 3
        finally:
            views_common.forget_event_state(800)
            await db.close()

    asyncio.run(go())


def test_event_lifecycle_cleans_up_locks_and_caches_no_leak(tmp_path):
    async def go():
        db = Database(str(tmp_path / "soak.db"))
        await db.connect()
        views_common.EVENT_LOCKS.clear()
        views_common._POST_IS_CARD.clear()
        try:
            cog = Groups(SimpleNamespace(db=db, get_channel=lambda _: None))
            for mid in range(1, 201):
                await _seed_event(db, mid)
                _ = views_common.EVENT_LOCKS[mid]
                views_common._remember_post_kind(mid, True)
                ev = await db.get_event(mid)
                await cog.delete_event_listing(ev)
            assert len(views_common.EVENT_LOCKS) == 0
            assert len(views_common._POST_IS_CARD) == 0
            assert len(db._open_event_ids) == 0
        finally:
            await db.close()

    asyncio.run(go())


def test_event_driven_scheduler_wakes_immediately_on_notify():
    async def go():
        runs = 0
        done = asyncio.Event()

        class _Bot:
            async def wait_until_ready(self):
                return None

        async def step():
            nonlocal runs
            runs += 1
            if runs >= 2:
                done.set()

        sched = EventDrivenLoop(
            _Bot(),
            "test",
            step,
            lambda now: now + 3600.0,
            max_sleep=3600.0,
            min_sleep=0.01,
        )
        sched.start()
        try:
            await asyncio.sleep(0.02)
            assert runs == 1
            t0 = time.perf_counter()
            sched.notify()
            await asyncio.wait_for(done.wait(), timeout=1.0)
            assert time.perf_counter() - t0 < 0.5
            assert runs == 2
        finally:
            sched.cancel()

    asyncio.run(go())


def test_seatchart_cache_hit_and_visual_invariants():
    image_mod = pytest.importorskip("PIL.Image")
    labels = {
        "tank": "Tank",
        "heal": "Heal",
        "dps": "DPS",
        "party": "Party",
        "waiting": "Waitlist",
        "open": "open",
        "seated": "{n} of {size} seated",
        "more": "+{n} more waiting",
    }
    signups = [
        {"user_id": i, "role": ("tank", "heal", "dps")[i % 3], "display_name": f"P{i}"}
        for i in range(1, 25)
    ]
    png1 = seatchart.render("Cache Test", COMPO_OPEN, 24, signups, 3, labels)
    t0 = time.perf_counter()
    png2 = seatchart.render("Cache Test", COMPO_OPEN, 24, signups, 3, labels)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert png1 is png2
    assert elapsed_ms < 1.0
    im = image_mod.open(io.BytesIO(png1))
    assert im.width == seatchart.WIDTH


def test_dashboard_skips_noop_edits_and_presence_dedups(tmp_path):
    async def go():
        db = Database(str(tmp_path / "dash.db"))
        await db.connect()
        try:
            await db.set_dashboard(GUILD, 200, 300)
            edits = []

            class _Msg:
                async def edit(self, **kw):
                    edits.append(kw)

            class _Ch:
                def get_partial_message(self, _mid):
                    return _Msg()

            presences = []

            async def change_presence(**kw):
                presences.append(kw["activity"].name)

            client = SimpleNamespace(
                db=db,
                get_channel=lambda _cid: _Ch(),
                get_guild=lambda _gid: SimpleNamespace(
                    id=GUILD, preferred_locale="en-US"
                ),
                change_presence=change_presence,
            )
            sigs: dict[int, tuple] = {}
            await dashboard_cog.refresh_dashboard(client, GUILD, "en", last_sigs=sigs)
            await dashboard_cog.refresh_dashboard(client, GUILD, "en", last_sigs=sigs)
            assert len(edits) == 1  # second call skipped because content unchanged

            # Mutating guild state triggers a fresh edit.
            await _seed_event(db, 901, starts_at=int(time.time()) + 3600)
            await dashboard_cog.refresh_dashboard(client, GUILD, "en", last_sigs=sigs)
            assert len(edits) == 2

            # Presence dedup: identical text does not resend gateway frames.
            groups = Groups(client)
            await groups.status()
            await groups.status()
            assert len(presences) == 1
        finally:
            await db.close()

    asyncio.run(go())


def test_autofill_swaps_exact_order_and_scaling():
    roles = ("tank", "heal", "dps")
    signups = [
        {"user_id": i, "role": roles[i % 3], "joined_at": float(i), "priority": 0}
        for i in range(1, 401)
    ]
    responses = {i: rsvp_utils.YES for i in range(201, 401)}
    responses[199] = rsvp_utils.NO
    swaps, ranking = rsvp_utils.autofill_swaps(COMPO_OPEN, 200, signups, responses)
    assert len(swaps) == 200
    # Declined player 199 must be swapped out first before silent player 200.
    assert swaps[0] == (199, 201)
    assert swaps[1] == (200, 202)
    assert len(set(ranking)) == 400


async def _noop(*_args, **_kwargs):
    return None
