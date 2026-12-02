# Changelog

All notable changes to Kisk are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses
[Semantic Versioning](https://semver.org/) (pre-1.0, so the API may still move).

## [Unreleased]

### Changed

- **Sign-ups are columns again.** Event posts show Tank, Support/Heal and
  DPS side by side, each headed by the colour of its button (🟦 🟩 🟥). The
  buttons sit together in one row underneath, in the same order: the three
  roles with live counts ("Support · 2 open", grey once full), Leave, and ⚙️
  for the staff tools (Complete, Cancel, Edit, Manage queue). Waiting players
  appear under the role they picked, marked ⏳ with their place in line. The
  header is the time in bold plus the officer's note led by **Note:**; the
  pink banner sits under the columns, and the "Created by" line is gone. A
  large open party (up to 25) flows into three columns instead of being cut
  off, and a long roster is tightened before anyone is hidden.
- **The server's own Aion 2 class icons.** A server emoji named exactly after
  the class (`:Gladiator:`, `:Templar:`, …) is used on event posts, the
  character picker and the class buttons. The drawn `kk_*` icons are no
  longer used.
- **`/redeploy` moves older card-style posts onto the column layout.**
  Discord does not let a card be edited into the column post, so each open
  event still shown as a card is posted again, silently, with its sign-ups,
  waitlist order and check-in answers carried over, and the card is deleted.
  Its discussion thread is kept and gets a link to the new post. Events that
  have already started are left alone.

### Added

- **Change a member's role from Manage queue.** Pick a member, press
  **Change role**, then Tank, Heal (Support on a support party) or DPS. They
  keep their place in the queue, their character and their check-in answer;
  the seat they leave goes to the next in line, and they are told their new
  role and whether they are in the party or waiting. It is the admin's call,
  so the class table is not consulted.
- **Support party of 10.** A new party setup, in the panel and in `/event`:
  2 tanks / 4 support / 4 DPS. On these events the Heal button and seats are
  called "Support" (clerics and chanters sign up there); a freed or unanswered
  seat only goes to a waitlisted player of the same role, as in the other
  role-based setups.
- **Seats follow the class.** On events with per-role seats (standard and
  support parties), a registered character can only take a seat its class
  fits: Templar tanks; Cleric and Chanter heal or support; Gladiator,
  Assassin, Ranger, Sorcerer and Spiritmaster are DPS. A member with several
  characters is only offered the ones that fit. Members with no registered
  character, and open events, are not checked. The check is a switch on each
  event type (`/eventtypes add name:… class_check:False`) and is off for
  raids, where any class may sign up for any role; the role seats themselves
  still apply.
- **Field boss timers restart on their own.** After a reported spawn passes,
  the board keeps counting to the next one as an estimate (marked `≈`) until a
  member reports the real kill; after two unreported respawns it reads "not
  set" again.
- **Boss timers.** `/timers post` puts a live board in a channel: field bosses
  (Gartua, Lagta, Dartan, Kashapa) are reported by members with a button, and
  abyss bosses and the Spacetime Rift follow the game server's clock. Times
  show in each member's own timezone. `/timers role` pings a role before a
  spawn and removes the ping a few minutes later; `/timers settings`,
  `/timers respawn` and `/timers schedule` adjust the clock and the timings.
- **Each server's own event types.** `/eventtypes list/add/remove` lets admins
  edit the list behind the panel's event-type dropdown and `/event`'s type,
  from Discord. A type can ping a role when a group is created, carry its own
  emoji, and be staff-only (hidden from and refused to non-moderators). New
  servers start with the hard-mode dungeons and a staff-only Raid.

### Changed

- **Manage queue is a seat chart.** The panel now draws the queue as a
  picture: one column per role with a pill for every seat, dotted pills with
  a heart for open seats, the waitlist underneath in calling order, and a
  pink ring around the picked member. Needs Pillow (added to
  `requirements.txt`); without it, for a siege-sized party, or if drawing
  fails, the panel shows the same queue as a text card by role. Names are
  drawn with the built-in font: fancy Unicode letters are folded to plain
  ones, accents are dropped, and emoji in a name are left out.
- **A pink, kawaii look.** Every embed now takes its colour from one pastel
  palette (`bot/theme.py`): pink by default, mint for a full party, berry for
  cancelled, butter for completed. Embeds are signed "Kawaii Kisk ♡" with a
  new pink avatar, the panel has a new pink banner, and the player-facing
  English replies are warmer (hearts and sparkles at the end of a line, the
  instructions themselves unchanged). The artwork is now served from this
  repository rather than upstream.
- **The check-in fills empty seats by itself.** "Can't make it" now gives the
  seat up at once and the next player on the waitlist moves up. The waitlist
  is pinged by the check-in too and can answer it: 15 minutes before the start
  (`RSVP_DEADLINE_MINUTES`, `0` to turn off), a party seat whose holder never
  replied goes to a waitlisted player who said they're coming, same role only
  in a standard party. The two trade places in the queue, and the prompt shows
  the deadline. Answers are cleared when a member leaves, re-signs or the
  event is rescheduled. Members get a private note when they decline or mark
  themselves ready, a promoted player is reminded to confirm, signing up after
  the check-in went out counts as coming, and the prompt stays in step with
  joins and leaves on the event post.
- **Event posts no longer show the large banner image**, so the channel stays
  compact. `/event`'s type is now an autocomplete over the server's list.
- **Done deletes the event.** Pressing Done now removes the listing (and its
  RSVP prompt and temporary voice channel) instead of posting a "completed"
  message; only the member who pressed it gets a private confirmation.

- **Tidier event buttons.** Leave sits on the top row beside Tank / Heal / DPS;
  Complete event (the former Done, now grey), Cancel event, Edit and Manage
  queue share the second row.
- **Manage queue can remove a player** from an event, and opens with a single
  sign-up.

### Removed

- The **Calendar** and **Invite LFG** buttons on event posts. Older posts that
  still show them swap to the current buttons on the next click.
- The reminder message sent 15 minutes before the start. The "are you coming?"
  prompt is now the only ping ahead of an event.

### Fixed

- **Newcomer welcome now follows access.** When a server gates access behind a
  validated-member role or the recruitment flow, the public "Welcome to the
  legion" board is no longer posted (and the newcomer tagged) on join in a
  channel they can't see yet — they get the "Postuler" invite instead, and the
  public greeting is posted once they're validated (the moment they gain access
  to the channel). Servers without gated access are unchanged (greeted on join).

