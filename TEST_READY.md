# E2E Test Suite Ready (`TEST_READY.md`)

- **Status**: **READY** (Phase 3 Whole-Track Gate **PASS** — Unanimous 5/5 Verification Wave GREEN)
- **Published**: `2026-12-06T05:27:00Z`
- **Branch**: `unified-contacts` (local only)
- **Authoritative Harness & Runbook**: `TEST_INFRA.md`
- **Coverage Scope**: All **18 features (`F1`–`F18`)** from `PROJECT.md § Feature Inventory`, including confirmed **A1–A5** (Connected Agent 3-level live-editable access, full-parity manage/delete tools, 4-hour max time-boxed downline write/delete grant, and reversible Contact Archive preserving historical sales/PV) and the confirmed `2026-12-06T03:03:03Z` **`F16` Settings `"Admin tools"` UI removal** requirement.

---

## 1. Suite Totals & Threshold Verification

Verified independently via `/opt/pyenv/shims/python tests/e2e/run.py --tier all --mode supabase --summary --check-thresholds` (**EXIT `0` — `Threshold check: PASS`**):

| Tier | Marker | Required Minimum | Delivered (`--mode supabase`) | Dual-Mode (`--mode local`) | Status |
|---|---|---:|---:|---:|---|
| **Tier 1 — Feature Coverage** | `@pytest.mark.tier1` | `>= 5` / feature & `>= 90` total | **106** (`5..8` per feature) | 47 | **PASS** |
| **Tier 2 — Boundary & Corner Cases** | `@pytest.mark.tier2` | `>= 5` / feature & `>= 90` total | **109** (`5..9` per feature) | 47 | **PASS** |
| **Tier 3 — Cross-Feature Pairwise** | `@pytest.mark.tier3` | `>= 25` total | **32** (all `>= 2` features) | 6 | **PASS** |
| **Tier 4 — Real-World Journeys** | `@pytest.mark.tier4` | `>= 10` total | **13** (all `>= 2` features) | 3 | **PASS** |
| **Total Feature E2E Suite (`--tier all`)** | `tier1..tier4` | `>= 215` | **260** (100% pairwise disjoint) | **103** | **PASS** |
| **Harness Self-Checks (`--tier infra`)** | `@pytest.mark.infra` | Strictly disjoint from `tier1..4` | **25** (`25/25` PASS live) | **25** (`25/25` PASS) | **PASS** |
| **Grand Total Collected** | all markers | — | **285** (`0` overlaps, `0` warnings) | **128** | **PASS** |

- **Cross-Cutting Coverage**: `@mobile` (`375×812`) = `22` tests, `@visual` (Light/Dark/Glass CSS token checks) = `41` tests, `@agent` (HTTP/MCP 2.0/OAuth 2.1) = `41` tests, `<Sensitive>` PII DOM redaction assertions = `56+` tests, zero-console-error & zero-horizontal-overflow checks throughout.
- **Brand Neutrality & Opaque-Box Purity**: `0` brand/product name leaks across all `27` files (`TEST_INFRA.md` + `26` files under `tests/e2e/**`), `0` `src/` imports, `0` React/Zustand internals, `0` `service_role`/`sb_secret_` bypasses, `0` `pytest.skip`/`xfail`/placeholders, `ruff check --no-cache tests/e2e/` = `0` errors.

---

## 2. Per-Feature Coverage Matrix (`F1`–`F18`)

