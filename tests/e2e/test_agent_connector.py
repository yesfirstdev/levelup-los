"""Opaque-box E2E tests for Feature F17: Connected Agent Connector (Tiers 1 & 2).

Covers pairing, MCP Streamable HTTP + plain HTTP parity, unified contacts read/write,
dual-board cards/tasks/notes/moves, check-ins/learning/events ICS/profile, upline_privacy
enforcement, archived-contact active-list exclusion, protocol security hardening,
candidate & crossline isolation, single-use pairing replay, Settings AI agents UI
with <Sensitive> redaction, themes/glass, mobile 375x812 overflow, and instant disconnect.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import pytest
from helpers.agent_client import (
    AgentClient,
    AgentConnectionHandle,
    AgentResponse,
    McpResult,
    assert_destructive_hint,
    assert_no_secret_leak,
)
from helpers.brand_guard import assert_page_brand_neutral
from helpers.personas import (
    SEEDED_FIXTURES,
    SEEDED_SECRET_IDS,
    WORKSPACE_ID,
    WORKSPACE_NAME,
    get_persona,
)
from helpers.supabase_opaque import SupabaseOpaqueClient, SupabaseSession

# ---------------------------------------------------------------------------
# Opaque-box module helpers (zero src/ imports, zero silent skips)
# ---------------------------------------------------------------------------


def _require_agent_ready(
    agent_client: AgentClient,
    *,
    require_oauth: bool = False,
) -> dict[str, Any]:
    """Fail with actionable diagnostics when the local Agent Edge Function is unavailable."""
    info = agent_client.probe()
    if not info.get("reachable"):
        pytest.fail(
            f"Agent Connector unreachable at {agent_client.base_url} "
            f"(status={info.get('status')}): {info.get('detail')}. "
            "Start the local Agent Edge Function with AGENT_DB_URL before running agent tests."
        )
    if not info.get("configured"):
        pytest.fail(
            f"Agent Connector unconfigured at {agent_client.base_url} "
            f"(status={info.get('status')}): {info.get('detail')}. "
            "Configure AGENT_DB_URL for the agent connector role."
        )
    if require_oauth and not info.get("oauth_enabled"):
        pytest.fail(
            f"Agent Connector OAuth 2.1 disabled at {agent_client.base_url}: {info.get('detail')}. "
            "Set AGENT_APP_URL when starting the local Agent Edge Function."
        )
    return info


def _mcp_ok(res: McpResult, tool_name: str) -> Any:
    assert res.http_status == 200, f"MCP {tool_name} HTTP {res.http_status}: {res.raw.raw_text}"
    assert res.error is None, f"MCP {tool_name} protocol error: {res.error!r}"
    assert res.is_tool_error is False, f"MCP {tool_name} unexpected tool error: {res.text!r}"
    return res.parsed_json if res.parsed_json is not None else res.text


def _mcp_tool_error(res: McpResult, tool_name: str) -> str:
    assert res.http_status == 200, f"MCP {tool_name} HTTP {res.http_status}: {res.raw.raw_text}"
    assert res.error is None, f"MCP {tool_name} expected tool error, got RPC error: {res.error!r}"
    assert res.is_tool_error is True, (
        f"MCP {tool_name} expected isError=True refusal, got result={res.result!r}"
    )
    assert isinstance(res.text, str) and res.text.strip(), f"MCP {tool_name} missing error text"
    return res.text


def _http_ok(resp: AgentResponse, tool_name: str) -> Any:
    assert resp.status == 200, f"HTTP {tool_name} expected 200, got {resp.status}: {resp.raw_text}"
    assert isinstance(resp.body, dict), f"HTTP {tool_name} non-dict body: {resp.body!r}"
    assert resp.body.get("ok") is True, f"HTTP {tool_name} ok!=True: {resp.body!r}"
    return resp.body.get("result")


def _http_refused(
    resp: AgentResponse,
    tool_name: str,
    *,
    statuses: tuple[int, ...] = (400, 403, 422),
) -> str:
    assert resp.status in statuses, (
        f"HTTP {tool_name} expected status in {statuses}, got {resp.status}: {resp.raw_text}"
    )
    if isinstance(resp.body, dict):
        msg = resp.body.get("error") or resp.body.get("message") or resp.raw_text
        return str(msg)
    return resp.raw_text


def _extract_id(payload: Any, *nested_keys: str) -> str:
    if isinstance(payload, dict):
        if payload.get("id"):
            return str(payload["id"])
        for key in (*nested_keys, "person", "prospect", "customer", "task", "note", "check_in", "entry", "event"):
            sub = payload.get(key)
            if isinstance(sub, dict) and sub.get("id"):
                return str(sub["id"])
    raise AssertionError(f"Could not extract entity id from agent payload: {payload!r}")


def _delete_person_moves(
    session: SupabaseSession,
    person_id: str,
    *,
    mover_sessions: Sequence[SupabaseSession] = (),
) -> None:
    """Undo all ``pipeline_moves`` and ``customer_moves`` for ``person_id`` in strict LIFO order.

    Deleting ``public.people`` cascades cards/tasks/notes but NOT move history
    tables (no FK), and DELETE RLS requires ``moved_by = current_person_id()``
    plus ``board_card_access(..., true)`` while the person row still exists.
    """
    candidates: list[SupabaseSession] = []
    by_person_id: dict[str, SupabaseSession] = {}
    for cand in (*mover_sessions, session):
        pid = cand.persona.person_id
        if pid not in by_person_id:
            by_person_id[pid] = cand
            candidates.append(cand)

    readers = [session, *[cand for cand in candidates if cand is not session]]

    for table, col in (("pipeline_moves", "person_id"), ("customer_moves", "entry_id")):
        rows: list[dict[str, Any]] = []
        for reader in readers:
            resp = reader.select(
                table,
                columns="id,moved_by",
                filters={col: f"eq.{person_id}"},
                order="moved_at.desc,id.desc",
                raise_for_status=False,
            )
            if resp.ok and isinstance(resp.data, list) and resp.data:
                rows = [r for r in resp.data if isinstance(r, dict) and r.get("id")]
                break
        if not rows:
            continue
        remaining: list[tuple[str, str | None]] = [
            (str(r["id"]), str(r["moved_by"]) if r.get("moved_by") is not None else None)
            for r in rows
        ]
        # Up to len(remaining) + 1 passes handle same-millisecond timestamp ties safely.
        for _ in range(len(remaining) + 1):
            if not remaining:
                break
            progressed = False
            next_remaining: list[tuple[str, str | None]] = []
            for move_id, moved_by in remaining:
                ordered_deleters: list[SupabaseSession] = []
                if moved_by and moved_by in by_person_id:
                    ordered_deleters.append(by_person_id[moved_by])
                for cand in candidates:
                    if cand not in ordered_deleters:
                        ordered_deleters.append(cand)
                deleted = False
                for deleter in ordered_deleters:
                    del_resp = deleter.delete(
                        table,
                        filters={"id": f"eq.{move_id}"},
                        raise_for_status=False,
                    )
                    if del_resp.ok and isinstance(del_resp.data, list) and len(del_resp.data) > 0:
                        deleted = True
                        break
                if deleted:
                    progressed = True
                else:
                    next_remaining.append((move_id, moved_by))
            remaining = next_remaining
            if not progressed:
                break


def _cleanup_person(
    session: SupabaseSession,
    person_id: str | None,
    *,
    mover_sessions: Sequence[SupabaseSession] = (),
) -> None:
    """Zero-leak teardown for an ephemeral contact: restore, undo moves LIFO, delete (or archive)."""
    if not person_id:
        return
    session.restore_contact(person_id, raise_for_status=False)
    _delete_person_moves(session, person_id, mover_sessions=mover_sessions)
    del_resp = session.delete("people", filters={"id": f"eq.{person_id}"}, raise_for_status=False)
    deleted = del_resp.ok and isinstance(del_resp.data, list) and len(del_resp.data) > 0
    if not deleted:
        session.archive_contact(person_id, raise_for_status=False)


def _cleanup_row(session: SupabaseSession, table: str, row_id: str | None) -> None:
    if not row_id:
        return
    session.delete(table, filters={"id": f"eq.{row_id}"}, raise_for_status=False)


def _create_contact_via_rest(
    session: SupabaseSession,
    *,
    person_id: str,
    name: str,
    biz_class: str = "contact",
    list_tier: str = "A",
    rating: str = "warm",
    email: str | None = None,
    location: str = "Austin, TX",
) -> str:
    owner_id = session.persona.person_id
    payload: dict[str, Any] = {
        "id": person_id,
        "workspace_id": WORKSPACE_ID,
        "name": name,
        "biz_class": biz_class,
        "sponsor_id": owner_id,
        "owner_id": owner_id,
        "added_by": owner_id,
        "list_tier": list_tier,
        "rating": rating,
        "location": location,
    }
    if email is not None:
        payload["email"] = email
    resp = session.insert("people", payload)
    assert resp.ok, f"Failed creating contact {person_id}: {resp.raw_text}"
    return person_id


# ===========================================================================
# TIER 1 — Happy Path (6 tests, >= 5 required)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t1_pairing_mcp_handshake_and_whoami_parity(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Pairing exchange, MCP handshake, HTTP/MCP tools parity, whoami, audit & zero secret leak."""
    _require_agent_ready(agent_client)
    leader_sess = supabase_client.as_persona("leader")
    leader = get_persona("leader")

    handle = agent_client.pair_for_persona(
        leader_sess,
        access="write",
        label=f"E2E F17 Handshake {unique_tag}",
    )
    assert handle.connection_key.startswith("crmak_")
    assert handle.access == "write"

    init_res = agent_client.mcp_initialize(handle.connection_key, protocol_version="2025-11-25")
    assert init_res.http_status == 200 and init_res.error is None
    assert isinstance(init_res.result, dict)
    assert init_res.result.get("protocolVersion") == "2025-11-25"
    assert init_res.result.get("serverInfo", {}).get("name") == WORKSPACE_NAME
    assert "tools" in (init_res.result.get("capabilities") or {})
    assert_no_secret_leak(init_res)

    notify_resp = agent_client.mcp_notify(handle.connection_key, "notifications/initialized")
    assert notify_resp.status == 202
    assert notify_resp.raw_text.strip() == ""

    ping_res = agent_client.mcp_ping(handle.connection_key)
    assert ping_res.http_status == 200 and ping_res.error is None
    assert ping_res.result == {}

    mcp_tools_res = agent_client.mcp_list_tools(handle.connection_key)
    assert mcp_tools_res.http_status == 200 and mcp_tools_res.error is None
    mcp_tools = (mcp_tools_res.result or {}).get("tools") or []
    assert len(mcp_tools) >= 26
    assert_destructive_hint(mcp_tools_res, "whoami", expected=False)
    assert_destructive_hint(mcp_tools_res, "list_prospects", expected=False)
    assert_destructive_hint(mcp_tools_res, "add_prospect", expected=False)

    http_tools_resp = agent_client.list_tools_http(handle.connection_key)
    assert http_tools_resp.status == 200
    assert isinstance(http_tools_resp.body, dict)
    http_tools = http_tools_resp.body.get("tools") or []
    assert len(http_tools) >= 26
    assert {t["name"] for t in mcp_tools} == {t["name"] for t in http_tools}

    whoami_mcp = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami")
    whoami_http = _http_ok(agent_client.call_tool_http(handle.connection_key, "whoami"), "whoami")

    for payload in (whoami_mcp, whoami_http):
        assert isinstance(payload, dict)
        assert payload["person"]["id"] == leader.person_id
        assert payload["person"]["name"] == leader.name
        assert payload["person"]["stage"] == "ibo"
        assert payload["team_role"] == "leader"
        assert payload["team"] == WORKSPACE_NAME
        assert payload["access"] == "write"
        assert int(payload["team_size"]) > 0
        assert isinstance(payload["open_tasks"], int)
        assert "list_prospects" in payload["can"]
        assert "add_prospect" in payload["can"]
        assert_no_secret_leak(payload)

    assert whoami_mcp["person"] == whoami_http["person"]
    assert whoami_mcp["open_tasks"] == whoami_http["open_tasks"]

    audit_rows = leader_sess.list_agent_audit(handle.connection_id, limit=20)
    assert any(row.get("tool") == "whoami" for row in audit_rows)
    assert_no_secret_leak(audit_rows)


