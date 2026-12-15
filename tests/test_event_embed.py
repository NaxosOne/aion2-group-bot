"""How the party list names each member's character. Run: pytest"""

from bot import config
from bot.embeds import ROLE_EMOJI, build_event_embed, build_rsvp_embed
from bot.logic import COMPO_OPEN, COMPO_STANDARD

EVENT = {
    "message_id": 1,
    "channel_id": 2,
    "guild_id": 3,
    "creator_id": 4,
    "creator_name": "Naxos",
    "title": "Fire Temple",
    "activity": "Dungeon",
    "description": None,
    "compo": COMPO_STANDARD,
    "size": 5,
    "starts_at": None,
    "status": "open",
}


def signup(user_id, role, char_name=None, char_class=None):
    return {
        "user_id": user_id,
        "role": role,
        "display_name": f"m{user_id}",
        "joined_at": float(user_id),
        "char_name": char_name,
        "char_class": char_class,
    }


def party_text(embed) -> str:
    return "\n".join(field.value for field in embed.fields)


def test_the_header_is_the_time_and_the_officers_note_only():
    event = {
        **EVENT,
        "starts_at": 1_800_000_000,
        "description": "Please do #character-register first\nBring pots",
    }
    embed = build_event_embed(event, [signup(10, "tank")])
    assert embed.description == (
        "🕘 **<t:1800000000:F>** · <t:1800000000:R>\n"
        "📌 Please do #character-register first\n"
        "Bring pots"
    )
    # The buttons already show the open seats, and the title's emoji the type.
    assert "Still looking for" not in embed.description
    assert "Dungeon" not in embed.description


def test_the_note_label_keeps_the_officers_own_formatting():
    def note(text):
        event = {**EVENT, "description": text}
        return build_event_embed(event, []).description

    assert note("# Please do #character-register first\n- Chanters: Support") == (
        "# 📌 Please do #character-register first\n- Chanters: Support"
    )
    assert note("- Gladiators tank first") == "📌\n- Gladiators tank first"


def test_an_event_with_no_time_and_no_note_has_no_header_text():
    assert build_event_embed(EVENT, []).description is None


def test_the_columns_are_headed_by_their_buttons_colours():
    embed = build_event_embed(EVENT, [signup(10, "tank")])
    assert [f.name for f in embed.fields[:3]] == [
        "🟦 TANK · 1/1",
        "🟩 HEAL · 0/1",
        "🟥 DPS · 0/3",
    ]
    assert all(f.inline for f in embed.fields[:3])


def test_the_footer_points_at_the_buttons_below():
    embed = build_event_embed(EVENT, [])
    assert embed.footer.text == "Tap your role below 👇"  # no "Created by"
    done = build_event_embed({**EVENT, "status": "done"}, [])
    assert done.footer.text == "All done 🎉"
    cancelled = build_event_embed({**EVENT, "status": "cancelled"}, [])
    assert cancelled.footer.text is None


def test_open_seats_are_shown_in_role_fields():
    embed = build_event_embed(EVENT, [signup(10, "tank")])
    assert "♡ *open*" in party_text(embed)


def test_a_full_standard_party_shows_no_open_seats():
    full = [
        signup(1, "tank"),
        signup(2, "heal"),
        signup(3, "dps"),
        signup(4, "dps"),
        signup(5, "dps"),
    ]
    embed = build_event_embed(EVENT, full)
    assert "open" not in party_text(embed)


def test_a_big_waitlist_stays_within_the_discord_field_limit():
    event = {**EVENT, "compo": COMPO_OPEN, "size": 1}
    signups = [signup(i, "dps") for i in range(1, 200)]  # 1 in party, rest waiting
    embed = build_event_embed(event, signups)
    for field in embed.fields:
        assert len(field.value) <= 1024


def test_maxed_out_siege_embed_stays_within_the_total_limit():
    event = {**EVENT, "compo": COMPO_OPEN, "size": 200, "groups": 8}
    signups = [
        signup(i, "dps", char_name="Verylongcharactername", char_class="Sorcerer")
        for i in range(1, 400)  # 200 in party (8×25), the rest waitlisted
    ]
    embed = build_event_embed(event, signups)
    total = len(embed.title or "") + len(embed.description or "")
    total += sum(len(f.name) + len(f.value) for f in embed.fields)
    assert total <= 6000


def test_multi_group_event_renders_one_field_per_group():
    event = {**EVENT, "compo": COMPO_OPEN, "size": 6, "groups": 3}
    signups = [signup(i, "dps") for i in range(1, 6)]  # 5 of 6 seats
    embed = build_event_embed(event, signups)
    names = [f.name for f in embed.fields]
    assert sum("Group" in n for n in names) == 3
    # 2 per group: group 1 = m1,m2 ; group 3 empty.
    assert "(2/2)" in names[0]
    text = party_text(embed)
    assert "**m1**" in text and "**m5**" in text
    assert "<@" not in text


def test_the_in_game_name_is_shown_when_it_differs():
    embed = build_event_embed(EVENT, [signup(10, "tank", "Kratos", "Templar")])
    assert "**m10** · Kratos" in party_text(embed)


def test_the_in_game_name_is_left_out_when_it_matches_the_discord_name():
    embed = build_event_embed(EVENT, [signup(10, "tank", "M10", "Templar")])
    assert "· M10" not in party_text(embed)


