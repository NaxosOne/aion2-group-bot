"""The sign-up / RSVP view strings resolve from the catalog in both languages.

views.py itself is Discord-coupled (buttons, interactions), so behavioural
verification lives in CI + manual smoke. What we *can* test purely is that every
key views.py now feeds to i18n.t() exists in both catalogs and formats with the
exact params the handlers pass, so a renamed or half-translated key fails here
rather than degrading to a raw key in front of players.
"""

import pytest

from bot import i18n

# key -> the params views.py passes at its call site
VIEW_KEYS = {
    "signup.char_gone": {},
    "signup.bringing": {"name": "Aria", "title": "Raid"},
    "signup.already_role": {"emoji": "🛡️", "label": "Tank"},
    "signup.pick_switch": {"emoji": "🛡️", "label": "Tank"},
    "signup.pick_join": {"emoji": "🛡️", "label": "Tank"},
    "signup.pick_placeholder": {},
    "signup.with_character": {"name": "Aria"},
    "signup.joined": {"emoji": "🛡️", "label": "Tank", "who": " with **Aria**"},
    "signup.waitlisted": {"position": 2, "emoji": "🛡️", "label": "Tank", "who": ""},
    "signup.left": {},
    "signup.not_signed_up": {},
    "signup.only_creator_close": {},
    "signup.only_creator_cancel": {},
    "signup.completed": {"title": "Raid"},
    "signup.cancelled": {"title": "Raid", "who": "<@1>"},
    "signup.promoted": {"mentions": "<@1>", "title": "Raid"},
    "signup.only_admin_manage": {},
    "signup.manage_empty": {},
    "signup.manage_intro": {},
    "signup.queue_placeholder": {},
    "signup.removed": {"name": "Wiz"},
    "signup.role_pick": {"name": "Wiz"},
    "signup.role_set": {"name": "Wiz", "emoji": "🛡️", "label": "Tank"},
    "signup.role_changed_party": {
        "mention": "<@1>",
        "emoji": "🛡️",
        "label": "Tank",
        "title": "Raid",
    },
    "signup.role_changed_waitlist": {
        "mention": "<@1>",
        "emoji": "🛡️",
        "label": "Tank",
        "title": "Raid",
        "position": 2,
    },
    "signup.role_bumped": {"mentions": "<@1>", "title": "Raid"},
    "signup.role_bumped_note": {"names": "**Wiz**"},
    "signup.queue_more": {"n": 3},
    "signup.queue_legend": {},
    "signup.chart_seated": {"n": 3, "size": 5},
    "signup.chart_more": {"n": 3},
    "signup.chart_legend": {},
    "signup.button_retired": {},
    "signup.in_party": {},
    "signup.waitlisted_tag": {},
    "signup.tap_to_join": {},
    "signup.btn_role_open": {"label": "Support", "n": 3},
    "signup.btn_role_waitlist": {"label": "Tank"},
    "signup.more_runs": {"links": "[Ludra](https://discord.com/channels/1/2/3)"},
    "signup.other_run_open": {"n": 3},
    "signup.other_run_full": {},
    "signup.staff_only": {},
    "signup.staff_title": {"title": "Ludra"},
    "signup.pick_switch_hint": {},
    "signup.quick_class_prompt": {},
    "signup.quick_class_saved": {"char_class": "Cleric"},
    "signup.btn_set_ign": {},
    "signup.ign_modal_title": {},
    "signup.ign_field_label": {},
    "signup.ign_saved": {"name": "Gwen"},
    "signup.ign_duplicate": {"name": "Gwen"},
    "signup.overlap_heads_up": {
        "activity": "Raid",
        "runs": "[**Ludra Fri**](https://discord.com/channels/1/2/3)",
    },
    "signup.btn_leave_other_runs": {"activity": "Raid"},
    "signup.left_other_runs": {"runs": "**Ludra Fri**"},
    "signup.left_other_runs_none": {},
    "signup.single_signup_blocked": {
        "activity": "Raid",
        "runs": "[**Ludra Fri**](https://discord.com/channels/1/2/3)",
    },
    "signup.btn_switch_run": {},
    "signup.complete_overlap_note": {
        "count": 3,
        "activity": "Raid",
        "runs": "[**Ludra Sat**](https://discord.com/channels/1/2/4)",
    },
    "signup.btn_clear_other_runs": {"activity": "Raid"},
    "signup.cleared_other_runs": {"count": 3, "runs": "**Ludra Sat** (3)"},
    "signup.cleared_other_runs_none": {},
    "signup.only_creator_edit": {},
    "signup.edit_modal_title": {},
    "signup.edit_field_title": {},
    "signup.edit_field_when": {},
    "signup.edit_field_when_ph": {},
    "signup.edit_field_description": {},
    "signup.edited": {},
    "signup.edit_gone": {},
    "signup.edit_when_cleared": {},
    "signup.rescheduled": {"title": "Raid", "when": "<t:1:F>", "mentions": "<@1>"},
    "signup.event_gone": {},
    "signup.event_done": {},
    "signup.event_cancelled": {},
    "rsvp.inactive": {},
    "rsvp.sign_up_first": {},
}


@pytest.mark.parametrize("lang", ["en", "fr"])
@pytest.mark.parametrize("key,params", list(VIEW_KEYS.items()))
def test_view_key_resolves_and_formats(key, params, lang):
    out = i18n.t(key, lang, **params)
    # A missing key degrades to the raw key; a formatting failure leaves the
    # {placeholder} markers in place. Neither may happen for a real handler.
    assert out != key
    assert "{" not in out


def test_who_composition_joined_reads_naturally():
    who = i18n.t("signup.with_character", "en", name="Aria")
    msg = i18n.t("signup.joined", "en", emoji="🛡️", label="Tank", who=who)
    assert "with **Aria**" in msg
    assert "Tank" in msg


def test_who_empty_when_no_character():
    msg = i18n.t("signup.joined", "fr", emoji="🛡️", label="Tank", who="")
    assert "Tank" in msg
    assert "None" not in msg