@pytest.mark.tier1
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t1_unified_contacts_read_and_write_via_http_and_mcp(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Unified contacts read/write via prospect, customer, get_person, and list_team tools."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="write",
        label=f"E2E F17 Contacts {unique_tag}",
    )

    prospect_id: str | None = None
    customer_id: str | None = None
    try:
        add_p = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {"name": f"Prospect {unique_tag}", "phone": "512-555-0191"},
            ),
            "add_prospect",
        )
        prospect_id = _extract_id(add_p, "prospect", "person")
        assert_no_secret_leak(add_p)

        upd_p = _http_ok(
            agent_client.call_tool_http(
                handle.connection_key,
                "update_prospect",
                {
                    "id": prospect_id,
                    "email": f"p-{unique_tag}@example.com",
                    "location": "Austin, TX",
                    "notes": f"Met at meetup {unique_tag}",
                },
            ),
            "update_prospect",
        )
        assert_no_secret_leak(upd_p)

        got_p = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "get_person", {"id": prospect_id}),
            "get_person",
        )
        assert got_p["id"] == prospect_id
        assert got_p["full_name"] == f"Prospect {unique_tag}"
        assert got_p["email"] == f"p-{unique_tag}@example.com"
        assert got_p["location"] == "Austin, TX"
        assert got_p["kind"] in ("prospect", "contact")
        assert_no_secret_leak(got_p)

        # Verify unified fields (list_tier / rating / how_known) on seeded unified contacts
        seeded_c5 = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "get_person", {"id": "c5"}),
            "get_person(c5)",
        )
        assert seeded_c5["id"] == "c5"
        assert seeded_c5["full_name"] == "Julia Stern"
        assert seeded_c5.get("list_tier") == "A"
        assert seeded_c5.get("how_known") == "Book club"
        assert_no_secret_leak(seeded_c5)

        seeded_p5 = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "get_person", {"id": "5"}),
            "get_person(5)",
        )
        assert seeded_p5["id"] == "5"
        assert seeded_p5.get("list_tier") == "B"
        assert seeded_p5.get("rating") == "warm"
        assert seeded_p5.get("how_known") == "Old friend"
        assert_no_secret_leak(seeded_p5)

        listed_p = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_prospects",
                {"search": unique_tag},
            ),
            "list_prospects",
        )
        assert any(row["id"] == prospect_id for row in listed_p.get("prospects", []))
        assert_no_secret_leak(listed_p)

        add_c = _http_ok(
            agent_client.call_tool_http(
                handle.connection_key,
                "add_customer",
                {
                    "full_name": f"Customer {unique_tag}",
                    "email": f"c-{unique_tag}@example.com",
                    "phone": "512-555-0192",
                },
            ),
            "add_customer",
        )
        customer_id = _extract_id(add_c, "customer", "person")
        assert_no_secret_leak(add_c)

        upd_c = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "update_customer",
                {"id": customer_id, "location": "Round Rock, TX"},
            ),
            "update_customer",
        )
        assert_no_secret_leak(upd_c)

        listed_c_mine = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_customers",
                {"mine_only": True, "search": unique_tag},
            ),
            "list_customers(mine_only=True)",
        )
        assert any(
            row["id"] == customer_id and row.get("owner_id") == "2"
            for row in listed_c_mine.get("customers", [])
        )
        assert_no_secret_leak(listed_c_mine)

        listed_c_all = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_customers",
                {"mine_only": False},
            ),
            "list_customers(mine_only=False)",
        )
        assert any(row["id"] == "c8" for row in listed_c_all.get("customers", []))
        assert_no_secret_leak(listed_c_all)

        team_res = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_team"),
            "list_team",
        )
        team_ids = {row["id"] for row in team_res.get("team", [])}
        assert "4" in team_ids
        assert "700" in team_ids
        assert "2" not in team_ids
        assert "3" not in team_ids
        assert "8" not in team_ids
        assert_no_secret_leak(team_res)

        audit_rows = ibo_sess.list_agent_audit(handle.connection_id, limit=30)
        assert_no_secret_leak(audit_rows)
    finally:
        _cleanup_person(ibo_sess, prospect_id)
        _cleanup_person(ibo_sess, customer_id)