def test_a_class_without_a_server_icon_is_written_out():
    # Seia: the Aion 2 icons, or else the class in words; never a pictograph.
    embed = build_event_embed(EVENT, [signup(10, "tank", "Kratos", "Templar")])
    line = next(x for x in party_text(embed).split("\n") if "m10" in x)
    assert line == "**m10** · Kratos · *Templar*"
    assert config.CLASS_EMOJI["Templar"] not in line


def test_falls_back_to_the_main_class_when_no_character_was_picked():
    embed = build_event_embed(EVENT, [signup(10, "tank")], {10: "Templar"})
    assert "**m10** · *Templar*" in party_text(embed)


def test_a_member_without_a_profile_is_listed_plainly():
    embed = build_event_embed(EVENT, [signup(10, "tank")])
    line = next(x for x in party_text(embed).split("\n") if "m10" in x)
    assert line == "**m10**"


def test_rows_missing_the_column_do_not_break_the_embed():
    # sqlite3.Row raises IndexError rather than KeyError on an unknown column.
    legacy = {"user_id": 10, "role": "tank", "joined_at": 1.0}
    embed = build_event_embed(EVENT, [legacy], {10: "Cleric"})
    assert "*Cleric*" in party_text(embed)


def test_open_party_lines_lead_with_the_role_icon():
    event = {**EVENT, "compo": COMPO_OPEN}
    embed = build_event_embed(event, [signup(10, "dps", "Loki", "Assassin")])
    line = next(x for x in party_text(embed).split("\n") if "m10" in x)
    assert line == f"{ROLE_EMOJI['dps']} **m10** · Loki · *Assassin*"


def test_waiting_players_sit_under_their_own_role_numbered_in_line():
    full = [signup(i, "tank", f"C{i}", "Templar") for i in range(1, 4)]
    embed = build_event_embed(EVENT, full)
    assert embed.fields[0].value == (
        "**m1** · C1 · *Templar*\n"
        "⏳ 1. **m2** · C2 · *Templar*\n"
        "⏳ 2. **m3** · C3 · *Templar*"
    )
    # No separate waitlist section on an event with role columns.
    assert len(embed.fields) == 3


def test_an_open_party_still_lists_its_waitlist_on_one_line():
    event = {**EVENT, "compo": COMPO_OPEN, "size": 1}
    embed = build_event_embed(event, [signup(1, "dps"), signup(2, "tank")])
    assert embed.fields[-1].value == "⏳ **Waitlist (1)** · 1. **m2**"


def test_the_post_has_no_author_line_above_the_title():
    assert build_event_embed(EVENT, []).author.name is None


def test_field_names_follow_the_language():
    event = {**EVENT, "compo": COMPO_OPEN, "size": 1}
    embed = build_event_embed(event, [signup(1, "dps"), signup(2, "dps")], lang="fr")
    text = [f.name + f.value for f in embed.fields]
    assert any("Liste d'attente" in t for t in text)


def test_cancelled_prefix_is_translated():
    cancelled = {**EVENT, "status": "cancelled"}
    embed = build_event_embed(cancelled, [], lang="fr")
    assert "[ANNULÉ]" in embed.title


def test_rsvp_embed_defaults_to_english():
    event = {"activity": "Dungeon", "title": "Fire Temple", "starts_at": None}
    embed = build_rsvp_embed(event, [], [], [])
    assert "Are you coming?" in embed.title
    assert any("Coming (0)" in f.name for f in embed.fields)


def test_rsvp_embed_follows_language():
    event = {"activity": "Dungeon", "title": "Fire Temple", "starts_at": None}
    embed = build_rsvp_embed(event, [], [], [], lang="fr")
    assert "Tu viens ?" in embed.title
    assert any("Présents (0)" in f.name for f in embed.fields)
    assert any("Sans réponse (0)" in f.name for f in embed.fields)


def test_rsvp_embed_shows_the_deadline_and_who_is_ready_on_the_waitlist():
    event = {"activity": "Dungeon", "title": "Fire Temple", "starts_at": 5000}
    party = [{"user_id": 1}, {"user_id": 2}]
    waitlist = [{"user_id": 3}, {"user_id": 4}]
    rsvps = [
        {"user_id": 1, "status": "yes"},
        {"user_id": 4, "status": "yes"},
        {"user_id": 9, "status": "no"},  # declined, so no longer signed up
    ]
    embed = build_rsvp_embed(event, party, waitlist, rsvps, deadline=4100)
    assert "<t:4100:t>" in embed.description
    fields = {f.name: f.value for f in embed.fields}
    assert fields["✅ Coming (1)"] == "• <@1>"
    assert fields["❌ Can't make it (1)"] == "• <@9>"
    assert fields["⏳ No reply (1)"] == "• <@2>"
    assert fields["🪑 Waitlist ready (1 of 2)"] == "• <@4>"


def test_rsvp_embed_has_no_waitlist_field_or_deadline_without_them():
    event = {"activity": "Dungeon", "title": "Fire Temple", "starts_at": 5000}
    embed = build_rsvp_embed(event, [{"user_id": 1}], [], [])
    assert "<t:" not in embed.description.split("\n", 1)[1]
    assert len(embed.fields) == 3


def test_roster_uses_live_guild_nickname_and_escapes_markdown():
    from types import SimpleNamespace

    guild = SimpleNamespace(
        emojis=[],
        get_member=lambda uid: (
            SimpleNamespace(display_name="_Boggz*_") if uid == 10 else None
        ),
    )
    embed = build_event_embed(
        EVENT, [signup(10, "dps", "Boggz", "Assassin")], guild=guild
    )
    text = party_text(embed)
    assert r"**\_Boggz\*\_** · Boggz" in text
    assert "<@10>" not in text
