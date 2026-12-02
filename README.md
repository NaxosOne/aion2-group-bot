<p align="center">
  <img src="assets/banner.png" alt="Kisk — your legion's rally point" width="720">
</p>

<h1 align="center">Kisk</h1>

<p align="center">
  <strong>Your Aion 2 legion's rally point.</strong>
</p>

<p align="center">
  Organise groups, coordinate your legion, and be ready for the fight.
</p>

<p align="center">
  🇫🇷 <a href="README.fr.md">Version française</a>
</p>

---

## 🎯 What is Kisk?

**Kisk** is a Discord bot built to make organising an Aion 2 legion simple.

Create a group, pick a time, choose your role, and let Kisk handle the rest.

Whether you're organising a dungeon, raid, battleground, PvP run, rift, or abyss farming, Kisk gives your legion one place to coordinate:

* 👥 Who is coming?
* 🛡️ Which roles are still needed?
* 📅 When are we playing?
* ⏰ Who needs a reminder?
* 🪑 Who is waiting for a spot?
* 🏖️ Who is away?
* 📊 Who is available this week?

Like the in-game kisk, it's the **rally point you drop before the fight.**

> **Kisk starts with party organisation and aims to become the coordination layer for Aion 2 communities.**

---

## ✨ Features

### 🎯 Group & Event Management

* **`/event`** creates a group call with:

  * title
  * activity type
  * party composition
  * schedule
  * description
* Activity types are each server's own list (see below). A new server starts
  with Krao Cave Hard, Draupnir Hard, Uruguru Hard, Vakron Hard, Shattered
  Arkanis Stage 4, Dues Research Stage 4 and a staff-only Raid.

### 🗂️ Your own event types

Admins (Manage Server, or the role set with `/admin-role`) edit the list used by
the panel's dropdown and `/event`'s type, straight from Discord:

```text
/eventtypes list
/eventtypes add name: Fire Temple Hard ping: @FireTemple
/eventtypes add name: Raid staff_only: True
/eventtypes remove name: Vakron Hard
```

* **`ping`**: the role mentioned when a group of that type is created. The
  role must be mentionable, or Kisk needs the *Mention @everyone, @here, and
  All Roles* permission.
* **`staff_only`**: only moderators see and can create that type.
* **`emoji`**: a normal emoji or a server emoji, shown in the menu and on the
  event.
* Running `add` with an existing name edits it; `remove_ping: True` stops its
  ping. Discord menus hold up to 25 types.

### 👥 Party compositions

Four built-in setups are available:

**Party of 5**

`1 Tank / 1 Heal / 3 DPS`

Classic dungeon composition.

**Party of 10**

`2 Tanks / 2 Heals / 6 DPS`

Designed for larger group content such as raids and battlegrounds.

**Party of 10 — support**

`2 Tanks / 4 Support / 4 DPS`

A support-heavy ten. On these events the Heal button and seats read **Support**, and clerics and chanters both sign up there.

On these role-based setups a registered character can only take a seat its class fits: Templar is a tank; Cleric and Chanter are heal / support; Gladiator, Assassin, Ranger, Sorcerer and Spiritmaster are DPS. Members who have not registered a character are not checked. The check is a switch on each event type and is **off for raids**: there any class can sign up for any role (`/eventtypes add name:Raid class_check:False`, or `True` to turn it back on).

**Open**

First come, first served.

Choose between **2 and 25 slots**, with no role restrictions. Perfect for abyss farming and other activities where composition is flexible.

**Sieges (multiple groups)**

Add `groups:` to an **Open** event to split one roster across several groups —
`/event … comp: Open size: 10 groups: 3` opens **3 groups of 10**. Sign-ups fill
the groups in order and the party list shows **Group 1 / 2 / 3**; the total is
`size × groups`, with the usual waitlist beyond that.

### 🖱️ One-click sign-up

Players join directly from the event message.

Pick your role:

> 🛡️ Tank · 💚 Heal · 🗡️ DPS

The party updates immediately.

Players can:

* switch roles
* leave the event
* rejoin
* see the current composition

**Which character are you bringing?** Players who registered more than one
character get a private dropdown after picking their role, listing their
characters with their class icons. The party then shows the character by name,
led by its class icon, so the composition reads as a column of classes:

