"""Brand-neutral demo personas and seeded fixture catalog for E2E tests.

All seeded demo accounts share workspace ``Demo Team`` (id ``w1``), auth login
domain ``@demo.test``, and local password ``demo-local``. CRM profile rows in
``public.people`` store ``@example.com`` contact emails.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

WORKSPACE_ID = "w1"
WORKSPACE_NAME = "Demo Team"
DEMO_PASSWORD = "demo-local"


@dataclass(frozen=True)
class Persona:
    """Documented seeded demo account usable in both local and Supabase modes."""

    key: str
    person_id: str
    user_id: str
    name: str
    email: str
    password: str
    biz_class: str
    member_role: str
    app_role: str
    sponsor_id: str | None
    is_admin: bool
    is_deputy: bool
    can_change_look: bool
    crm_email: str
    phone: str | None
    location: str
    ibo_number: str | None
    ltd_number: str | None
    unlock_stage: str


def _demo_uuid(person_id: str) -> str:
    return f"00000000-0000-4000-8000-{int(person_id):012d}"


PERSONAS: dict[str, Persona] = {
    "leader": Persona(
        key="leader",
        person_id="1",
        user_id=_demo_uuid("1"),
        name="Maria Reyes",
        email="maria@demo.test",
        password=DEMO_PASSWORD,
        biz_class="ibo",
        member_role="leader",
        app_role="leader",
        sponsor_id=None,
        is_admin=False,
        is_deputy=False,
        can_change_look=True,
        crm_email="maria@example.com",
        phone="214-555-0101",
        location="Dallas, TX",
        ibo_number="IBO-1001",
        ltd_number="LTD-501",
        unlock_stage="leader",
    ),
    "admin": Persona(
        key="admin",
        person_id="800",
        user_id=_demo_uuid("800"),
        name="Admin Tester",
        email="admin@demo.test",
        password=DEMO_PASSWORD,
        biz_class="ibo",
        member_role="member",
        app_role="ibo",
        sponsor_id="1",
        is_admin=True,
        is_deputy=True,
        can_change_look=False,
        crm_email="admin@example.com",
        phone=None,
        location="Dallas, TX",
        ibo_number="IBO-1800",
        ltd_number="LTD-501",
        unlock_stage="leader",
    ),
    "ibo": Persona(
        key="ibo",
        person_id="2",
        user_id=_demo_uuid("2"),
        name="Anita Patel",
        email="anita@demo.test",
        password=DEMO_PASSWORD,
        biz_class="ibo",
        member_role="moderator",
        app_role="ibo",
        sponsor_id="1",
        is_admin=False,
        is_deputy=False,
        can_change_look=False,
        crm_email="anita@example.com",
        phone="512-555-0102",
        location="Austin, TX",
        ibo_number="IBO-1002",
        ltd_number="LTD-501",
        unlock_stage="builder",
    ),
    "deputy": Persona(
        key="deputy",
        person_id="6",
        user_id=_demo_uuid("6"),
        name="Marcus Hill",
        email="marcus@demo.test",
        password=DEMO_PASSWORD,
        biz_class="ibo",
        member_role="member",
        app_role="ibo",
        sponsor_id="1",
        is_admin=False,
        is_deputy=True,
        can_change_look=False,
        crm_email="marcus@example.com",
        phone=None,
        location="Phoenix, AZ",
        ibo_number="IBO-1006",
        ltd_number="LTD-501",
        unlock_stage="leader",
    ),
    "apprentice": Persona(
        key="apprentice",
        person_id="4",
        user_id=_demo_uuid("4"),
        name="Jamal Brown",
        email="jamal@demo.test",
        password=DEMO_PASSWORD,
        biz_class="apprentice",
        member_role="member",
        app_role="apprentice",
        sponsor_id="2",
        is_admin=False,
        is_deputy=False,
        can_change_look=False,
        crm_email="jamal@example.com",
        phone="404-555-0104",
        location="Atlanta, GA",
        ibo_number="IBO-1004",
        ltd_number="LTD-501",
        unlock_stage="first_sponsor",
    ),
    "new_apprentice": Persona(
        key="new_apprentice",
        person_id="700",
        user_id=_demo_uuid("700"),
        name="Tasha Greene",
        email="tasha@demo.test",
        password=DEMO_PASSWORD,
        biz_class="apprentice",
        member_role="member",
        app_role="apprentice",
        sponsor_id="4",
        is_admin=False,
        is_deputy=False,
        can_change_look=False,
        crm_email="tasha@example.com",
        phone="404-555-0170",
        location="Atlanta, GA",
        ibo_number="IBO-1700",
        ltd_number="LTD-501",
        unlock_stage="new_apprentice",
    ),
    "candidate": Persona(
        key="candidate",
        person_id="20",
        user_id=_demo_uuid("20"),
        name="Beau Foster",
        email="beau@demo.test",
        password=DEMO_PASSWORD,
        biz_class="prospect",
        member_role="member",
        app_role="candidate",
        sponsor_id="6",
        is_admin=False,
        is_deputy=False,
        can_change_look=False,
        crm_email="beau@example.com",
        phone=None,
        location="Kansas City, MO",
        ibo_number=None,
        ltd_number=None,
        unlock_stage="candidate",
    ),
}

PERSONA_ALIASES: dict[str, str] = {
    "maria": "leader",
    "mid_leader": "ibo",
    "anita": "ibo",
    "downline_ibo": "deputy",
    "marcus": "deputy",
    "downline_apprentice": "apprentice",
    "jamal": "apprentice",
    "tasha": "new_apprentice",
    "beau": "candidate",
}

# Active 4-tier upline -> downline sponsorship chain for privacy, Team Map, and grant tests.
UPLINE_CHAIN: tuple[str, ...] = ("leader", "ibo", "apprentice", "new_apprentice")

# All seeded IBO# and LTD# identifiers (used strictly for zero-leak assertions).
SEEDED_SECRET_IDS: tuple[str, ...] = tuple(
    sorted(
        {
            val
            for persona in PERSONAS.values()
            for val in (persona.ibo_number, persona.ltd_number)
            if val
        }
    )
)

# Verified stable seeded CRM fixtures across both local and Supabase demo modes.
SEEDED_FIXTURES: dict[str, Any] = {
    "customers": {
        "c1": {
            "id": "c1",
            "name": "Grace Lin",
            "owner_id": "1",
            "list_tier": "A",
            "location": "Dallas, TX",
            "email": "grace@example.com",
            "customer_column": "first_sale",
        },
        "c2": {
            "id": "c2",
            "name": "Peter Vargas",
            "owner_id": "1",
            "list_tier": "A",
            "location": "Plano, TX",
            "customer_column": "on_ditto",
        },
        "c3": {
            "id": "c3",
            "name": "Hannah Boyd",
            "owner_id": "1",
            "list_tier": "B",
            "location": "Irving, TX",
            "customer_column": "first_sale",
        },
        "c4": {
            "id": "c4",
            "name": "Omar Haddad",
            "owner_id": "1",
            "list_tier": "B",
            "location": "Dallas, TX",
            "customer_column": "cs-sbox",
        },
        "c5": {
            "id": "c5",
            "name": "Julia Stern",
            "owner_id": "2",
            "list_tier": "A",
            "location": "Austin, TX",
            "customer_column": "on_ditto",
        },
        "c6": {
            "id": "c6",
            "name": "Wes Carver",
            "owner_id": "2",
            "list_tier": "B",
            "location": "Round Rock, TX",
            "customer_column": "first_sale",
        },
        "c7": {
            "id": "c7",
            "name": "Dana Pratt",
            "owner_id": "3",
            "list_tier": "A",
        },
        "c8": {
            "id": "c8",
            "name": "Kofi Mensah",
            "owner_id": "4",
            "list_tier": "A",
            "location": "Atlanta, GA",
            "customer_column": "on_ditto",
        },
        "c9": {
            "id": "c9",
            "name": "Rosa Iglesias",
            "owner_id": "8",
            "list_tier": "C",
        },
        "c11": {
            "id": "c11",
            "name": "Lena Duarte",
            "owner_id": "700",
            "list_tier": "A",
            "location": "Atlanta, GA",
            "customer_column": "first_sale",
        },
    },
    "revisit_due": {
        "recruiting_leader": {
            "id": "574",
            "name": "Caleb Moss",
            "owner_id": "1",
            "biz_class": "prospect",
            "list_tier": "A",
            "rating": "warm",
            "column_id": "not_now",
        },
        "customer_leader": {
            "id": "le-1-36",
            "name": "Toby Vance",
            "owner_id": "1",
            "biz_class": "contact",
            "list_tier": "A",
            "rating": "warm",
            "column_id": "not_now",
        },
        "customer_apprentice": {
            "id": "le-4-9",
            "name": "Devon Park",
            "owner_id": "4",
            "biz_class": "contact",
            "list_tier": "B",
            "rating": "warm",
            "column_id": "not_now",
        },
    },
    "revisit_future": {
        "recruiting_leader": {
            "id": "575",
            "name": "Tessa Bell",
            "owner_id": "1",
            "biz_class": "prospect",
            "list_tier": "B",
            "rating": "hot",
            "column_id": "not_now",
        },
        "customer_leader": {
            "id": "le-1-37",
            "name": "Nina Cho",
            "owner_id": "1",
            "biz_class": "contact",
            "list_tier": "C",
            "rating": "hot",
            "column_id": "not_now",
        },
    },
    "do_not_contact": {
        "customer_leader": {
            "id": "le-1-31",
            "name": "Al Chen",
            "owner_id": "1",
            "biz_class": "contact",
            "list_tier": "C",
            "column_id": "do_not_contact",
        },
    },
    "referral_sources": {
        "recruiting_leader": {
            "id": "570",
            "name": "Nina Alvarez",
            "owner_id": "1",
            "column_id": "referral_source",
        },
        "customer_leader": {
            "id": "le-1-32",
            "name": "Wendy Shaw",
            "owner_id": "1",
            "column_id": "referral_source",
        },
    },
    "pure_contacts": {
        "leader_warm": {"id": "le-1-1", "name": "Dana Lee", "owner_id": "1", "list_tier": "B", "rating": "warm"},
        "leader_hot": {"id": "le-1-4", "name": "Mia Parker", "owner_id": "1", "list_tier": "A", "rating": "hot"},
        "new_apprentice_warm": {"id": "le-700-1", "name": "Dana Lewis", "owner_id": "700", "list_tier": "B", "rating": "warm"},
        "new_apprentice_added_by_upline": {
            "id": "le-700-3",
            "name": "Alex Romero",
            "owner_id": "700",
            "added_by": "4",
            "list_tier": "A",
        },
    },
    "crossline_isolation": {
        # Note: deputy ("6" Marcus) is leader ("1" Maria)'s deputy and sees Maria's downline.
        # Use ibo ("2" Anita), apprentice ("4" Jamal), and new_apprentice ("700" Tasha) for
        # strict crossline isolation checks against the IDs below.
        "invisible_to_ibo": {
            "team_ids": ("1", "3", "6", "8", "20", "800"),
            "contact_ids": ("c1", "c7", "c9", "10", "le-6-1"),
        },
        "invisible_to_apprentice": {
            "team_ids": ("1", "2", "3", "6", "8", "17", "20", "560", "701", "800"),
            "contact_ids": ("c1", "c5", "c6", "c7", "c9", "10", "le-6-1"),
        },
        "invisible_to_new_apprentice": {
            "team_ids": ("1", "2", "3", "4", "6", "8", "17", "20", "800"),
            "contact_ids": ("c1", "c5", "c7", "c8", "c9", "10", "le-6-1"),
        },
        "named_crossline_targets": {
            "3": {"id": "3", "name": "David Chen", "location": "Houston, TX", "biz_class": "ibo"},
            "8": {"id": "8", "name": "Priya Singh", "location": "Chicago, IL", "biz_class": "ibo"},
            "17": {"id": "17", "name": "Ed Miller", "location": "Charlotte, NC", "biz_class": "ibo"},
            "10": {"id": "10", "name": "Emily Foster", "owner_id": "6"},
            "le-6-1": {"id": "le-6-1", "name": "Rita Moss", "owner_id": "6"},
        },
    },
    "team_goals": {
        "1": {"mg1_goal": 80, "customer_meeting_goal": 12},
        "2": {"mg1_goal": 35, "customer_meeting_goal": 8},
        "4": {"mg1_goal": 12, "customer_meeting_goal": 6},
        "6": {"mg1_goal": 15, "customer_meeting_goal": 6},
        "700": {"mg1_goal": None, "customer_meeting_goal": 4},
    },
}


def get_persona(key: str) -> Persona:
    """Look up a seeded demo persona by canonical key or documented alias."""
    normalized = key.strip().lower()
    canonical = PERSONA_ALIASES.get(normalized, normalized)
    if canonical not in PERSONAS:
        valid = ", ".join(sorted(PERSONAS.keys()))
        aliases = ", ".join(sorted(PERSONA_ALIASES.keys()))
        raise KeyError(
            f"Unknown persona {key!r}. Canonical keys: [{valid}]. Aliases: [{aliases}]."
        )
    return PERSONAS[canonical]