@pytest.mark.tier1
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t1_dual_board_cards_tasks_notes_and_pipeline_moves(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Dual-board cards, tasks, notes, and recruiting pipeline moves on one unified contact."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="write",
        label=f"E2E F17 Cards {unique_tag}",
    )

    person_id: str | None = None
    try:
        added = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {"name": f"DualBoard {unique_tag}"},
            ),
            "add_prospect",
        )
        person_id = _extract_id(added, "prospect", "person")

        cols = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_pipeline_columns"),
            "list_pipeline_columns",
        )
        col_list = cols.get("columns", [])
        assert col_list
        assert all(
            c.get("id") != "registered" and c.get("band") != "registered"
            for c in col_list
        )
        assert_no_secret_leak(cols)

        moved = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "move_pipeline_card",
                {"person_id": person_id, "to_column": "first_meeting"},
            ),
            "move_pipeline_card",
        )
        assert_no_secret_leak(moved)

        due_iso = (date.today() + timedelta(days=5)).isoformat()
        rec_task = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_task",
                {
                    "person_id": person_id,
                    "board": "recruiting",
                    "title": f"Follow up call {unique_tag}",
                    "due_date": due_iso,
                    "due_time": "14:30",
                },
            ),
            "add_card_task(recruiting)",
        )
        rec_task_id = _extract_id(rec_task, "task")

        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "update_card_task",
                {
                    "task_id": rec_task_id,
                    "title": f"Follow up call updated {unique_tag}",
                    "due_time": "15:00",
                },
            ),
            "update_card_task",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "complete_card_task",
                {"task_id": rec_task_id, "done": True},
            ),
            "complete_card_task(true)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "complete_card_task",
                {"task_id": rec_task_id, "done": False},
            ),
            "complete_card_task(false)",
        )

        rec_note = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_note",
                {
                    "person_id": person_id,
                    "board": "recruiting",
                    "body": f"Recruiting note {unique_tag}",
                },
            ),
            "add_card_note",
        )
        assert_no_secret_leak(rec_note)

        card = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "get_card",
                {"person_id": person_id, "board": "recruiting"},
            ),
            "get_card",
        )
        assert any(t["id"] == rec_task_id and t.get("done") is False for t in card.get("tasks", []))
        assert any(unique_tag in (n.get("body") or "") for n in card.get("notes", []))
        assert_no_secret_leak(card)

        open_tasks = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_card_tasks",
                {"status": "open", "assigned": "me", "person_id": person_id},
            ),
            "list_card_tasks",
        )
        assert any(
            (t.get("id") == rec_task_id or unique_tag in (t.get("summary") or t.get("title") or ""))
            for t in open_tasks.get("tasks", [])
        )
        assert_no_secret_leak(open_tasks)

        # Place same unified contact on the customer board and verify dual-board listing
        ibo_sess.move_customer_card(person_id, "first_meeting")
        cust_task = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_task",
                {
                    "person_id": person_id,
                    "board": "customer",
                    "title": f"Send sample {unique_tag}",
                },
            ),
            "add_card_task(customer)",
        )
        cust_task_id = _extract_id(cust_task, "task")
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "complete_card_task",
                {"task_id": cust_task_id, "done": True},
            ),
            "complete_card_task(customer)",
        )

        both_cards = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_cards",
                {"board": "all", "person_id": person_id},
            ),
            "list_cards(all)",
        )
        boards_seen = {c.get("board") for c in both_cards.get("cards", [])}
        assert {"recruiting", "customer"} <= boards_seen
        assert_no_secret_leak(both_cards)
    finally:
        _cleanup_person(ibo_sess, person_id)