```text
🛡️ Tank (1/1)
• @Naxos — 🛡️ Kratos (Templar)

💚 Heal (1/1)
• @Ael — ✨ Nami (Cleric)

🗡️ DPS (3/3)
• @Kyo — 🗡️ Loki (Assassin)
• @Ryu — 🏹 Zed (Ranger)
• @Mia — 🔥 Ashe (Sorcerer)
```

Clicking the same role again swaps character without losing your place in the
queue. Players with a single character (or none) are signed up straight away,
exactly as before.

**Open seats are visible at a glance.** While a standard party still has room,
each role field shows its empty seats as faded `◦ open` lines, and a short
**Needs: 1 Tank, 2 DPS** summary sits under the header — so players can see
what the group is missing and fill the right role.

### 🪑 Smart waitlist

When an event is full, additional players are automatically placed on the waitlist.

When a spot opens:

1. Kisk finds the first compatible player.
2. Promotes them automatically.
3. Pings them in Discord.

No manual reshuffling required.

**Admins can manage the queue.** A **Manage queue** button on each event
(admins only — Manage Server) opens a private panel listing every sign-up in
order, marked ✅ *in the party* or ⏳ *waitlisted*. Pick a player and move them
up or down, or **remove** them from the event; the party is recomputed live
(per-role slots still respected) and anyone pushed into the party is pinged,
exactly like an automatic promotion.

### ⏰ Smart schedules

Kisk understands natural time expressions such as:

```text
21:00
9pm
tomorrow 20:30
30/08 21:00
demain 21h
```

Event times are displayed using **Discord's timezone-aware timestamps**, so every player sees the correct local time.

### 🔔 One ping before the start

The party is pinged once ahead of a scheduled event: the **"are you coming?"**
prompt below. There is no second reminder message after it.

### 🙋 RSVP — "are you coming?"

An hour before a scheduled event (configurable via `RSVP_MINUTES`), Kisk posts a
short **"are you coming?"** prompt that pings the party and, on a second line,
the waitlist, with two buttons — **I'm coming ✅** and **Can't make it ❌**. The
prompt updates live with who has confirmed, who can't make it, who hasn't
replied, and who on the waitlist is ready to step in.

Seats then fill themselves:

- **Can't make it** gives the seat up at once, like Leave. The next player on
  the waitlist moves up and is pinged, with a reminder to confirm the seat.
  The member who declined gets a private note saying how to sign up again.
- **No reply by the deadline** (15 minutes before the start, configurable via
  `RSVP_DEADLINE_MINUTES`; `0` turns this off): the seat goes to a waitlisted
  player who tapped **I'm coming**. In a standard party it has to be the same
  role, so a tank is only replaced by a tank. The two trade places, so the
  player who lost the seat keeps a spot on the waitlist. A seat is never taken
  from a silent player to give it to another silent one, and nothing moves
  once the event has started.

The prompt shows the deadline in each member's own time. A check-in posted
late still leaves ten minutes to answer. Signing up after the check-in went
out counts as "I'm coming", since that member was never asked, and the prompt
redraws whenever someone joins, leaves or is moved on the event post.

Moderators can also trigger it on the spot with `/rsvp event: <message link or
ID>` — handy to ask right away instead of waiting for the automatic window.

Point RSVPs at their own channel with `/channels rsvp: #rsvp` so they don't
clutter the events channel; otherwise they land in the event's own channel.

### 📅 Event overview

Use:

```text
/events
```

to see upcoming activities with clickable links to their Discord messages.

### ✏️ Editing

The event creator or a moderator can edit a posted event with the **Edit**
button: change the **title**, the **time** or the **description** in a quick
form (type, composition and size stay fixed). Rescheduling re-arms the
"are you coming?" prompt against the new time and pings the party;
clearing the time field drops the schedule.

### 🎨 Look & feel