| Feature | Summary | Tier 1 (min 5) | Tier 2 (min 5) | Tier 3 Refs | Tier 4 Refs | Total Refs |
|---|---|---:|---:|---:|---:|---:|
| **F1** | Unified `public.people` schema, Contact Archive (`A5`) & `list_entries` retirement | 6 | 6 | 8 | 5 | 25 |
| **F2** | DB parity, personal/team goals (`1..9999`), recursive visibility, revisit rules & privilege boundaries | 5 | 5 | 2 | 0 | 12 |
| **F3** | Unified People List (`/people`) with `Contacts` \| `Team (IBOs)`, A/B/C, heat, LTV, Monthly Avg Spend & Archived view | 5 | 6 | 8 | 10 | 29 |
| **F4** | Unified Person Profile (`/people/$id`) merging Customer tab, purchases, Archive/Restore & no manual `Joined` date | 5 | 5 | 9 | 10 | 29 |
| **F5** | Dual-mode data layer, remote sync, Archive PV preservation, Growth Path `saleSellerId`/`businessKids` & unlocks | 5 | 5 | 6 | 2 | 18 |
| **F6** | `public.upline_privacy` RLS enforcement (`contacts_access`, `sales_access`, `recruiting_access`) | 6 | 6 | 7 | 2 | 21 |
| **F7** | `downline_monthly_sales_totals()` RPC & Growth Path PV exactness under `totals_only` (incl. archived contacts) | 6 | 6 | 4 | 3 | 19 |
| **F8** | Settings `UplinePrivacyCard` ("What your upline can see") plain non-techy UI toggles | 6 | 6 | 4 | 2 | 18 |
| **F9** | Merged ultra-clean Unified Pipelines (`/pipeline`: Customer\|Recruiting, Whole Team\|Just You\|`person:<id>`, Board\|List) | 6 | 6 | 9 | 11 | 32 |
| **F10** | Adaptive Team & Personal Goal Header (both pipelines, inline edit `1..9999`, downline goal inspection) | 6 | 6 | 2 | 2 | 16 |
| **F11** | Inline Milestone Conversions (`MIN_SAMPLE=10` `–`) + Interactive Hotspots Breakdown popover/drawer | 6 | 6 | 2 | 3 | 17 |
| **F12** | Pipeline Board columns (`Not contacted yet`, always-visible `Ready to revisit`), token heat glow, `+` picker & List view | 6 | 6 | 13 | 9 | 34 |
| **F13** | "Take off the board" outcome & revisit timer flow (`Not now`/`Referral source`/`Not interested`/`Do not contact`, `500` char note) | 6 | 6 | 3 | 3 | 18 |
| **F14** | Team Map animated 3-option screen-space radial pie menu (`/mindmap` → Profile / Customer pipeline / Recruiting pipeline) | 6 | 6 | 2 | 2 | 16 |
| **F15** | Admin-only Feedback Inbox (`/settings/feedback` restricted to `app_admins`) + regular `/inbox` inline reply thread | 6 | 6 | 3 | 1 | 16 |
| **F16** | Navigation & UI cleanups (`Personal`, unified `Pipelines`, legacy redirects, form cleanups & `/settings` `"Admin tools"` removed) | 6 | 7 | 8 | 4 | 25 |
| **F17** | Existing 26 Agent Connector tools unified-contacts, Archive exclusion & `upline_privacy` parity | 6 | 6 | 5 | 3 | 20 |
| **F18** | Connected Agent Delete Permissions (`A1`–`A5`: 3-level live access, full-parity delete/manage, 4h downline grant, Archive/Restore, safety floor) | 8 | 9 | 6 | 3 | 26 |

---

## 3. Complete Suite File Inventory (`TEST_INFRA.md` + `26` Files Under `tests/e2e/**`)

### Harness & Runner (`14` files under `tests/e2e/` + `TEST_INFRA.md`)
- `TEST_INFRA.md` — Authoritative harness reference, frozen §6 API (`165/165` signature parity), demo personas, GoTrue budget, and M6 Phase 1 runbook.
- `tests/e2e/__init__.py`, `tests/e2e/pytest.ini`, `tests/e2e/run.py`, `tests/e2e/conftest.py`
- `tests/e2e/helpers/{__init__.py, config.py, personas.py, browser.py, sensitive.py, app_driver.py, supabase_opaque.py, agent_client.py, brand_guard.py}`
- `tests/e2e/test_harness_selfcheck.py` — `25` `@pytest.mark.infra` harness self-checks (real headless Chrome + loopback GoTrue/MCP/PostgREST + live 27-file `brand_guard` scan).

### Requirement-Driven Opaque-Box E2E Test Modules (`12` files — `260` tests)
1. `tests/e2e/test_contacts_foundation.py` — `32` tests (`F1` 6+6, `F2` 5+5, `F5` 5+5)
2. `tests/e2e/test_people_and_profile.py` — `21` tests (`F3` 5+6, `F4` 5+5)
3. `tests/e2e/test_upline_privacy.py` — `36` tests (`F6` 6+6, `F7` 6+6, `F8` 6+6)
4. `tests/e2e/test_feedback_inbox_nav.py` — `25` tests (`F15` 6+6, `F16` 6+7 incl. `/settings` no-`"Admin tools"` check)
5. `tests/e2e/test_unified_pipelines.py` — `36` tests (`F9` 6+6, `F10` 6+6, `F11` 6+6)
6. `tests/e2e/test_pipeline_board_revisit.py` — `24` tests (`F12` 6+6, `F13` 6+6)
7. `tests/e2e/test_team_map_pie_menu.py` — `12` tests (`F14` 6+6)
8. `tests/e2e/test_agent_connector.py` — `12` tests (`F17` 6+6)
9. `tests/e2e/test_agent_delete.py` — `17` tests (`F18` confirmed A1–A5: 8+9)
10. `tests/e2e/test_tier3_pairwise.py` — `26` Tier 3 pairwise tests (`F1`–`F17`)
11. `tests/e2e/test_tier4_journeys.py` — `10` Tier 4 real-world user journeys (`F1`–`F17`)
12. `tests/e2e/test_agent_delete_scenarios.py` — `9` `F18` A1–A5 & Archive scenarios (`6` Tier 3 + `3` Tier 4)

---