@pytest.mark.tier1
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t1_check_ins_learning_events_ics_and_profile_update(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Check-ins, learning, upcoming events + ICS export, attendance answer, and own profile."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    ibo = get_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="write",
        label=f"E2E F17 Daily {unique_tag}",
    )

    orig_row = ibo_sess.select(
        "people",
        columns="name,phone,email,location",
        filters={"id": f"eq.{ibo.person_id}"},
    ).data[0]

    person_id: str | None = None
    learning_id: str | None = None
    event_id: str | None = None
    try:
        added = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {"name": f"Checkin Target {unique_tag}"},
            ),
            "add_prospect",
        )
        person_id = _extract_id(added, "prospect", "person")

        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "log_check_in",
                {"person_id": person_id, "note": f"Coffee catchup {unique_tag}"},
            ),
            "log_check_in",
        )
        check_ins = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_check_ins",
                {"person_id": person_id},
            ),
            "list_check_ins",
        )
        assert any(unique_tag in (c.get("note") or "") for c in check_ins.get("check_ins", []))
        assert_no_secret_leak(check_ins)

        logged_lrn = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "log_learning",
                {
                    "kind": "pages",
                    "title": f"Handbook {unique_tag}",
                    "amount": 25,
                    "unit": "pages",
                },
            ),
            "log_learning",
        )
        learning_id = _extract_id(logged_lrn, "entry")
        lrn_list = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_learning"),
            "list_learning",
        )
        assert any(
            e.get("id") == learning_id or unique_tag in (e.get("title") or "")
            for e in lrn_list.get("entries", [])
        )
        assert_no_secret_leak(lrn_list)

        # Create a tagged upcoming event so set_event_answer never mutates seeded attendance
        event_id = f"ev-{unique_tag}"
        ev_date = (date.today() + timedelta(days=9)).isoformat()
        ibo_sess.insert(
            "events",
            {
                "id": event_id,
                "workspace_id": WORKSPACE_ID,
                "name": f"Agent Sync {unique_tag}",
                "category_id": "w1-monthly_meeting",
                "date": ev_date,
                "location": "Austin, TX",
                "format": "both",
                "created_by": ibo.person_id,
            },
        )

        upcoming = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_upcoming_events"),
            "list_upcoming_events",
        )
        assert any(ev.get("id") == event_id for ev in upcoming.get("events", []))
        assert_no_secret_leak(upcoming)

        ics_res = agent_client.mcp_call_tool(handle.connection_key, "export_events_ics")
        ics_text = _mcp_ok(ics_res, "export_events_ics")
        assert isinstance(ics_text, str)
        assert "BEGIN:VCALENDAR" in ics_text
        assert "END:VCALENDAR" in ics_text
        assert_no_secret_leak(ics_res)

        ans = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "set_event_answer",
                {"event_id": event_id, "answer": "yes"},
            ),
            "set_event_answer",
        )
        assert_no_secret_leak(ans)

        new_loc = f"Austin, TX ({unique_tag})"
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "update_my_profile",
                {"location": new_loc},
            ),
            "update_my_profile",
        )
        self_person = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "get_person", {"id": ibo.person_id}),
            "get_person(self)",
        )
        assert self_person.get("location") == new_loc
        assert_no_secret_leak(self_person)
    finally:
        ibo_sess.update(
            "people",
            {"location": orig_row.get("location")},
            filters={"id": f"eq.{ibo.person_id}"},
            raise_for_status=False,
        )
        _cleanup_row(ibo_sess, "learning", learning_id)
        if event_id:
            ibo_sess.delete("attendances", filters={"event_id": f"eq.{event_id}"}, raise_for_status=False)
            _cleanup_row(ibo_sess, "events", event_id)
        _cleanup_person(ibo_sess, person_id)


@pytest.mark.tier1
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t1_upline_privacy_honored_on_existing_read_write_tools(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Existing read/write agent tools respect downline upline_privacy open->private->open."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="write",
        label=f"E2E F17 Privacy {unique_tag}",
    )

    contact_id = f"e2e-f17p-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_via_rest(
            apprentice_sess,
            person_id=contact_id,
            name=f"Downline Privacy {unique_tag}",
            biz_class="customer",
            email=f"dp-{unique_tag}@example.com",
        )
        apprentice_sess.move_customer_card(contact_id, "first_meeting")
        apprentice_sess.move_pipeline_card(contact_id, "first_meeting")

        # Open defaults: upline agent sees downline contact and both cards
        visible_person = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "get_person", {"id": contact_id}),
            "get_person(open)",
        )
        assert visible_person["id"] == contact_id
        custs_open = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_customers",
                {"mine_only": False, "search": unique_tag},
            ),
            "list_customers(open)",
        )
        assert any(c["id"] == contact_id for c in custs_open.get("customers", []))
        assert_no_secret_leak(custs_open)

        # Downline switches both contacts and recruiting to private
        apprentice_sess.set_upline_privacy(
            contacts_access="private",
            sales_access="detailed",
            recruiting_access="private",
        )

        custs_priv = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_customers",
                {"mine_only": False, "search": unique_tag},
            ),
            "list_customers(private)",
        )
        assert not any(c["id"] == contact_id for c in custs_priv.get("customers", []))

        pros_priv = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_prospects",
                {"search": unique_tag},
            ),
            "list_prospects(private)",
        )
        assert not any(p["id"] == contact_id for p in pros_priv.get("prospects", []))

        cards_priv = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_cards",
                {"board": "all", "mine_only": False, "person_id": contact_id},
            ),
            "list_cards(private)",
        )
        assert cards_priv.get("cards") == []

        refused_get = agent_client.call_tool_http(handle.connection_key, "get_person", {"id": contact_id})
        _http_refused(refused_get, "get_person(private)", statuses=(403, 422))
        assert_no_secret_leak(refused_get)

        # Restoring open defaults immediately restores upline visibility
        apprentice_sess.reset_upline_privacy()
        restored = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "get_person", {"id": contact_id}),
            "get_person(restored)",
        )
        assert restored["id"] == contact_id
        assert_no_secret_leak(restored)
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, contact_id, mover_sessions=(ibo_sess,))