Embeds carry a consistent **Kawaii Kisk ♡** author line and take their colour
from one pastel palette (`bot/theme.py`; change the look there), the `/panel`
shows the Kisk banner (`assets/banner.svg`, pink like `assets/avatar.svg`), and each event gets a banner matching its **type** (Dungeon, Raid, PvP,
Rift, Abyss, Battleground). The artwork is served by URL from `ASSET_BASE_URL`
(the repo's public assets by default). The banners' source is
`assets/banners/*.svg`; render them to PNG once with:

```bash
pip install cairosvg
python scripts/render_banners.py
```

Until the PNGs are generated and publicly reachable, embeds simply render
without the artwork.

### 🔁 Recurring events

Moderators can make an event repeat every week. Add `repeat: Weekly` to `/event`
(a time is required):

```text
/event title: Legion Raid type: Raid comp: Party of 10 when: tuesday 21:00 repeat: Weekly
```

Kisk posts each week's event **a day ahead** so players have time to sign up.
Manage them with:

```text
/recurring list          → the server's recurring events, with their ids
/recurring stop id: 3    → stop one (moderators)
```

### ❌ Cancellation

The event creator or a moderator can cancel an event.

Everyone who signed up is notified automatically.

### 👤 Player profiles

Players can register their characters with:

```text
/profile set name: Kratos class: Templar role: Tank
```

Each player can register **up to 10 characters** — a main and as many alts as
they actually play. Every character has a name, a class and a preferred role.

The first character registered becomes the **main**: it is the one shown by
default in party lists and on the roster. To change it:

```text
/profile main character: Loki
```

Re-running `/profile set` with a name that already exists updates that
character instead of creating a twin, so fixing a class or a role is one
command.

Use:

```text
/profile show [member]
/roster
```

to browse player information. `/roster` lists one line per member, ordered by
role — tanks, then heals, then DPS — and within a role by class, then by
character name.

To remove a character, or a whole profile:

```text
/profile delete character: Loki      → that one character
/profile delete                      → every character
```

Moderators can target another member with `member:`. Kisk also **cleans up
automatically** when someone leaves the server — all of their characters,
sign-ups, absences and availability marks are removed.

That cleanup runs the moment someone leaves, which only works while the bot is
online. A daily sweep, also run at startup, catches anyone who left during a
restart. It never trusts an empty member cache: a profile is only dropped once
Discord confirms the member is gone.

### 🏖️ Absences

Tell the legion when you're away:

```text
/away start: 30/08 until: 05/09 reason: holidays
```

Check who is currently away:

```text
/absences
```

Return early with:

```text
/back
```

### 📣 Announcements

Moderators can use:

```text
/announce
```

to create formatted announcements directly from Discord.

Optional role pings are supported.

### 📊 Polls

Create interactive polls with:

```text
/vote
```

Up to five options are supported.

Polls provide:

* Discord buttons
* live results
* controlled closing
* author/moderator management

### 📆 Weekly availability

Post a Monday → Sunday availability board:

```text
/availability post
```

Players tick the days they can play (and a **Clear mine** button wipes their
week in one click). The board shows a **Most available: Saturday (8), Friday
(6)** summary at the top, so organisers can pick a day at a glance.

Moderators can configure automatic weekly reposting:

```text
/availability weekly
```

This gives organisers a quick overview of when the legion is most active.

### 🔎 Looking for group (LFG)

Players who want to play but don't have a group can add themselves to the
server's **LFG pool**: an activity, a role, and an auto-expiry (default 3h).

```text
/lfg looking type: Dungeon role: Tank note: need 1 for hardmode
```

`/lfg stop` removes you (one activity, or all). Entries expire on their own, so
the pool never fills up with stale "looking" states.

Moderators post a persistent **LFG board** — one per server, like `/panel` —
that shows the live pool grouped by activity:

```text
/lfg board
```

The board carries **🔎 I'm looking** and **🛑 Stop looking** buttons, so members
join or leave the pool without a command.

**Available now.** For a lighter, activity-agnostic signal, a member can mark
themselves **✋ available right now** (default 2h) — with the board's **I'm
around now** button or `/lfg available on`. The board shows an **Available now**
section at the top, so organisers see at a glance who's around to play anything.

### 📊 Legion dashboard

For a single at-a-glance view, moderators post a **dashboard** — one per server —
that **refreshes itself** (every couple of minutes):

```text
/dashboard
```

It gathers, in one embed: **upcoming events** with fill and the roles still short,
the **LFG pool** and **available now** counts, current **absences**, active
**recurring series**, and **roster health** (members and the tank/heal/DPS split
among mains). No command to re-run — pin it and it stays current.

### ⏱️ Boss timers

`/timers post` (admins) puts a live **boss timers** board in a channel:

* **Field bosses** (Gartua, Lagta, Dartan, Kashapa) respawn a set time after
  each kill, which only players see. Anyone taps a boss's button under the
  board and types the countdown from the in-game Field Boss list (`5:42`), or
  leaves it empty when the boss was just killed. The board shows who set it.
  Once that spawn passes, the timer restarts on its own as an estimate (marked
  `≈`), assuming the boss died as it spawned; a new report replaces the guess.
  After two unreported respawns the timer goes back to "not set".
* **Abyss bosses** and the **Spacetime Rift** follow the game server's clock,
  so Kisk works their times out on its own.

Every time is a Discord timestamp, so each member reads it in their own
timezone.

**Pings.** `/timers role timer: role:` attaches a role to a timer. Kisk pings
it 5 minutes before the spawn and deletes the ping about 5 minutes later, so
the channel stays clean.

**Settings** (admins):

* `/timers settings timezone: ping_minutes:` sets the game server's clock
  (default `America/Los_Angeles`) and the ping lead time; with no option it
  shows the current setup.
* `/timers respawn boss: hours:` changes a field boss's respawn time.
* `/timers clear boss:` wipes one field boss's timer, or all of them (after a
  maintenance, say).