## [0.6.0] - 2026-09-01

### Added

- **Recruitment flow (`/recruit`).** Newcomers are DMed an application form
  (class, role, level/CP, experience, availability, motivation); each candidate
  gets a dedicated private channel to talk with officers, plus a review card in
  the officers' channel with Accept / Reject. Accept grants the validated-member
  role (which starts profile onboarding); Reject DMs an optional reason. The
  card, channel and data are cleaned up automatically if the candidate leaves.
  Enable it with `/recruit channel`; Kisk needs the **Manage Channels**
  permission. ([#59])
- **Standing recruitment desk (`/recruit post`).** Posts a permanent, branded
  **Apply** panel in a channel (sectioned embed + a "RECRUITMENT" banner), so
  members who joined before recruitment was enabled — or who missed the on-join
  DM — can apply any time. Moderators only. ([#60], [#62])
- **Automatic past-event cleanup.** Past event messages are removed from their
  channel after a grace period, keeping event channels tidy. ([#57])

### Fixed

- A deleted event message no longer keeps firing its reminder / RSVP prompt, and
  an RSVP on a cancelled or completed event is now rejected. ([#54])

### Changed

- Dropped the redundant "availability cleared" confirmation toast. ([#58])
- **Internal:** split the oversized `db.py` and `views.py` into focused modules
  (`db_profiles` / `db_boards` mixins; `views_common` / `views_edit` /
  `views_rsvp`). ([#55], [#56])

## [0.5.2] - 2026-08-30

### Security

- **An event title could smuggle an `@everyone` ping.** Notification messages
  (reminders, completion, cancellation, reschedule and waitlist-promotion
  notices, and the discussion-thread intro) put the member-supplied event title
  into the message body without restricting mentions, so an event titled
  `@everyone` made Kisk mass-ping the server — bypassing the moderator-only
  `@everyone` gate. Every such send now allows user mentions only.

### Fixed

- `SignupView` leaked one lock per event for the bot's lifetime; the lock is now
  dropped when an event is completed or cancelled (its buttons are gone, so no
  interaction reaches it again).
- Party/pool pings no longer silently fail on large sieges. A ping built from a
  whole party or pool (reminders, RSVP prompts, completion/cancellation notices,
  LFG invites, waitlist promotions) could exceed Discord's 2000-character
  message limit for a maxed siege (up to 200 members) and fail to send at all —
  so nobody was pinged. Mentions are now trimmed to fit (`join_mentions`), and
  the ping goes out.

## [0.5.1] - 2026-08-30

### Fixed

- A member who left a server kept lingering in the LFG pool and the "available
  now" list until their entry expired; leaving now clears both immediately
  (`purge_member`).
- A **recurring siege** lost its group split: `/event comp:Open groups:N
  repeat:Weekly` stored the total size but not the group count, so each posted
  instance rendered as one flat party instead of N groups. The group count is
  now stored on the recurrence and reproduced on every instance.

### Changed

- **Every background loop is now crash-resilient.** discord.py stops a task loop
  the first time its coroutine raises, which would silently freeze a background
  job (reminders, RSVP prompts, voice channels, recurring events, bot status,
  the weekly availability post, the LFG prune and the dashboard refresh). A
  `resilient_tick` wrapper now logs the failure and lets the next tick run. This
  supersedes the narrower LFG/dashboard guard added earlier in this cycle.
- Removed an unused helper (`logic.role_capacity`).

## [0.5.0] - 2026-08-30

### Added

- **Legion dashboard** — the first Phase 4 feature. `/dashboard` (moderators)
  posts one auto-refreshing overview per server (updates every couple of
  minutes) that gathers, in one embed: upcoming events with fill and the roles
  still short, the LFG pool and "available now" counts, current absences, active
  recurring series, and roster health (members + tank/heal/DPS split among
  mains). Read-only; a dedicated refresh loop keeps it current. ([#46])

## [0.4.0] - 2026-08-30

### Added

- **"Available now" status** — a lighter, activity-agnostic companion to LFG.
  Mark yourself available to play right now (default 2h) with the LFG board's
  **✋ I'm around now** button or `/lfg available on`; the board shows an
  **Available now** section at the top. Shares the LFG expiry/prune loop.
- **Looking for group (LFG)** — the first Phase 3 feature. `/lfg looking`
  (activity, role, optional note, auto-expiry) adds a member to the server's
  live pool; `/lfg stop` removes them. Moderators post a persistent **LFG
  board** with `/lfg board` (one per server, like `/panel`) that shows the pool
  grouped by activity, with **🔎 I'm looking** / **🛑 Stop looking** buttons; a
  background loop prunes expired entries and refreshes the board. Open events
  gain an **Invite LFG** button (creator or moderator) that pings the pool
  members who fit a still-open role. ([#43])

## [0.3.1] - 2026-08-30

### Fixed

- A maxed-out siege (8 groups × 25) with a long waitlist could exceed Discord's
  6000-char embed ceiling — even with every field under the 1024 per-field
  limit — and fail to render. The composition and waitlist fields now share a
  total budget so the embed always stays valid. ([#40])

## [0.3.0] - 2026-08-30

### Added

- **Branded embeds** — a consistent Kisk author line across embeds, the banner
  on the `/panel`, and an original per-event-type banner (Dungeon, Raid, PvP, …)
  on event embeds. Artwork is served by URL (`ASSET_BASE_URL`); SVG sources plus
  `scripts/render_banners.py` produce the PNGs.
- **Siege events (multiple groups)** — add `groups:` to an Open `/event` to
  split one roster across several equal groups (Group 1 / 2 / 3); sign-up and
  waitlist are unchanged.
- **Weekly availability upgrades** — the board now shows a "Most available:
  Saturday (8), Friday (6)" summary, and a Clear-mine button wipes your week in
  one click.
- **Recurring events** — `/event … repeat: Weekly` (moderators) makes an event
  repeat every week; Kisk posts each instance a day ahead. Manage them with
  `/recurring list` and `/recurring stop`.
- **Calendar export** — a Calendar button on any event returns an `.ics` file of
  the server's upcoming scheduled events, to import into a personal calendar.
- **Temporary voice channels** — opt in with `/channels voice: <category>` and
  each scheduled event gets a "🔊 <title>" voice channel around its reminder
  window, cleaned up when the event is done/cancelled (or a few hours after it
  starts). Needs Manage Channels. First step of the Phase 2 *Legion scheduling*
  work.
- **Configurable Kisk admin role** — `/admin-role` lets a server appoint a role
  that Kisk treats as an admin (and therefore moderator), so trusted members get
  admin powers without Discord's Manage Server. Setting it still requires Manage
  Server. Button actions honour it immediately.
- **Edit a posted event** — an **Edit** button (creator or moderator) changes an
  event's title, time or description from a prefilled form. Rescheduling
  re-arms the reminder and the "are you coming?" prompt against the new time and
  pings the party; clearing the time drops the schedule. ([#21])
- **Admin queue reordering** — a **Manage queue** button (admins) opens a
  private panel to move sign-ups up or down the queue and promote waitlisted
  players. Per-role slots are still respected and anyone pushed into the party
  is pinged. ([#20])
- **Open-seat visibility** — while a standard event is live and not yet full,
  the embed shows its empty seats per role and a "Needs: 1 Tank, 2 DPS" summary.
  ([#22])
- **`/redeploy`** — an admin command that re-renders every open event with the
  latest buttons and embed and refreshes the panel. **`/panel`** now edits its
  existing message in place instead of posting a duplicate. ([#23])

### Fixed

- Embed fields and descriptions are now trimmed to Discord's limits, so a long
  waitlist (or a big siege / RSVP / availability board) no longer makes the API
  reject the update and freeze the message. ([#35])
- Cancelled or deleted events no longer fire their last-minute reminder or RSVP
  prompt. ([#18], [#19])

[#18]: https://github.com/NaxosOne/aion2-group-bot/issues/18
[#19]: https://github.com/NaxosOne/aion2-group-bot/pull/19
[#20]: https://github.com/NaxosOne/aion2-group-bot/pull/20
[#21]: https://github.com/NaxosOne/aion2-group-bot/pull/21
[#22]: https://github.com/NaxosOne/aion2-group-bot/pull/22
[#23]: https://github.com/NaxosOne/aion2-group-bot/pull/23
[#35]: https://github.com/NaxosOne/aion2-group-bot/issues/35
[#40]: https://github.com/NaxosOne/aion2-group-bot/issues/40
[#43]: https://github.com/NaxosOne/aion2-group-bot/pull/43
[#46]: https://github.com/NaxosOne/aion2-group-bot/pull/46
[#54]: https://github.com/NaxosOne/aion2-group-bot/pull/54
[#55]: https://github.com/NaxosOne/aion2-group-bot/pull/55
[#56]: https://github.com/NaxosOne/aion2-group-bot/pull/56
[#57]: https://github.com/NaxosOne/aion2-group-bot/pull/57
[#58]: https://github.com/NaxosOne/aion2-group-bot/pull/58
[#59]: https://github.com/NaxosOne/aion2-group-bot/pull/59
[#60]: https://github.com/NaxosOne/aion2-group-bot/pull/60
[#62]: https://github.com/NaxosOne/aion2-group-bot/pull/62

[Unreleased]: https://github.com/NaxosOne/aion2-group-bot/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/NaxosOne/aion2-group-bot/compare/v0.5.2...v0.6.0
[0.5.2]: https://github.com/NaxosOne/aion2-group-bot/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/NaxosOne/aion2-group-bot/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/NaxosOne/aion2-group-bot/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/NaxosOne/aion2-group-bot/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/NaxosOne/aion2-group-bot/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/NaxosOne/aion2-group-bot/releases/tag/v0.3.0