@pytest.mark.tier1
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.visual
@pytest.mark.mobile
@pytest.mark.mode("supabase")
def test_f17_t1_settings_ai_agents_ui_activity_redaction_mobile_and_disconnect(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Settings AI agents card: expanded <Sensitive> activity, themes/glass, mobile, disconnect -> 401."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    ibo = get_persona("ibo")
    label = f"E2E UI Agent {unique_tag}"
    contact_name = f"Audit Person {unique_tag}"

    handle = agent_client.pair_for_persona(ibo_sess, access="write", label=label)
    created_id: str | None = None
    try:
        added = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {"name": contact_name},
            ),
            "add_prospect",
        )
        created_id = _extract_id(added, "prospect", "person")
        _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "get_person", {"id": created_id}),
            "get_person",
        )

        # Desktop inspection: AI agents card, expanded Activity, <Sensitive>, light/dark/glass
        desktop = app_session("ibo", viewport="desktop")
        desktop.open_settings()
        agents_heading = desktop.page.get_by_role("heading", name=re.compile(r"AI agents", re.IGNORECASE))
        agents_heading.first.wait_for(state="visible", timeout=15_000)

        conn_list = desktop.page.locator("ul[aria-label='Connected agents']")
        conn_list.first.wait_for(state="visible", timeout=15_000)
        row_item = conn_list.locator("li").filter(has_text=label).first
        row_item.wait_for(state="visible", timeout=15_000)

        expand_btn = row_item.locator("button[aria-expanded]").first
        expand_btn.wait_for(state="visible", timeout=15_000)
        if expand_btn.get_attribute("aria-expanded") != "true":
            expand_btn.click()
        activity_list = row_item.locator("ul[aria-label='Activity']")
        activity_list.first.wait_for(state="visible", timeout=15_000)
        assert contact_name in activity_list.first.inner_text()

        desktop.assert_sensitive(
            ["name"],
            forbidden_raw_values=[contact_name, ibo.name, *SEEDED_SECRET_IDS],
        )
        assert_page_brand_neutral(desktop.page)

        for theme, glass in (("light", False), ("dark", False), ("dark", True)):
            desktop.set_theme(theme, glass=glass)
            desktop.assert_healthy(check_overflow=True)
        desktop.set_theme("light", glass=False)

        # Mobile 375x812 overflow check
        mobile = app_session("ibo", viewport="mobile")
        mobile.open_settings()
        mobile.page.get_by_role("heading", name=re.compile(r"AI agents", re.IGNORECASE)).first.wait_for(
            state="visible",
            timeout=15_000,
        )
        mobile.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(mobile.page)

        # Disconnect in Desktop UI and verify immediate 401 cutoff
        disconnect_btn = row_item.get_by_role("button", name=re.compile(r"^Disconnect$", re.IGNORECASE))
        disconnect_btn.first.click()
        confirm_dialog = desktop.alert_dialog()
        confirm_dialog.wait_for(state="visible", timeout=10_000)
        confirm_dialog.get_by_role("button", name=re.compile(r"^Disconnect$", re.IGNORECASE)).click()
        row_item.wait_for(state="detached", timeout=15_000)

        after_http = agent_client.call_tool_http(handle.connection_key, "whoami")
        assert after_http.status == 401
        after_mcp = agent_client.mcp_raw(
            handle.connection_key,
            {"jsonrpc": "2.0", "id": 99, "method": "ping"},
        )
        assert after_mcp.status == 401
    finally:
        _cleanup_person(ibo_sess, created_id)


# ===========================================================================
# TIER 2 — Boundary, Negative & RLS (6 tests, >= 5 required)
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t2_archived_contacts_excluded_from_default_active_tools_and_open_tasks(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Archived contacts (A5) excluded from default active F17 tools and whoami.open_tasks."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="write",
        label=f"E2E F17 Archive {unique_tag}",
    )

    p1: str | None = None
    p2: str | None = None
    try:
        added_p1 = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {"name": f"ArchPros {unique_tag}"},
            ),
            "add_prospect",
        )
        p1 = _extract_id(added_p1, "prospect", "person")
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "move_pipeline_card",
                {"person_id": p1, "to_column": "first_meeting"},
            ),
            "move_pipeline_card",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_task",
                {"person_id": p1, "board": "recruiting", "title": f"Task P1 {unique_tag}"},
            ),
            "add_card_task(p1)",
        )

        added_p2 = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_customer",
                {"full_name": f"ArchCust {unique_tag}"},
            ),
            "add_customer",
        )
        p2 = _extract_id(added_p2, "customer", "person")
        ibo_sess.move_customer_card(p2, "first_meeting")
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_task",
                {"person_id": p2, "board": "customer", "title": f"Task P2 {unique_tag}"},
            ),
            "add_card_task(p2)",
        )

        before_whoami = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami")
        before_open = int(before_whoami["open_tasks"])
        assert before_open >= 2

        # Archive both contacts
        ibo_sess.archive_contact(p1)
        ibo_sess.archive_contact(p2)

        pros = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_prospects", {"search": unique_tag}),
            "list_prospects(archived)",
        )
        assert not any(row["id"] == p1 for row in pros.get("prospects", []))

        custs = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_customers", {"search": unique_tag}),
            "list_customers(archived)",
        )
        assert not any(row["id"] == p2 for row in custs.get("customers", []))

        cards_p1 = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_cards",
                {"board": "all", "person_id": p1},
            ),
            "list_cards(p1 archived)",
        )
        assert cards_p1.get("cards") == []

        tasks_p1 = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_card_tasks",
                {"status": "open", "person_id": p1},
            ),
            "list_card_tasks(p1 archived)",
        )
        assert tasks_p1.get("tasks") == []

        tasks_p2 = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_card_tasks",
                {"status": "open", "person_id": p2},
            ),
            "list_card_tasks(p2 archived)",
        )
        assert tasks_p2.get("tasks") == []

        after_whoami = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami")
        assert int(after_whoami["open_tasks"]) == before_open - 2

        # Restore p1 cleanly and verify reappearance
        ibo_sess.restore_contact(p1)
        restored_pros = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_prospects", {"search": unique_tag}),
            "list_prospects(restored)",
        )
        assert any(row["id"] == p1 for row in restored_pros.get("prospects", []))
        restored_whoami = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami")
        assert int(restored_whoami["open_tasks"]) == before_open - 1
        assert_no_secret_leak(restored_whoami)
    finally:
        _cleanup_person(ibo_sess, p1)
        _cleanup_person(ibo_sess, p2)