## 4. Exact Execution Commands for Final Milestone (M6 Phase 1)

See `TEST_INFRA.md § 8` for full setup details (local Supabase `npm run db:reset`, Vite dev server on `http://127.0.0.1:5173`, and local Agent Edge Function on `http://127.0.0.1:54321/functions/v1/agent`).

### Pre-Flight Verification (No DB Mutation)
```sh
ruff check --no-cache tests/e2e/
/opt/pyenv/shims/python tests/e2e/run.py --tier infra -v
/opt/pyenv/shims/python tests/e2e/run.py --tier all --mode supabase --summary --check-thresholds
```

### Full-Stack Execution (Tiers 1 → 2 → 3 → 4 Sequentially Against Local App + Supabase)
With shared `supabase_client` → `app_session` GoTrue `localStorage` session seeding (`conftest.py`), worst-case GoTrue sign-ins are **`<= 24`** across all 4 sequential processes (`7 + 7 + 5 + 5 <= 30 / 5 min`) or **`<= 7`** in a single `--tier all` invocation:

```sh
# Option A: Sequential Tier-by-Tier Gate Execution (<= 24 GoTrue sign-ins total)
/opt/pyenv/shims/python tests/e2e/run.py --tier 1 --mode supabase --base-url http://127.0.0.1:5173 -v
/opt/pyenv/shims/python tests/e2e/run.py --tier 2 --mode supabase --base-url http://127.0.0.1:5173 -v
/opt/pyenv/shims/python tests/e2e/run.py --tier 3 --mode supabase --base-url http://127.0.0.1:5173 -v
/opt/pyenv/shims/python tests/e2e/run.py --tier 4 --mode supabase --base-url http://127.0.0.1:5173 -v

# Option B: Single-Process Full Suite Execution (<= 7 GoTrue sign-ins total)
/opt/pyenv/shims/python tests/e2e/run.py --tier all --mode supabase --base-url http://127.0.0.1:5173 -v

# Fast Local Demo UI Subset (103 dual-mode tests, 0 Supabase calls)
/opt/pyenv/shims/python tests/e2e/run.py --tier all --mode local --base-url http://127.0.0.1:5173 -v
```

---

## 5. Independent Verification & Forensic Audit Sign-Off

All 5 independent Phase 3 Iteration 2 Verification Wave agents unanimously passed after final edits:

| Verifier | Role | Verdict | Verified Highlights |
|---|---|---|---|
| `auditor_e2e_track_2` | Forensic Auditor (Intermediate Track Audit) | **`VERDICT: CLEAN`** | `285/285` tests AST/semantically audited (`0` cheating, `0` placeholders/skips/mocks/duplicates, `0` `src/`/`service_role`/brand/cache leaks); `ruff` EXIT `0`, `--tier infra -v` `25/25` PASS, `--tier all --mode supabase --summary --check-thresholds` PASS, `--tier all --mode local --summary` EXIT `0`. |
| `reviewer_e2e_track_2a` | Primary Whole-Track Reviewer | **`APPROVE`** | All 10 CLI/lint/compile/infra/partition/hygiene checks PASS (`25/25` infra in default & poisoned local mode; exact `106+109+32+13=260` disjoint partition). |
| `reviewer_e2e_track_2b` | Secondary Whole-Track Reviewer | **`APPROVE`** | All 6 remediation fixes verified line-by-line; `165/165` `TEST_INFRA.md § 6.1–6.9` signature parity (`0` mismatches); `0` brand leaks across `27` files. |
| `challenger_e2e_track_2a` | Chrome, GoTrue & AST Challenger | **`CONFIRMED`** | Live headless Chrome `20/20` Item 2 scenarios (`TRAP [E1]` & `[E2]` PASS; `18/18` broken fail loudly); real `@supabase/supabase-js` `getSession()` `0` network calls; `4,753/4,753` AST signatures, `708` regexes, `133` V8 JS snippets, `285/285` `-W error` zero warnings. |
| `challenger_e2e_track_2b` | RLS Torture, CLI & Hygiene Challenger | **`CONFIRMED`** | Stateful PostgREST RLS torture test across all 5 E2E-D modules (`0` orphaned moves across `51` `_cleanup_person` sites & `17/17` privacy-reset-before-cleanup); CLI matrix & 4 synthetic off-by-one threshold suites PASS; 7-persona Chrome GoTrue probe exact `7` POSTs (`24 <= 30` 4-process budget); zero caches/stray files. |

### Implementation Notes Observed During E2E Authoring (For M3 / M6 Awareness)
- **`src/modules/feedback/FeedbackPage.tsx` `<Sensitive>` Coverage**: Existing `outcome-reason` and `feedback-reply` `<Textarea>` elements lacked `{...sensitive("message")}` prior to M3; our `F15` E2E tests enforce `AGENTS.md` redaction on those fields so M3/M6 verifies they are marked.