* `/timers schedule timer: days: times:` changes a clock timer, e.g.
  `mon,thu,sat` and `21:30`, or `daily` and `01:00/3h`.

### ✅ Event completion

When the run is finished, press:

**Complete event ✅**

Kisk deletes the event announcement (with its RSVP prompt and voice channel).

### 🧵 Discussion threads

Every event automatically gets its **own discussion thread** attached to its
message, so the party can coordinate without flooding the channel. It works for
both `/event` and the panel. If the bot lacks the **Create Public Threads**
permission, Kisk simply skips it — the event is still created.

### 🔊 Temporary voice channels

Point Kisk at a category once and every **scheduled** event gets its own
temporary voice channel:

```text
/channels voice: <category>
```

The channel (**🔊 <event title>**) is created shortly before
the event so the party can gather early, and removed when the event is marked
**complete** or **cancelled** — with a safety cleanup a few hours after the start in
case nobody presses Done. It needs the **Manage Channels** permission; without a
configured category the feature stays off.

### 🎛️ No-command panel

Moderators can use:

```text
/panel
```

to post a pinned message whose buttons walk members through creating an event
or reporting an absence **without typing a single command**.

Creating an event takes two steps: the button opens a private message with two
dropdowns — **event type** (the server's list, see `/eventtypes`) and
**party setup** (party of 5, party of 10, or an open party of 5, 10
or 25) — then **Continue** opens a short form for the title, the time and the
description. Nothing to spell, nothing to invent: the only free-text type is
the optional name you can give to an **Other** event, if the server has one.

Pair it with `/channels` to keep the panel in its own channel while its results
land elsewhere:

```text
/channels events: #events absences: #absences
```

### 🛡️ Recruitment

Turn newcomers into members without leaving Discord. Point Kisk at an
officers-only review channel once:

```text
/recruit channel action: Enable in this channel
```

From then on, whenever someone joins, Kisk DMs them an **Apply** button (falling
back to the welcome channel if their DMs are closed). For a standing entry point
anyone can use at any time — members who joined earlier, or missed the DM — post
a permanent recruitment desk in a channel:

```text
/recruit post
```

Either way, the **Apply** button opens a dropdown-based
form — **class** and **role** (with Aion 2 icons), then character name, level/CP,
PvP·PvE experience, availability and motivation. On submit Kisk:

* opens a **private channel for that candidate** (candidate + officers) to chat, and
* posts a **review card** in the officers' channel with **✅ Accept** / **❌ Reject**.

**Accept** grants your validated-member role — which triggers the profile
onboarding below — then deletes the candidate channel and stamps the card
"accepted". **Reject** asks for an optional reason (DMed to the candidate) and
does the same. If a candidate leaves the server first, their card, channel and
data are removed automatically.

> Accept needs your member role set with `/onboard role` (below), and Kisk needs
> the **Manage Channels** permission to open and delete candidate channels. The
> whole candidate-facing flow is shown in the server's language.

### 👋 Welcoming newcomers

Moderators can use:

```text
/welcome
```

to introduce new members and explain how to use Kisk. The welcome board follows
access: if joining grants channels right away it's posted (and the member
tagged) on join; if access is gated behind a validated-member role or the
recruitment flow, it waits until the member is validated — the moment they can
actually see the channel — so newcomers who still have to apply get the **Apply**
invite first instead of being tagged in a channel they can't read.