@pytest.mark.tier2
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t2_read_only_refused_and_disallowed_non_secret_fields_audited(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Read-only refuses writes (403, audited); disallowed non-secret fields refused (400/422, audited)."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    read_handle = agent_client.pair_for_persona(
        ibo_sess,
        access="read",
        label=f"E2E F17 ReadOnly {unique_tag}",
    )
    write_handle = agent_client.pair_for_persona(
        ibo_sess,
        access="write",
        label=f"E2E F17 FieldGuard {unique_tag}",
    )

    contact_id: str | None = None
    try:
        for tool_name, args in (
            ("add_prospect", {"name": f"Denied {unique_tag}"}),
            ("add_customer", {"full_name": f"Denied Cust {unique_tag}"}),
            ("update_my_profile", {"location": "Blocked"}),
            ("log_learning", {"kind": "pages", "title": "Blocked", "amount": 5, "unit": "pages"}),
            ("log_check_in", {"person_id": "4", "note": "Blocked"}),
        ):
            http_resp = agent_client.call_tool_http(read_handle.connection_key, tool_name, args)
            _http_refused(http_resp, tool_name, statuses=(403,))
            assert_no_secret_leak(http_resp)

        mcp_refused = agent_client.mcp_call_tool(
            read_handle.connection_key,
            "add_prospect",
            {"name": f"Denied MCP {unique_tag}"},
        )
        _mcp_tool_error(mcp_refused, "add_prospect(read)")
        assert_no_secret_leak(mcp_refused)

        read_audits = ibo_sess.list_agent_audit(read_handle.connection_id, limit=30)
        assert len(read_audits) >= 5
        assert any("refused" in str(r.get("result") or "").lower() for r in read_audits)
        assert_no_secret_leak(read_audits)

        # Write connection refuses disallowed non-secret fields without mutating DB
        added = _mcp_ok(
            agent_client.mcp_call_tool(
                write_handle.connection_key,
                "add_prospect",
                {"name": f"FieldTarget {unique_tag}"},
            ),
            "add_prospect",
        )
        contact_id = _extract_id(added, "prospect", "person")

        for tool_name, args in (
            ("update_prospect", {"id": contact_id, "stage": "ibo"}),
            ("update_prospect", {"id": contact_id, "biz_class": "ibo"}),
            ("update_prospect", {"id": contact_id, "sponsor_id": "1"}),
            ("update_customer", {"id": contact_id, "owner_id": "1"}),
            ("update_my_profile", {"business_start_date": "2020-01-01"}),
        ):
            resp = agent_client.call_tool_http(write_handle.connection_key, tool_name, args)
            _http_refused(resp, tool_name, statuses=(400, 422))
            assert_no_secret_leak(resp)

        row = ibo_sess.select(
            "people",
            columns="id,biz_class,sponsor_id,owner_id",
            filters={"id": f"eq.{contact_id}"},
        ).data[0]
        assert row["biz_class"] in ("prospect", "contact")
        assert row["sponsor_id"] == "2"
        assert row["owner_id"] == "2"

        write_audits = ibo_sess.list_agent_audit(write_handle.connection_id, limit=30)
        assert sum("refused" in str(r.get("result") or "").lower() for r in write_audits) >= 5
        assert_no_secret_leak(write_audits)
    finally:
        _cleanup_person(ibo_sess, contact_id)


@pytest.mark.tier2
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t2_dual_board_upline_privacy_isolation_and_explicit_view_refusals(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Dual-board upline_privacy isolation: private hides one board; view explicitly refuses mutations."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="write",
        label=f"E2E F17 DualPriv {unique_tag}",
    )

    # Activate a brief F18 A4 downline grant when M5 is deployed so Phase A/B write
    # refusals strictly isolate F17 upline_privacy='view' rather than hitting A4 default-off.
    grant_resp = ibo_sess.set_agent_connection_downline_grant(
        handle.connection_id,
        15,
        raise_for_status=False,
    )
    if not grant_resp.ok:
        assert grant_resp.status == 404 or grant_resp.error_code == "PGRST202", (
            f"Unexpected failure activating downline grant for F17 privacy isolation: "
            f"status={grant_resp.status} code={grant_resp.error_code} body={grant_resp.raw_text}"
        )

    contact_id = f"e2e-f17dp-{unique_tag}"
    rec_task_id = f"e2e-rt-{unique_tag}"
    cust_task_id = f"e2e-ct-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_via_rest(
            apprentice_sess,
            person_id=contact_id,
            name=f"DualPriv {unique_tag}",
            biz_class="customer",
        )
        apprentice_sess.move_pipeline_card(contact_id, "first_meeting")
        apprentice_sess.move_customer_card(contact_id, "first_meeting")
        apprentice_sess.insert(
            "card_tasks",
            [
                {
                    "id": rec_task_id,
                    "workspace_id": WORKSPACE_ID,
                    "person_id": contact_id,
                    "entry_id": None,
                    "title": f"Rec task {unique_tag}",
                    "done": False,
                    "assignee_id": "4",
                    "position": 0,
                    "created_by": "4",
                },
                {
                    "id": cust_task_id,
                    "workspace_id": WORKSPACE_ID,
                    "person_id": None,
                    "entry_id": contact_id,
                    "title": f"Cust task {unique_tag}",
                    "done": False,
                    "assignee_id": "4",
                    "position": 0,
                    "created_by": "4",
                },
            ],
        )

        # Positive baseline under open defaults ('edit'): prove upline agent CAN mutate
        # downline cards before upline_privacy is tightened to 'view'/'private'.
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "complete_card_task",
                {"task_id": rec_task_id, "done": True},
            ),
            "complete_card_task(open baseline true)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "complete_card_task",
                {"task_id": rec_task_id, "done": False},
            ),
            "complete_card_task(open baseline false)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "update_customer",
                {"id": contact_id, "location": "Austin, TX"},
            ),
            "update_customer(open baseline)",
        )

        # Phase A: contacts=private, recruiting=view
        apprentice_sess.set_upline_privacy(
            contacts_access="private",
            sales_access="detailed",
            recruiting_access="view",
        )

        cust_cards = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_cards",
                {"board": "customer", "mine_only": False, "person_id": contact_id},
            ),
            "list_cards(customer private)",
        )
        assert cust_cards.get("cards") == []
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "get_card",
                {"person_id": contact_id, "board": "customer"},
            ),
            "get_card(customer private)",
            statuses=(403, 422),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "update_customer",
                {"id": contact_id, "location": "Blocked"},
            ),
            "update_customer(private)",
            statuses=(403, 422),
        )

        # Recruiting board remains readable, but writes & complete_card_task MUST refuse explicitly (zero no-op)
        rec_card = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "get_card",
                {"person_id": contact_id, "board": "recruiting"},
            ),
            "get_card(recruiting view)",
        )
        assert rec_card is not None
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "move_pipeline_card",
                {"person_id": contact_id, "to_column": "first_plan"},
            ),
            "move_pipeline_card(view)",
            statuses=(403, 422),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "complete_card_task",
                {"task_id": rec_task_id, "done": True},
            ),
            "complete_card_task(recruiting view)",
            statuses=(403, 422),
        )
        rec_row = apprentice_sess.select(
            "card_tasks",
            columns="id,done",
            filters={"id": f"eq.{rec_task_id}"},
        ).data[0]
        assert rec_row["done"] is False

        # Phase B: contacts=view, recruiting=private
        apprentice_sess.set_upline_privacy(
            contacts_access="view",
            sales_access="detailed",
            recruiting_access="private",
        )
        rec_cards_priv = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "list_cards",
                {"board": "recruiting", "mine_only": False, "person_id": contact_id},
            ),
            "list_cards(recruiting private)",
        )
        assert rec_cards_priv.get("cards") == []
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "update_customer",
                {"id": contact_id, "location": "Still Blocked"},
            ),
            "update_customer(view)",
            statuses=(403, 422),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "complete_card_task",
                {"task_id": cust_task_id, "done": True},
            ),
            "complete_card_task(customer view)",
            statuses=(403, 422),
        )
        cust_row = apprentice_sess.select(
            "card_tasks",
            columns="id,done",
            filters={"id": f"eq.{cust_task_id}"},
        ).data[0]
        assert cust_row["done"] is False
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, contact_id, mover_sessions=(ibo_sess,))


@pytest.mark.tier2
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t2_protocol_security_origin_auth_version_methods_unknown_and_oversize(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Edge protocol hardening: Origin 403, auth 401, MCP version 400, 405, unknown tool, 413 drain."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="read",
        label=f"E2E F17 Proto {unique_tag}",
    )

    # Origin header rejected with 403 on every route before auth
    origin_hdr = {"Origin": "https://untrusted.example.com"}
    assert agent_client.list_tools_http(handle.connection_key, extra_headers=origin_hdr).status == 403
    assert agent_client.mcp_raw(
        handle.connection_key,
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        extra_headers=origin_hdr,
    ).status == 403
    assert agent_client.pair("ignored", "OriginTest", extra_headers=origin_hdr).status == 403

    # Missing, malformed, and unknown Bearer keys -> 401
    for bad_key in (None, "not-a-key", "crmak_" + "a" * 43):
        tools_401 = agent_client.list_tools_http(bad_key)
        assert tools_401.status == 401
        assert "www-authenticate" in tools_401.headers
        mcp_401 = agent_client.mcp_raw(bad_key, {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert mcp_401.status == 401

    # Unsupported MCP-Protocol-Version -> 400
    bad_ver = agent_client.mcp_raw(
        handle.connection_key,
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        protocol_version="1999-01-01",
    )
    assert bad_ver.status == 400

    # Unsupported HTTP methods -> 405
    get_mcp = agent_client.http_request(
        "GET",
        "/mcp",
        headers={"Authorization": f"Bearer {handle.connection_key}"},
    )
    assert get_mcp.status == 405
    del_mcp = agent_client.http_request(
        "DELETE",
        "/mcp",
        headers={"Authorization": f"Bearer {handle.connection_key}"},
    )
    assert del_mcp.status == 405
    post_tools = agent_client.http_request(
        "POST",
        "/tools",
        headers={"Authorization": f"Bearer {handle.connection_key}"},
        json_body={},
    )
    assert post_tools.status == 405

    # Unknown tool: HTTP 404 NOT audited, MCP JSON-RPC -32602
    audit_before = len(ibo_sess.list_agent_audit(handle.connection_id, limit=50))
    unk_http = agent_client.call_tool_http(handle.connection_key, "nonexistent_tool_xyz", {})
    assert unk_http.status == 404
    audit_after = len(ibo_sess.list_agent_audit(handle.connection_id, limit=50))
    assert audit_after == audit_before

    unk_mcp = agent_client.mcp_call_tool(handle.connection_key, "nonexistent_tool_xyz", {})
    assert unk_mcp.http_status == 200
    assert unk_mcp.error is not None and unk_mcp.error.get("code") == -32602

    # Malformed JSON -> 400 (-32700), empty batch -> 400 (-32600)
    bad_json = agent_client.mcp_raw(handle.connection_key, raw_body="{not valid json")
    assert bad_json.status == 400
    empty_batch = agent_client.mcp_raw(handle.connection_key, [])
    assert empty_batch.status == 400

    # Oversize > 64 KB -> 413 followed immediately by healthy 200 drain check
    huge_pad = "x" * 70_000
    over_http = agent_client.call_tool_http(handle.connection_key, "whoami", {"pad": huge_pad})
    assert over_http.status == 413
    over_mcp = agent_client.mcp_raw(
        handle.connection_key,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "whoami", "arguments": {"pad": huge_pad}}},
    )
    assert over_mcp.status == 413

    healthy = agent_client.call_tool_http(handle.connection_key, "whoami")
    _http_ok(healthy, "whoami(after 413)")
    assert_no_secret_leak(healthy)