### 🧭 Profile onboarding

Point Kisk at your "validated member" role once:

```text
/onboard role: @Member
```

From then on, whenever a member receives that role, Kisk DMs them a button that
opens a guided, dropdown-based form to register their main character — **class**
(with Aion 2 class icons), **role** and name — and then to add as many other
characters as they like, all without typing a command. If their DMs are closed, Kisk falls back to the
welcome channel (or the server's system channel). The whole member-facing flow
is shown in the server's language (see `/language` below).

### 🌍 Server language

Kisk speaks **English** or **French**, chosen per server:

```text
/language choice: Français
```

Everything members see — event and RSVP embeds, buttons, onboarding DMs,
profiles, polls, the panel and error messages — then appears **only** in that
language. Choose **Auto** (the default) to follow the server's own Discord
language automatically. Only moderators (Manage Server) can change it.

The one exception is the Discord `/` command picker itself: Discord localises
command names and descriptions to each member's **own** Discord client language,
not the server setting — so that menu always stays readable for everyone.

### 🤖 Bot status

Kisk can display the next upcoming event in its Discord status:

```text
Playing 🏰 Fire Temple — tomorrow 21:00
```

The status always uses the Unicode icons, even on a server that configured
custom ones: Discord prints a bot's presence literally, so a custom emoji
would show there as its raw `<:dungeon:123…>` code.

### 💾 Persistence

Kisk stores its state in SQLite.

Events, sign-ups, profiles, absences and other persistent data survive bot restarts.

Buttons continue to work after the bot comes back online.

---

Where is Kisk headed? See the **[roadmap and vision](ROADMAP.md)**.

---

# 🚀 Quick start

## Requirements

* Python **3.11+**
* A Discord application and bot
* A Discord server where you have permission to install the bot

---

## 1. Create the Discord bot

Go to the [Discord Developer Portal](https://discord.com/developers/applications) and create a new application.

Name it:

```text
Kisk
```

You can use:

```text
assets/avatar.png
assets/banner.png
```

for the bot's branding.

### Create the bot

Open the **Bot** tab and reset/copy the bot token.

⚠️ **Never share your bot token.**

Anyone with the token can control your bot.

If the token is ever exposed, reset it immediately.

### Enable the required intent

Enable:

**SERVER MEMBERS INTENT**

This is required for Kisk's newcomer-welcoming functionality.

The other privileged intents are not required.

### Install the bot

In the **Installation** tab (or OAuth2 → URL Generator), enable:

**Scopes**

* `bot`
* `applications.commands`

**Permissions**

* Send Messages
* Embed Links
* Read Message History
* Create Public Threads *(for the per-event discussion thread; optional — Kisk works without it)*

Open the generated installation URL and invite Kisk to your server.

---

# 💻 2. Run Kisk locally

Clone the repository:

```bash
git clone https://github.com/NaxosOne/aion2-group-bot.git
cd aion2-group-bot
```

Create a virtual environment:

```bash
python -m venv .venv
```

Activate it:

### Linux / macOS

```bash
source .venv/bin/activate
```

### Windows

```powershell
.venv\Scripts\activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Create your environment file:

### Linux / macOS

```bash
cp .env.example .env
```

### Windows

```powershell
copy .env.example .env
```

Edit `.env` and configure:

```env
DISCORD_TOKEN=your_token_here
GUILD_ID=your_guild_id_here
```

`GUILD_ID` allows slash commands to appear on your development server immediately.

Start Kisk:

```bash
python -m bot.main
```

Once you see:

```text
Logged in as ...
```

Kisk is online.

Try:

```text
/event
```

🎉

---

# ☁️ 3. Host Kisk 24/7

A Discord bot needs to remain online continuously to respond to interactions and send scheduled reminders.

See **[DEPLOYMENT.md](DEPLOYMENT.md)** for production hosting options, including free or nearly-free solutions such as Oracle Cloud and Railway.

---

# 🎮 Usage

## Groups

```text
/event title: Fire Temple HM
       type: Dungeon
       comp: Party of 5
       when: tomorrow 21:00
       ping: @Aion2

/event title: Evening BG
       type: Battleground
       comp: Party of 10
       when: 9pm

/event title: Abyss farming
       type: Abyss
       comp: Open
       size: 8

/events
```

`ping` is optional: give it a role to notify the legion when the event is
posted. Pinging `@everyone` is reserved to moderators.

## Profiles

```text
/profile set name: Kratos class: Templar role: Tank [main: True]
/profile main character: Loki                        → change your default character

/profile show [member]
/profile delete [character] [member]                 → empty character = all of them
                                                       moderators can target a member
/roster
```

## Absences

```text
/away start: 30/08 until: 05/09 reason: holidays

/absences

/back
```

## Communication

```text
/announce [ping: @role]

/vote question: What tonight? option1: Dungeon option2: PvP option3: Nothing
```

## Availability

```text
/availability post

/availability weekly
```

## New members

```text
/welcome                      → greet newcomers in this channel (moderators)
/onboard role: @Member        → DM new members of that role to set up their profile
```

## Panel & channels

```text
/panel                                          → post the panel, or refresh the existing one
/channels events: #events absences: #absences rsvp: #rsvp   → where results are posted
/redeploy                                       → refresh the panel + open events (admins)
```

Re-running **`/panel`** edits the panel it already posted (no duplicate).
**`/redeploy`** (admins) re-renders every open event with the latest buttons and
embed and refreshes the panel — run it once after a bot update so already-posted
messages pick up new features. A panel first posted before this existed isn't
tracked yet: run `/panel` once to register it.

## Language

```text
/language choice: Français     → set the server language: Français / English / Auto (moderators)
```

## Roles & permissions

Kisk has two permission tiers, both based on Discord permissions by default:

- **Moderator** (Manage Messages) — close a poll, complete/cancel/edit an event.
- **Admin** (Manage Server) — reorder the queue, `/redeploy`, delete another
  member's profile.

You can also appoint a **Kisk admin role** so trusted members get admin (and
therefore moderator) powers without granting them Discord's Manage Server:

```text
/admin-role role: @Officers    → treat @Officers as Kisk admins (Manage Server only)
/admin-role clear: true        → remove the configured role
/admin-role                    → show the current one
```

Only a member with real Manage Server can set this, so the role can't widen its
own reach. The role takes effect immediately on **button** actions (Edit, Manage
queue, …). Slash commands like `/redeploy` stay hidden by Discord's own
permission gate; to expose them to the role, allow the command for it under
**Server Settings → Integrations** in Discord.

**Tip for a smooth server**: post `/panel` in a channel of its own and pin it,
then run `/channels events: #events absences: #absences` so the panel never
gets buried under its own results. Members who dislike typing commands just
click **Create an event** or **Report an absence** and fill in the pop-up form;
the event appears in the events channel and they get a link to it.

**Aion 2 class icons** come from the server itself: a server emoji named
exactly after the class (`:Gladiator:`, `:Templar:`, `:Assassin:`, `:Ranger:`,
`:Sorcerer:`, `:Spiritmaster:`, `:Cleric:`, `:Chanter:`) is used on event posts,
the character picker and the class buttons, with nothing to configure. A class
with no such emoji uses its `EMOJI_<CLASS>` value, or the built-in icon.

Role and event-type emojis can be replaced with your own — upload them as
custom emojis in the developer portal (**Emojis** tab), then set
`EMOJI_TANK`, `EMOJI_DUNGEON`, … in `.env`. A ready-made role
and event-type icon pack ships in [`assets/emoji/`](assets/emoji/README.md).
Custom emojis show up in embeds, buttons and messages. Two surfaces are plain
text to Discord and always fall back to the Unicode icons: slash-command
choice lists, and the bot's own status.

---

# 🏗️ Project structure

```text
assets/
  avatar.png
  banner.png
  emoji/               Role + event-type icon pack (PNG + SVG)
  ...

bot/
  main.py              Entry point: connection and command sync
  config.py            Environment/configuration
  db.py                SQLite persistence
  logic.py             Party and waitlist logic
  embeds.py            Discord announcement embeds
  views.py             Buttons and interactions
  actions.py           Event/absence logic shared by commands and forms
  errors.py            Always answer the user when something fails
  i18n.py              Per-server language resolution and string catalog

  cogs/
    groups.py           /event, /events, RSVP prompts and bot status
    profiles.py         /profile and /roster
    legion.py           /away, /absences, /back, /announce, /welcome
    polls.py            /vote and /availability
    panel.py            /panel: buttons opening fill-in forms
    onboarding.py       /onboard: DM new members to set up their profile
    settings.py         /language: choose the server's language

  locales/
    en.json             English strings (edit alongside fr.json)
    fr.json             French strings — same keys as en.json

  utils/
    time_parse.py       Natural-language time parsing
    onboarding.py       Pure onboarding helpers (role/profile checks)

tests/
  test_logic.py
  test_time_parse.py
  test_onboarding.py
```

### Architecture

Kisk tries to keep its core logic independent from Discord-specific code.

```text
                 Discord
                    │
                    ▼
             ┌─────────────┐
             │    Kisk     │
             └──────┬──────┘
                    │
          ┌─────────┼─────────┐
          ▼         ▼         ▼
       Commands    Views    Scheduler
          │         │         │
          └─────────┼─────────┘
                    ▼
               Core Logic
                    │
                    ▼
                  SQLite
```

Party composition, waitlists and time parsing are kept as testable logic rather than being tightly coupled to Discord interactions.

---

# 🧪 Testing

The core logic can be tested independently. Install the dev dependencies and
run the suite with pytest:

```bash
pip install -e ".[dev]"
pytest
```

When adding functionality, prefer adding tests for the underlying logic before wiring it into Discord.

Particular care should be taken with:

* timezones
* daylight-saving transitions
* waitlist promotion
* role switching
* duplicate sign-ups
* bot restarts
* scheduled reminders

---

# 🤝 Contributing

Kisk is a community project and contributions are welcome.

If you want to work on a larger feature, open an issue first so we can discuss the approach before implementing it.

Good areas to contribute include:

* 🐛 Bug fixes
* 🧪 Tests
* 📚 Documentation
* 🌍 Translations
* 🎨 Discord UX
* ⚙️ Core party logic
* 📅 Scheduling
* 👥 Legion management
* 🧠 Group formation

Before opening a PR:

1. Keep changes focused.
2. Add or update tests where appropriate.
3. Make sure existing functionality still works.
4. Update the documentation if behaviour changes.

---

# 🌍 Aion 2 classes

The class list is intentionally configurable, and lives in one place:

```text
bot/config.py       → CLASS_EMOJI
```

Each entry pairs a class with its default emoji, and drives the class menus,
the roster and the character picker at once.

**Fist Fighter** is already drawn (`assets/emoji/fistfighter.png`) and one
commented-out line away: uncomment it in `CLASS_EMOJI` the day the class
launches and it appears everywhere on its own.

`/profile set` offers exactly these classes and accepts nothing else, so a
typo can't slip into the roster. Characters registered under an older version,
when the field was free text, keep working — they simply show no class icon.
Re-running `/profile set` with the same character name puts them right.

---

# 📜 Philosophy

Kisk is built around a simple idea:

> **The bot should organise the boring stuff so players can focus on playing.**

That means:

* simple commands
* minimal configuration
* useful automation
* no unnecessary bureaucracy
* no giant management system forced on casual guilds

Kisk should help a legion coordinate without turning the game into a second job.

---

# 📄 License

See [LICENSE](LICENSE).