@pytest.mark.tier2
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t2_candidate_denied_crossline_uniform_refusal_audit_privacy_and_column_grant(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Candidate denied, crossline uniformly refused, audit own-only, select * denied on connections."""
    _require_agent_ready(agent_client)
    candidate_sess = supabase_client.as_persona("candidate")
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")

    access_info = candidate_sess.rpc("my_agent_access", {}).data
    assert isinstance(access_info, dict)
    assert access_info.get("allowed") is False
    assert access_info.get("reason") == "not_registered"

    cand_pair = candidate_sess.create_agent_pairing("read", raise_for_status=False)
    assert not cand_pair.ok
    assert cand_pair.error_code == "42501" or cand_pair.status in (401, 403)

    # Column-level grant hides key_hash / refresh_hash: select * on agent_connections MUST fail
    wildcard_resp = ibo_sess.select("agent_connections", columns="*", raise_for_status=False)
    assert not wildcard_resp.ok
    assert wildcard_resp.status in (400, 401, 403)

    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="read",
        label=f"E2E F17 Crossline {unique_tag}",
    )

    crossline_targets = ("3", "c7", "10", "c1", "nonexistent-person-e2e-xyz")
    messages: set[str] = set()
    for target_id in crossline_targets:
        resp = agent_client.call_tool_http(handle.connection_key, "get_person", {"id": target_id})
        msg = _http_refused(resp, f"get_person({target_id})", statuses=(422,))
        assert_no_secret_leak(resp)
        messages.add(msg)
    assert len(messages) == 1, f"Expected identical uniform refusal across crossline/missing IDs, got {messages!r}"

    # Verify list tools never return crossline IDs invisible to ibo ("2")
    invisible = SEEDED_FIXTURES["crossline_isolation"]["invisible_to_ibo"]
    forbidden_ids = set(invisible["team_ids"]) | set(invisible["contact_ids"])

    team_res = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "list_team"), "list_team")
    assert forbidden_ids.isdisjoint({r["id"] for r in team_res.get("team", [])})
    assert_no_secret_leak(team_res)

    cust_res = _mcp_ok(
        agent_client.mcp_call_tool(handle.connection_key, "list_customers", {"mine_only": False}),
        "list_customers",
    )
    assert forbidden_ids.isdisjoint({r["id"] for r in cust_res.get("customers", [])})
    assert_no_secret_leak(cust_res)

    # Audit log is strictly own-only: even workspace leader ("1") cannot see ibo ("2")'s audit rows
    ibo_audits = ibo_sess.list_agent_audit(handle.connection_id, limit=20)
    assert len(ibo_audits) >= len(crossline_targets)
    assert_no_secret_leak(ibo_audits)

    leader_audits = leader_sess.list_agent_audit(handle.connection_id, limit=20)
    assert leader_audits == []


@pytest.mark.tier2
@pytest.mark.feature("F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f17_t2_pairing_single_use_replay_move_boundaries_and_bad_check_in(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Single-use pairing replay (403, max 1 attempt), move_pipeline_card & log_check_in guards, instant revoke."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")

    pairing = ibo_sess.create_agent_pairing("write")
    assert isinstance(pairing.data, dict) and pairing.data.get("code")
    code = str(pairing.data["code"])

    first_pair = agent_client.pair(code, f"E2E F17 SingleUse {unique_tag}")
    assert first_pair.status == 201 and isinstance(first_pair.body, dict)
    conn_obj = first_pair.body["connection"]
    handle = agent_client.track_connection(
        AgentConnectionHandle(
            connection_id=str(conn_obj["id"]),
            connection_key=str(first_pair.body["connection_key"]),
            access=str(conn_obj["access"]),
            label=str(conn_obj["label"]),
            owner_persona="ibo",
            _session=ibo_sess,
        )
    )

    # Single replay attempt (strictly 1 failed /pair across the suite to stay far below 8/10m cap)
    replay = agent_client.pair(code, f"Replay {unique_tag}")
    assert replay.status == 403

    # Non-owner revoke refused (404/PT404) and key keeps working
    bad_revoke = leader_sess.revoke_agent_connection(handle.connection_id, raise_for_status=False)
    assert not bad_revoke.ok
    assert bad_revoke.status == 404 or bad_revoke.error_code == "PT404"
    _http_ok(agent_client.call_tool_http(handle.connection_key, "whoami"), "whoami(after bad revoke)")

    contact_id: str | None = None
    try:
        added = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {"name": f"MoveGuard {unique_tag}"},
            ),
            "add_prospect",
        )
        contact_id = _extract_id(added, "prospect", "person")

        # move_pipeline_card refuses registered, team members, and unknown columns
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "move_pipeline_card",
                {"person_id": contact_id, "to_column": "registered"},
            ),
            "move_pipeline_card(registered)",
            statuses=(422,),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "move_pipeline_card",
                {"person_id": "4", "to_column": "first_meeting"},
            ),
            "move_pipeline_card(team member)",
            statuses=(422,),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "move_pipeline_card",
                {"person_id": contact_id, "to_column": "unknown_column_xyz"},
            ),
            "move_pipeline_card(bogus col)",
            statuses=(400, 422),
        )

        # log_check_in refuses self, future date, and pre-2000 date
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "log_check_in",
                {"person_id": "2", "note": "Self check-in"},
            ),
            "log_check_in(self)",
            statuses=(422,),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "log_check_in",
                {"person_id": contact_id, "date": "2099-01-01", "note": "Future"},
            ),
            "log_check_in(future)",
            statuses=(400, 422),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "log_check_in",
                {"person_id": contact_id, "date": "1999-12-31", "note": "Too old"},
            ),
            "log_check_in(pre-2000)",
            statuses=(400, 422),
        )

        # Owner revoke immediately cuts off key on both HTTP and MCP
        ibo_sess.revoke_agent_connection(handle.connection_id)
        assert agent_client.call_tool_http(handle.connection_key, "whoami").status == 401
        assert (
            agent_client.mcp_raw(
                handle.connection_key,
                {"jsonrpc": "2.0", "id": 7, "method": "ping"},
            ).status
            == 401
        )
    finally:
        _cleanup_person(ibo_sess, contact_id, mover_sessions=(leader_sess,))
