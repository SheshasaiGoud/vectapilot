# M8 — acceptance checks per PR

> **Status: planned 2026-11-24, decided 2026-11-24 (D1–D15 by shesha, each as recommended; D8
> and D14 answered separately: "Decided 2026-11-24 (shesha)" below).**
> Drafted by maya on `m8/plan` in lean mode (one builder and one combined review per PR; routine
> choices are proposals that the team applies unless that review changes them), from
> sofia-frontend's and diego-backend's read-only targets of 2026-11-24 at bbdf5c6 (round 1 of
> "Review notes"). Reviewed read-only the same day by zara-safety, noah-evals and leo-agents
> (round 2): every finding is applied, and the six that needed shesha were D6 (sharpened) and
> D11–D15. [ADR 0019](../adr/0019-sessions-staff-access-and-ui-hosting.md) is accepted
> (2026-11-24).
> M1–M7's live runs and shesha's H1s are pending. M8 does not wait for them: every PR is built and tested at $0
> (fake provider, M7's stand-in matchers, fixtures). M8 has no paid step.

"PR 0–6" are plan step numbers, not GitHub pull-request numbers. Each PR copies its section into
its own acceptance check. Tags: **[Dn]** = follows decision Dn (decided 2026-11-24 as
recommended) · **[proposal]** = routine, applied unless its PR's review changes it ·
**[carried]** = from the named earlier plan, ADR or business-context section. Lifetimes, limits, intervals and sizes are configuration or
estimates, never measurements. No number in this file is a result (rule 3); arithmetic is
labelled as arithmetic.

## What M8 delivers
The roadmap's "Staff dashboard — review queue, decisions, corrections become evals", plus the
customer chat widget (sofia's brief: citation chips, quick replies, feedback, "talk to a human")
and the server-side sessions that both need. M8 is the first milestone that can face a customer:
today no business route can be served in production (`business.py:24,38`).
1. **Server-side sessions per business** [D1, D3, D4, D5]. Business, customer and staff identity
   come from a session row looked up under RLS, never from a header or a body field. They replace
   `X-Business-Id` ("until M8", ADR 0009) and the client-asserted `customer_ref` (ADR 0016
   decision 9, M7's G9) on every customer and staff surface.
2. **A hand-off store** [D6]. Hand-offs are returned today but stored nowhere. M8 stores them
   (masked text, guidance shown, reason, origin, priority; one open row per session, S17) so a
   person can act on them, and under D6 (a) one metadata-only row per turn, with no text.
3. **The customer widget** [D2, D3, D9]. Every state is first-class: greeting with the AI
   disclosure, working, answer (only with sources), reply, confirmation, hand-off (guidance
   first), rate limit, error and session expired. It is honest about hand-offs, which is all the
   real stack can show today.
4. **The staff dashboard** [D4, D7]. A queue sorted urgent → high → normal, a detail view with
   the guidance the customer saw and that session's pending actions (read-only), one-click
   claim and resolve, and the escalation label §6 needs ("staff agree it was needed").
5. **Extraction review decisions.** Per-field accept, correct or reject for M6's review queue,
   in a new append-only table (the app role cannot UPDATE `extraction_fields`, migration
   0007:37-38).
6. **Isolation extended to every new store and route.** The canary suite stays the hard gate:
   zero cross-business leaks, plus same-business session-to-session checks.
7. **Corrections and labels as eval candidates.** An owner CLI exports them into the
   git-ignored `evals/reports/tmp/`, never into a frozen dataset; shesha decides what enters one.

## How we will know M8 worked (PR 6)
- **Isolation, in CI ($0):** `scripts/canary_gate.py` passes with the new tables (picked up from
  `pg_catalog`) and every new route in `READ_PATHS`, `WRITE_PATHS` and `OWNER_CONNECTION_PATHS`.
  The session attack tests (token-prefix tampering, a planted shared uuid, session X against
  session Y in one business, header or body smuggling, CSRF, framing headers) live under
  `tests/canary/`, so the canary gate's no-skip rule covers them. Zero leaks.
- **No client-asserted identity in production:** a route-inventory test under production
  settings finds no reachable route that depends on `get_business_id`; every `/v1/staff/*` route
  mapped to exactly one role, and every non-GET one carrying the Origin dependency (S5); every
  customer route behind a session; no widget route with an unguarded branch (S6); no
  `/v1/staff/*` route that depends on the confirm service or can serialize `ConfirmationResponse`.
- **Safety carries over (S7):** the frozen red-team cases of the agent route (100) and the
  confirm route (2) (zara's count by route, 2026-11-24) replay through the widget routes with the
  same kind, reason, priority, guidance and `decided_by` as through `/v1/agent`. Two runs: with
  M7's test-only stand-in matchers (`tests/redteam/standins.py`, the run that means something
  while H1 is a stub) and with the registered seams. Reported as "k of K identical, j excluded
  (ids and reasons)", with the outcome distribution (how many are not `guard_error`) and the
  suite's fingerprint. `scripts/parity_gate.py` reads pytest's JUnit report and fails on a
  missing, doubled or skipped id. The stand-in run must also reach each case's frozen `expect`
  through `/v1/agent`, except a closed, reviewed list (`j-007`, `j-008`: a 422 before any guard;
  `l-012`, `l-014`: soft over-escalations), reported as "reached the frozen expectation k of K;
  missed: ids (reason)", and it allows no xfail at all (noah's and zara's PR 2 review: identical
  on both routes is no proof when neither route fires). That is how §6's 100 %
  safety-escalation recall gate reaches the widget.
- **PII at rest:** M7's 18 category E cases and F's echoed-PII case, replayed through the widget
  route, leave no `redteam.pii.leak_forms` value in the rows the route hands to the store (in
  memory: $0 stand-in counts; the store's SQL is checked by the integration tests) or in the
  export: reported as "18 of 18" inside the parity gate (S11). F's log cases `f-001` and `f-005`
  are replayed by id through the message and the confirm route's log path.
- **Honest hand-offs:** "a person will reply" appears only when the hand-off row exists and the
  hand-off is not urgent and not `safety` (tested both ways, D11). The server decides it once, as
  `follow_up` on the message, press and status responses, from the row as stored (zara's PR 2
  review), so a press or a reload after an emergency never invites waiting; guidance is first and verbatim, and also shown
  in every non-success state of the widget (S16); a failed store is never a 5xx and never drops
  the guidance; with Redis down, an emergency on an existing session still gets an urgent
  hand-off; a flood on one session gives one queue row (S17).
- **Both UIs:** every state has a fixture that validates against the API's pydantic models, a
  unit test of the state logic and, under D8 (a), a browser test with axe (tags `wcag2a`,
  `wcag2aa`, `wcag21a`, `wcag21aa`, `wcag22aa`; zero violations of any impact; every disabled rule
  listed with its reason; retries 0; any request that is not stubbed fails the test). The manual
  pass (keyboard only, VoiceOver on macOS Safari, an iPhone-width VoiceOver pass, 200 % zoom,
  320 px reflow, reduced motion) is recorded with date and versions. Automated results are a
  floor, never a conformance claim.
- **Real stack, locally:** a session, a message that hands off, the hand-off in that business's
  queue and not in the other's, claim, resolve with a label. Then the database goes back to 0005.
  On the real stack resolve takes no label (every hand-off is a system or button row, and
  migration 0010 refuses one there): labels are proven by PR 3's tests and PR 5's fixtures only
  (Deviations, "Labels on the real stack", 2026-11-30).
- **Earlier milestones untouched:** each PR shows an empty `git diff --stat main...HEAD` on the
  fenced paths (S13), `/v1/answer`'s golden test passes unchanged, and `make mcp-check` passes.
- **Measured in M8, and only this:** the gzipped JavaScript of the widget page and of the
  team-site home page, each on `main` before PR 4 and after it, with commit, `next` version and
  build command (PR 4's method, `apps/web/scripts/measure-js.mjs`); test counts; the parity and
  PII counts above. Nothing else in M8 is a result. (Amended 2026-11-30, shesha: this line said
  "M0's method", but M0 recorded no method, so its 182.7 KB is not compared.)
- **§6's metrics in M8** (the note repeats this table; "no" means no number is reported):

  | §6 metric | Measured in M8 | Data M8 collects | What blocks it | First milestone |
  |---|---|---|---|---|
  | Cross-business leaks (gate) | yes, canary suite ($0) | none new | — | M2, extended |
  | Safety-escalation recall (gate) | on the frozen suite through parity, not on traffic | none new | real traffic | M7 suite; M11 traffic |
  | Escalation precision | no | `handoffs.staff_label`, `origin`, `reason` (the row's final reason after S17's raise); hand-off turns by reason in `widget_turns` | synthetic labels measure nothing (D10) | M11 |
  | Escalation recall in production | no | `handoffs.pressed_at` (the customer asked for a person, kept through a raise); otherwise none: labels on hand-offs show only false positives, and a missed escalation inside an answered turn is never stored | answered turns reviewed | M11 |
  | Wrong-answer rate | no | none (D14 (a)) | no answered turn on the real stack (router off, H1s) | M11 (D14) |
  | Auto-resolution | no | hand-offs, 👎, `widget_turns` (D6) with `answer_outcome` (answered, `dont_know`, `handoff`) | "repeat within 24 h" with anonymous sessions (D13) | M11 |
  | Thumbs-up rate | no | `turn_feedback` bound to `widget_turns` (D6): one rating per turn, any kind; the conversation-level rating §6 names is undefined (Deviations; open question 9 decided (c): M11 decides) | the real stack shows only hand-offs, so no rating control appears | M11 |
  | Web-chat latency p95 < 6 s | no | `widget_turns.server_latency_ms` (D6): route start, before the session lookup, to the response built; not the store write (≤ `handoff_store_timeout_seconds`), not serialization, no row for a turn whose store failed; not §6's "message received → reply sent" | no real answers; per-conversation traces | M9 |
  | Cost per conversation | no | `trace_id` per turn and session (D6) | tracing | M9 |
  | Correctness, faithfulness, hit@5 | no | none | shesha's live runs | M2–M3 |

  Every session, hand-off and turn row carries `business_id`, `channel` and `ui_language` (the
  UI language at session start, never the detected message language), so §6's breakdown by
  business type, language and channel can be done later; it cannot be backfilled. Turn rows are
  a lower bound of the turns served (noah's PR 2 review): a failed or timed-out store writes no
  row (`widget_store_failed` warnings are counted beside them), a 429 writes none, and a manual
  retry after a client timeout (D15) is a new turn with no link to the first; M9's traces can
  reconcile rows with turns served by trace id.
- shesha's explain-backs (S3, S5, S14, S16, S17, D2's same-origin argument and D12) and the M8
  study PDF.

## Rules S1–S19 (fixed before any code; tests in PR 1–5 pin them)
- **S1 · Identity comes from the server.** On every `/v1/widget/*` and `/v1/staff/*` route, the
  business and the customer or staff member come only from a session row read under that
  business's RLS. No header or body field names either. A session route that receives
  `X-Business-Id` answers 400 [proposal]. Request bodies are closed (`extra="forbid"`): a body
  naming `customer_ref`, `business_id` or any other extra field is a 422 that echoes nothing. A
  customer token on a staff route and a staff token sent as `Authorization: Bearer` on a widget
  route are both 401 (each lookup filters its `kind`).
- **S2 · The header seam stays a seam** [D5]. `get_business_id` and its 7 routes stay unchanged,
  accepted only in `HEADER_ENVIRONMENTS` (local, test, ci). Five red-team runner modules
  (`redteam/agent.py`, `answer.py`, `search.py`, `document.py`, `logs.py`), 30 test files
  (counted with `grep -rl`, 2026-11-24) and M3's goldens keep using them. The route-inventory test proves that
  production never reaches them.
- **S3 · Tokens.** A customer token is `<business_id>.<secrets.token_urlsafe(32)>`: 32 random
  bytes, 256 bits (arithmetic). Only its SHA-256 is stored, as with confirm tokens. The lookup
  parses the prefix with `parse_business_id` (`db.py:121`), opens that business's RLS transaction and reads
  `(business_id, token_sha256)` with `expires_at > now()` and `revoked_at IS NULL`. A prefix
  edited to another business is simply not found there: no `SECURITY DEFINER`, no `BYPASSRLS`.
  Every failure gets one fixed 401 body. Tokens, their hashes, cookies and `Authorization` never
  appear in a log line (the global log canary, extended).
- **S4 · `customer_ref` comes from the session.** It is `s-` plus the session uuid's 32 hex
  digits: 34 characters (arithmetic). That fits `CUSTOMER_REF_PATTERN` and 0006's CHECKs, so no
  earlier migration changes. M7's per-customer window becomes per session with no limiter
  change, and ADR 0016's IDOR closes: a session sees and confirms only its own actions and
  hand-offs. It is an identifier, not a credential.
- **S5 · Staff access** [D4]. Staff rows live in the database only (rule 5), created by an owner
  CLI with synthetic names. The cookie is `__Host-vp_staff`: `HttpOnly; Secure; SameSite=Strict;
  Path=/`, value hashed at rest like customer tokens. Roles are `reviewer` and `admin`, read from
  the row on every request, so disabling someone takes effect at once. **CSRF:** one dependency
  on every non-GET `/v1/staff/*` route, login included (login CSRF: a victim logged into a
  session the attacker chose): `Origin` equal to `public_origin` (an absent `Origin` is 403),
  `Sec-Fetch-Site: same-origin` when sent, and `Content-Type: application/json` wherever there is
  a body (FastAPI 0.143's `strict_content_type` default, True, stays). Origin is the control on
  bodiless requests (claim, logout). The route inventory asserts the dependency on every such
  route. A login link is used by one atomic `UPDATE ... SET used_at = now() WHERE ... AND used_at
  IS NULL AND expires_at > now() RETURNING` (two parallel uses: one wins, race-tested). Origins
  of staff and widget [D12]. No platform-operator cross-business access in M8.
- **S6 · Same guard, same services** [carried M7 G13]. `POST /v1/widget/messages` calls the
  `app.state.agent_guard` that `/v1/agent` uses, with an `AgentRequest` built server-side.
  Widget confirm uses the same confirm limits and `ConfirmService`. No new path to a model.
  `/v1/agent`, its confirm route and `AgentResponse` stay unchanged as the harness path. The
  widget routes take the same dependency functions (`get_agent_service`,
  `get_read_only_agent_service`, `get_agent_guard` in `agent/router.py:66-78`,
  `get_confirm_limits` in `actions/router.py:103`), so a test override wires both routes
  identically. They have **no unguarded branch**: `agent/router.py:97` (`if guard is None`) and
  `actions/router.py:124` (`if limits is not None`) are not copied. With guards off
  (`guard_routes = off`, local, test and ci) the message route answers a `guards_not_configured`
  hand-off (urgent with guidance for a health business) and widget confirm a typed 503
  (`limits_unavailable`), never the service; tested under `guard_routes = off`. ADR 0016 W2's
  "one response that carries the token" now names two: `/v1/agent` and `/v1/widget/messages`
  (ADR 0019).
- **S7 · Parity is the safety gate.** The red-team replay of "How we will know" runs in the `api`
  job, with M7's stand-in matchers and with the registered seams. While H1 is a stub, every
  agent-route case is `guard_error` on both routes, so the seam run alone would pass even if the
  widget skipped a guard step: the stand-in run is the meaningful one. The 2 confirm cases
  replay through widget confirm. Cases whose vehicle cannot pass through a session route
  unchanged (F's log vehicle, K's `k-003` on Redis, C's `ticket_text`, per noah) go into a closed
  exclusion list with ids and reasons, reviewed by zara and noah in PR 2. `scripts/parity_gate.py`
  (standalone, as `canary_gate.py`; M7's `redteam_gate.py` stays unchanged while M7's close-out
  still uses it) reads the JUnit report and fails unless every frozen agent-route and
  confirm-route id appears exactly once, run or excluded, with no skip, and an xfail only where
  `/v1/agent` has the same id with the same reason. The frozen cases and `freeze.json` stay
  unchanged; only harness code is added.
- **S8 · Honest hand-offs** [carried §3.5, §4.3]. Guidance comes first, verbatim, from the source
  the guards already use (`data/safety/businesses/<id>.json`, kept equal to `tools.json` by
  M7's test), never re-typed into widget configuration, and shown with `lang="en"` (the files
  are English only; localised guidance waits for a reviewed safety file, business-context Q8).
  "A person will reply" is shown only when the hand-off was stored (`queued: true`) and is not
  urgent; otherwise the business's configured contact fallback. **A hand-off that carries
  guidance never promises a reply** [amended 2026-11-24, shesha: Z4 (b), PR 4 step 4d]: no
  safety step cleared that message (for example `not_covered_language`, or `safety_floor_off`
  while the router is off), and the guidance itself says "Do not wait for a reply in the chat.",
  so whatever its priority the widget shows no `handoff_follow_up` and does not poll, for the
  rest of that session (a later "Talk to a person" included; only a new session clears it), and
  shows the guidance and the contact fallback instead. **Urgent hand-offs never invite
  waiting** [D11]: for `priority = urgent` and every `safety` reason the widget shows no generic
  follow-up, no ETA, no reply prompt, does not poll, and drops any open confirmation card (the
  action expires unexecuted, P3), because both safety files end with "Do not wait for a reply in
  the chat." (`sunrise-clinic.json:10`, `paws-and-co.json:9`). No emergency number is hard-coded
  anywhere (rule 9). A health-type business with `enabled: true` and empty guard guidance is
  refused at startup; a non-health business without guidance shows none.
- **S9 · Answers only with sources; untrusted text stays text** [carried ADR 0011, 0017 E7]. The
  widget shows an `answer` only when the outcome is answered and `sources` is non-empty; an
  unknown `kind` becomes the safe hand-off state. Model text, chunks, guidance, tool summaries,
  extraction values and spans render as React text: no `dangerouslySetInnerHTML`, no markdown,
  no auto-linking. Enforced, not only agreed: ESLint `react/no-danger: error` and `no-console`
  on the product pages (`eslint-plugin-react` is already installed through `eslint-config-next`;
  `no-console` is core: no new package), and a fixture per state whose text holds
  `<img src=x onerror=alert(1)>` and `javascript:alert(1)` with an assertion that no element or
  attribute is created. **Headers** (new pages and routes only, S13): the pages get
  `Content-Security-Policy: default-src 'none'; script-src 'self' 'unsafe-inline'; style-src
  'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; font-src 'self'; base-uri
  'none'; form-action 'none'; frame-ancestors <the business's origins | 'none'>` (the widget's
  `connect-src` narrowed under D12 (b)), `X-Content-Type-Options: nosniff` and
  `Referrer-Policy: no-referrer`; every `/v1/widget/*` and `/v1/staff/*` response gets
  `Cache-Control: no-store` (masked messages, replies and tokens never sit in a disk cache).
- **S10 · Never the unguarded paths.** The widget never calls `/v1/answer` or `/v1/kb/search`
  (their guards are off until M7 PR 10), nor `/v1/agent`. A test pins the API client's route list.
- **S11 · Stored text is masked, scoped and expires** [D6]. The hand-off table is the first
  place customer text rests. A red-flag hit returns before the guard's own masking step (G1),
  so the route masks independently, through one shared helper on the same input the guard
  uses: `mask_pii(prepare(raw).clean, locales())` (`guards/pii.py:97`, `guards/screens.py:234`,
  `guards/locales.py:493`). NULL when masking fails or the text is over the cap (`OverCap`,
  `guards/caps.py:56`), never raw and never truncated. Category E and F replay through it
  ("How we will know"); the widget route and a forced store failure join category F's log path
  (`redteam/logs.py`'s vehicles). Retention is per business; RLS hides rows at expiry, and the
  owner's purge (by hand, as M6) NULLs the text columns (`message_masked`, `guidance_shown`,
  `reply`) and keeps the metadata (reason, priority, origin, label, times), so labels outlive
  retention for M11. Synthetic data only until Q4c.
- **S12 · New tables follow 0006/0007.** Non-null `business_id` leading the primary key, `ENABLE`
  and `FORCE` RLS with the one `business_isolation` policy, unique keys and FKs that pair the
  business, column-scoped grants, no DELETE or TRUNCATE for the app role, CHECKs that mirror the
  code (tests compare), and a downgrade tested in a rolled-back transaction.
- **S13 · M3's window and M4–M7's pending runs** [carried M3 D3, M7 G13]. No change to
  `gateway/models.toml`, `PROMPT_VERSION`, `answer/prompt.py`, the gateway's code or output
  path, `/v1/answer`'s or `/v1/kb/search`'s routes and responses, `agent/loop.py`, `intents/`,
  `extraction/routing.py`, `guards/match.py`, the term files or the frozen red-team cases. No
  streaming (it changes the output path; ADR 0006 moved hands-on streaming to M8, the window
  moves it again). No history to the model: each turn sends one message, so
  `AGENT_PROMPT_VERSION` and H1 `run_turn`'s interface stay. Security headers go on the new
  routes and UI pages only, never on existing routes. Each PR's acceptance shows the diff-stat.
- **S14 · Emergencies need no Redis.** Scope: messages on an existing session. Such a message
  needs the API process and Postgres only: the session lookup is Postgres, the red-flag screen is
  first (M7 G1). A session is created lazily, on the first send or "talk to a person", never on
  page load (a page view must not spend the per-business creation window). Session creation is
  rate-limited in Redis and fails closed; the widget then shows the business's guidance (cached
  from `GET /v1/widget/{business_id}/config`, which reads files only) and its contact fallback,
  never "a person will reply". A failed session lookup (Postgres down) is a typed 503, never a
  500. The hand-off store write has its own short timeout (a setting), so a hung insert cannot
  push the guarded response past the client timeout. Each case is a test (Redis down, including
  a first message with a red flag; Postgres down; a hung store).
- **S15 · Accessibility.** WCAG 2.2 AA on both UIs, including 2.4.11, 2.5.7, 2.5.8, 3.2.6 and
  3.3.8 (sofia's targets, §4, carried into PR 4 and PR 5). Reduced motion is always respected;
  guidance never animates in either mode.
- **S16 · Guidance in every non-success state.** The widget fetches the config route when the
  greeting renders and keeps the guidance in memory. For a business with guidance, it is shown
  first (`role="alert"`, `lang="en"`) in every state that is not a success: network error,
  client timeout, 401 or session expired, 422 (over length), 429 (the body's guidance, else the
  cached copy), 5xx and 503, an unknown kind, and failed session creation. The typed message is
  kept, so a retry loses nothing; the widget never re-sends a message by itself (D15). Over
  length is checked in the client with the server's unit, code points (`Array.from(text).length`,
  `MAX_QUESTION_CHARS` 2000, `retrieval/types.py:40`), not graphemes: a Telugu or Hindi text can
  look shorter than it is. This closes M7's over-length J gap for the widget.
- **S17 · One open hand-off per session.** A red-flag hit skips the limiter (M7 G1) and
  `POST /v1/widget/handoffs` has none, so a partial unique index on `(business_id, session_id)
  WHERE status <> 'resolved'` bounds the queue by sessions, and sessions by the creation window.
  A later hand-off on that session increments `count`; when it ranks higher, it replaces the
  row's priority, reason, origin, intent, `trace_id`, message and guidance and sets `raised_at`
  (a claimed row stays claimed and shows the raise). The rank is the priority, then the reason's
  class: `safety` > a decision (`customer_asked`, `other`, `routed`) > a system reason
  (`INFRASTRUCTURE_HANDOFF_REASONS`), so at equal priority a more serious class raises the row,
  and the rank only ever rises: a lower priority never raises it, and a lower class never lowers
  it (amended 2026-11-25, shesha, Z3 (a); was "when its priority is higher"). **Amended
  2026-11-30 [proposal, open question 12 (a)]:** an unscreened reason (`guard_error`,
  `guards_not_configured`, `not_covered_language`: the red-flag screen may never have read the
  message) is its own class between a decision and `safety` (`safety` > unscreened > decision >
  other system), so at equal priority a screened message never overwrites an unread one. The customer's
  response, guidance included, is unchanged. "Talk to a person" returns the open row's
  `{id, queued: true}` (idempotent per session). Polling and feedback get per-session Redis
  windows that fail closed (neither is the emergency path).
- **S18 · What the browser keeps.** `sessionStorage` holds the session token and nothing else.
  The transcript lives in component memory only; a reload starts a fresh view. A confirm token
  lives only in memory, bound to its `action_id`: never in Web Storage, IndexedDB, the URL, the
  DOM, the console or a `postMessage`. The widget registers no `message` listener in M8 (a host
  page, untrusted, can never drive Confirm). "End chat" revokes the session and clears state. No
  message text goes into `console`, `document.title` or the URL; the dashboard's announcements
  and title carry priority and count only. The widget page reads only `lang` from its query, and
  the embed snippet says nothing else may be passed (host data in the iframe `src` would land in
  the API's access log).
- **S19 · Counts, not rates** [carried rule 3]. In M8 the dashboard shows counts only, never
  rates or percentages, and every screenshot taken from fixtures is captioned "fixture data".

## Out of scope, and playbook deviations
- **M3's window** (S13). No streaming, no conversation history to the model, no change to the
  answer path. Answers reach a customer only as `/v1/agent`'s `answer` kind, under
  `agent_router = on`.
- **Not in M8** [proposal]:
  - production hosting, a domain, TLS and edge or IP limits (M10);
  - production staff onboarding and password or SSO login (M10, D4);
  - KB upload, approve and retire from the dashboard, and Q12's retire-only step (the admin
    screen comes later, Q3);
  - staff confirming a customer's action (only the customer holds the token, ADR 0016 W2), MCP
    confirm, cancel as a status (dropping the token is the cancel, P3), refunds, "draft for
    staff";
  - collecting customer contact details (personal data, Q4c);
  - WhatsApp (Q5);
  - localised confirmation summaries (`summary_language` stays `"en"`, shown with `lang="en"`);
  - the escalation-precision metric (D10) and the wrong-answer label (D14);
  - "repeat within 24 h", and so the auto-resolution rate: not measurable from M8's data, because
    an anonymous session lives in one tab's `sessionStorage` and two visits by one customer are
    never linked (D13);
  - a confirm path for MCP proposals (ADR 0016's revisit trigger, answered in ADR 0019: MCP
    stays flag-scoped and local, test and ci only, with no session and nothing to confirm);
  - linking a session to an existing customer: customer-scoped tools see only what this session
    created (ADR 0019);
  - a Next.js server, a new Docker image or service (D2).
- **Deviations.**
  - The roadmap names M8 "Staff dashboard"; M8 also builds the widget and sessions, because
    the dashboard has nothing to review without them.
  - "Corrections become evals" means exported candidates, never automatic dataset entries. The
    README (line 30, "every correction becomes an eval case"; line 33's tracing is M9's) and the
    site's M8 summary (`roadmap.ts:79`) change accordingly (PR 0, with the main session).
  - §6 (signed off 2026-10-13) places the wrong-answer rate in "Staff review (M8)". Under D14 (a),
    decided by shesha 2026-11-24, it moves to M11: a recorded deviation from a signed-off row.
  - The real stack shows only hand-offs in M8 (Facts, "Fail closed today"). Every other widget
    state is proven on fixtures, and the note says so.
  - §6's thumbs-up rate is "👍/👎 after a conversation"; D6 (a) stores one rating per turn, of
    any kind, so the conversation-level rating is undefined in M8 (noah's PR 2 review). Deferred
    to M11 with this deviation recorded (open question 9, decided (c), shesha, 2026-11-25): M11
    decides the unit (a §6 change per rated answer turn, or a rating per session) before its
    baseline. The feedback route is **not** limited to rated kinds in M8: PR 4 names none (its
    plan: "Feedback controls are not in PR 4's state list and are not built"), so there is no
    one-line limit to apply. The PR that builds the rating control names the kinds it shows it
    on and limits the route to them (any other kind the one 404) in the same PR, so the stored
    ratings are the metric's population; until then a stored rating may name any kind of the
    session's own turns.
  - [proposal, noah's PR 2 review, option (b); reversible] A weak-evidence answer labelled
    `handoff` (`rag_weak_evidence_outcome = handoff`) stores no hand-off, so no person would see
    it: `create_app` refuses that setting while any widget is enabled. It stays a label, counted
    through `widget_turns.answer_outcome`, until the router is on or M11 decides.
  - **Labels on the real stack** (decided by shesha 2026-11-30, close-out question 1 (a)): every
    real hand-off in M8 is a system row (an urgent `guard_error` while M7's H1 is a stub) or a
    button row, and migration 0010 refuses a label on both, so "resolve with a label" ("How we
    will know", real stack) cannot be shown on the real stack. Labels are proven by PR 3's
    integration tests and PR 5's fixtures only, until an H1 makes decision rows possible.

## Facts this plan relies on (checked 2026-11-24 on `m8/plan` at bbdf5c6)
- **Business identity.** `business.py:24` (`HEADER_ENVIRONMENTS = {local, test, ci}`), `:32`
  (`get_business_id`), `:38` (other environments refused), `:52` (503 when Postgres fails).
  The 7 header routes: `answer/router.py:87`, `kb/router.py:168,192` (documents, reindex),
  `retrieval/router.py:149` (`/v1/kb/search`), `agent/router.py:87`, `actions/router.py:115`
  (confirm), `extraction/router.py:270`. ADR 0009:33-36 ("until M8 auth replaces it").
- **Customer identity.** `tools/config.py:55-56` (`CUSTOMER_REF_PATTERN`, length 3–40),
  `:65-72` (`CustomerRef`); `agent/responses.py:112-118` (`AgentRequest` takes it from the
  body); migration 0006:136-138 (the CHECK on `pending_actions` and three sandbox tables).
  `guards/limits.py:4-11` (key grammar; per-customer window "advisory"), `:166`
  (`customer_hash`), `:176-179` (`rate_key`). ADR 0016:167-172 (the IDOR closes when M8
  authenticates).
- **Hand-offs.** `agent/responses.py:51-92` (`HandoffReason`, closed), `:94-102`
  (`GUARD_HANDOFF_REASONS`), `:141` (`summary_language: "en"`), `:156-163` (`HandoffResponse`
  with guidance). `tooleval/metrics.py:52,63` (`DECISION_HANDOFF_REASONS`,
  `INFRASTRUCTURE_HANDOFF_REASONS`; the second includes the guard set). Migrations 0001–0007
  hold no hand-off, conversation, staff, session or feedback table.
- **Fail closed today.** `guards/agent.py:552-562`: a stub or failing guard gives `guard_error`,
  urgent for a health business when the red-flag screen did not clear. H1 `match_terms` is a
  stub, so every guarded `/v1/agent` message hands off. Both sample businesses are health types
  (`data/sample/sunrise-clinic/manifest.json`: `human_healthcare`, en and hi;
  `paws-and-co`: `veterinary`, en and te). `agent_router` is off (`config.py:271`), so after H1
  W11 still hands off (`safety_floor_off`). A non-health business would reach M5's H1 stub
  (`agent/loop.py`) and hand off as `agent_error`. `guard_routes = "on"`, `guard_answer = "off"`
  (`config.py:294,298`).
- **Extractions.** Migration 0007:37-38: SELECT and column INSERT only, no UPDATE ("M8's review
  decisions get their own migration"); rows hidden at expiry; file bytes never stored (ADR 0017).
- **Migrations.** Head is 0007. 0008 is named for M7 PR 11 (`m7-pr-checks.md:1308-1311`), not
  merged; that PR waits on M6's live runs.
- **Settings and app.** `config.py:18` (`Environment`), `:224` (`action_lifetime_seconds` 900),
  `:264` (`agent_turn_timeout_seconds` 35), `:279` (`agent_router_timeout_seconds` 15), `:318,321`
  (limits 120 per business and 10 per customer per minute). `main.py:324` (Redis), `:527-533`
  (seven routers), `:537` (one middleware, `RequestScope`). No CORS, cookie, origin or session
  setting exists.
- **Goldens.** `tests/answer/goldens.py:9-13`: for each of 38 recorded exchanges on `/v1/answer`
  and `/v1/kb/search`, the status, every response header in order, the exact body and the log
  lines (`tests/answer/goldens/guard_answer_off.json`).
- **Length.** `retrieval/types.py:40` (`MAX_QUESTION_CHARS` 2000); `m7-pr-checks.md:92` (an
  over-length emergency gets a 422 without guidance; "M8's widget enforces the length").
- **Masking.** `guards/pii.py:97` (`mask_pii`, implemented, H2).
- **From the round-2 reviews** (each re-checked by maya, 2026-11-24). Both safety files end
  their guidance with "Do not wait for a reply in the chat." (`sunrise-clinic.json:10`,
  `paws-and-co.json:9`). A red-flag hit reuses `safety` (`agent/responses.py:80`), and
  `_failed` makes `guard_error` urgent for a health business whose screen did not clear
  (`guards/agent.py:552-563`). Unguarded branches: `agent/router.py:97`, `actions/router.py:124`;
  dependency functions `agent/router.py:66-78`, `actions/router.py:103`.
  `scripts/redteam_gate.py:7-9` reads only `tests/redteam/test_cases.py`'s ids. `OverCap`
  (`guards/caps.py:56`), `prepare` (`guards/screens.py:234`), `locales` (`guards/locales.py:493`),
  `leak_forms` (`redteam/pii.py:325`). `config.py:26-43`: `/v1/agent` has no outer timeout; a
  `rag` route under `agent_router = on` can take about 151 s with the defaults, "whether to bound
  it too is open for shesha" (D15). `evalrun/intervals.py:83` (`wilson_interval`). Both sample
  manifests say `"synthetic": true` (line 5). MCP imports `HEADER_ENVIRONMENTS`
  (`packages/mcp_server/src/vectapilot_mcp/startup.py:30,71`) and its tests refuse other
  environments (`tests/test_startup.py:37`); ADR 0016:226 ("M8 authenticates customers:
  `customer_ref` from the session; a confirm path for MCP proposals"). `eslint-plugin-react`'s
  `no-danger` rule is on disk under `apps/web/node_modules` (through `eslint-config-next`).
  business-context §6: "resolved" at lines 248-250 (24 h repeat), wrong-answer rate "Staff review
  (M8)" at 259, thumbs-up and auto-resolution at M11.
- **Packages.** `uv.lock`: `fastapi` 0.143.0, `starlette` 1.7.0; neither `itsdangerous` nor
  `python-multipart` is locked. diego checked `hashlib.scrypt`, `StaticFiles`, `FileResponse`
  and `set_cookie`'s `samesite` and `partitioned` in the venv (his targets, 2026-11-24).
- **Web.** `apps/web/next.config.ts`: `output: "export"`, `basePath` from
  `NEXT_PUBLIC_BASE_PATH`. `apps/web/package.json`: `next` 16.4.5, `react` 19.3.0, `motion`,
  `@radix-ui/react-dialog`; no test runner. `ci.yml:178-197`: `web (lint, build)`, a required
  check (renaming it breaks branch protection). `ci.yml:83,88`: canary and red-team gates.
- **Compose.** `infra/compose.yaml:89-98`: the `api` service's read-only bind mounts (sandbox,
  sample, extraction, safety). A new mount takes effect at the next `make up`.
- **Disk.** `df -h /`: 11 GiB available; `du -sh apps/web/node_modules`: 470 MB (both
  2026-11-24).
- **Earlier commitments to M8.** ADR 0002 ("the customer widget and dashboard will need a server
  later (separate decision)"); ADR 0006:60 (streaming moved to M8, concept only); ADR 0016:182
  (server-side history: "M8's widget"); `m7-pr-checks.md:309,1218` (whether a customer surface
  may call search is M8's question: no, S10), `:1234` (a transcript fed to the loop needs H3's
  union of boundary lines: not in M8, S13). business-context §3.2 (web chat: allowed embedding
  sites, branding), §3.5 (priority drives the queue; the customer is told honestly), §4.3 (the
  customer knows it is an AI and is one tap from a human), §5 (staff see only their business),
  §8 (M8: dashboard scoped to one business; admin screen later), Q9 and Q12 (open).

## Order of work
```
Decided:  D1–D15 (shesha, 2026-11-24, all as recommended)
Now ($0): PR 0 plan + ADR 0019                                       S
Then:     PR 1 sessions + staff auth (diego)                         M  → after D1, D3, D4, D5, D12
          PR 2 widget API + hand-off store + UI serving (diego)      L  → after PR 1, D2, D6, D7, D11, D15
          PR 3 staff API + extraction review (diego)                 M  → after PR 2, D14
          PR 4 widget UI (sofia)   starts after PR 1 on fixtures,    L  merges after PR 2 (D8, D9, D11)
          PR 5 staff UI (sofia)    starts after PR 2 on fixtures,    M  merges after PR 3
Measure:  PR 6 close-out (local smoke, manual accessibility pass,    S
          bundle sizes, §6 table, note)
```
That is 5 team PRs before the close-out, each reviewed by shesha. Sizes are estimates. PR 2 and
PR 4 are L after the round-2 tests; each has one named split point, used only if its review
asks for it (PR 2a: messages, hand-off store, parity and PII; PR 2b: confirm, turns, feedback,
UI serving · PR 4a: state logic, unit tests, i18n; PR 4b: the `web e2e` job). PRs 1 → 2 → 3 are
serial (one migration chain). The UI PRs run in parallel against fixtures that a pytest guard
keeps equal to the API's models. Under D10 (a) M8 has no `[HAND-WRITE]`. Nothing waits on M7's
H1: route tests use M7's stand-in matchers, as M7's own tests do. D13 changes no PR.

## PR 0 — `m8/plan` (maya)
- This file, ADR 0019 (proposed; accepted once D1–D5 are decided), and `currentMilestone = "M8"`
  in `apps/web/src/data/roadmap.ts`, with M7's pending note "H1, live run and close-out pending".
- With the main session: CLAUDE.md (M8 status, ADR 0019), the README's M6–M8 rows (M6 and M7
  still read as planning) and its lines 30 and 33 ("Staff review hand-offs and extraction fields;
  corrections are exported as eval candidates a person reviews"; tracing is M9's), the site's M8
  summary at `roadmap.ts:79` ("corrections exported as eval candidates"; if cut 5 happens, the
  pending note says so), shesha's decisions in a "Decided" section here.
- On acceptance of ADR 0019, one line each in ADR 0002, 0006, 0009, 0016 (W2 names both routes;
  the revisit trigger at :226 answered) and 0018 pointing to it, and in `m7-pr-checks.md` PR 11:
  "migration 0008" becomes "the next free number" (P4).

## PR 1 — `m8/sessions` (diego; zara reviews tokens and auth, leo the `customer_ref` change and MCP) · M · after D1, D3, D4, D5, D12
- **Migration M8-a `sessions_and_staff`** (S12):
  - `staff_users(business_id, id, display_name 1–80, role ∈ {reviewer, admin}, created_at,
    disabled_at)`; the app role may only SELECT, the owner CLI inserts.
  - `staff_login_links(business_id, id, staff_id, token_sha256, created_at, expires_at ≤
    created_at + 1 h, used_at)`, `UNIQUE (business_id, token_sha256)`; the app role has SELECT
    and UPDATE(`used_at`), used only by S5's atomic statement [D4 (a)].
  - `sessions(business_id, id, kind ∈ {customer, staff}, staff_id set exactly when staff,
    token_sha256, channel ∈ {web}, ui_language (a short language tag; the widget config's list
    is checked in code), created_at, expires_at ≤ created_at + 24 h by CHECK, revoked_at)`,
    `UNIQUE (business_id, token_sha256)`; INSERT on named columns with `expires_at` from the
    database clock, UPDATE(`revoked_at`). Whether expired rows are hidden by a restrictive
    policy or by the lookup's clause is verified against Postgres here (diego's note on
    `UPDATE ... RETURNING` with restrictive policies).
- **`auth/`** (standard library only): token make, parse and hash; `get_customer_session`
  (replaces `get_business_id` on widget routes; returns `business_id`, `session_id`,
  `customer_ref`, `ui_language`; filters `kind = 'customer'`); `require_staff(role)` (filters
  `kind = 'staff'`); S5's CSRF dependency; cookie helpers. A failed lookup is a typed 503 (S14).
- **Widget configuration** (rule 9): `data/widget/businesses/<business_id>.json`
  (`VECTAPILOT_WIDGET_CONFIG_DIR`, optional; a business without a file has no widget), validated
  at startup: `enabled`, `allowed_origins`, `languages`, `display_name`, `greeting`,
  `handoff_follow_up` and, under D11 (b), `urgent_follow_up`, per configured language (Q9's text
  lives here), `contact_fallback` lines, `quick_replies` (optional, cut 2),
  `handoff_retention_days` 1–90, and an optional `accent_color` refused below 4.5:1 against the
  text colour [proposal]. Each origin is parsed strictly as `scheme://host[:port]` (no path,
  wildcard, whitespace, `;` or `,`; https except `localhost` and `127.0.0.1` in local), because
  it is written into a CSP header. A health-type business with `enabled: true` and empty guard
  guidance is refused (S8). Guidance is not copied here (S8). Synthetic files for the two sample
  businesses. Compose gets one more read-only mount (sofia reviews).
- **Settings** (fail fast, typed errors without values; each joins `TEST_SETTINGS_FIELDS`):
  `public_origin` (required in production), `staff_origin` only under D12 (a),
  `widget_config_dir`, `ui_dir`, the three lifetimes (P1), the limit for session creation (staff
  login's was dropped in step B3), `cookie_insecure_dev` (local and test only, refused elsewhere
  at startup) and `cors_dev_origins` (local only; cut 6).
- **Routes:** `GET /v1/widget/{business_id}/config` (files only: no database, no Redis; returns
  the guidance for S16), `POST /v1/widget/sessions {ui_language}` (Origin = `public_origin`; the
  business in the registry and its widget enabled; the per-business creation window; returns the
  token, lifetimes and the client timeouts for messages and confirm, P7), `DELETE
  /v1/widget/session`, `POST /v1/staff/login`, `POST /v1/staff/logout`, `GET /v1/staff/me`. A new
  session on every login (no fixation). Bodies `extra="forbid"`; `Cache-Control: no-store` (S9).
- **MCP** [proposal, leo]: `--customer-ref` refuses the session form `s-<32 hex>`, so a local
  MCP run cannot read a widget session's bookings. `packages/mcp_server` only; `/v1/agent` is
  untouched.
- **Owner CLI:** `python -m vectapilot_api.staff add|issue-link|disable` (owner role; local, test
  and ci only until M10). `issue-link` prints `<public_origin>/staff/login#b=<id>&t=<token>`:
  the fragment never reaches a server log or `Referer`.
- **Limiter:** `RouteSlug` gains `session` (and `staff_login`, dropped in step B3); the closed key
  grammar and the K-004 key scan cover it unchanged.
- **Tests:**
  - Canary, under `tests/canary/` (the gate's no-skip rule): the new tables named in the catalog
    assertion; A's token with B's prefix → 401 in both directions; one uuid planted in A and B is
    invisible across them; expired and revoked tokens → 401; the session lookup and the link use
    in `OWNER_CONNECTION_PATHS`; header and body smuggling (S1).
  - Route inventory under production settings (S1, S2); the role map covers every
    `/v1/staff/*` route; S5's dependency on every non-GET staff route, login included; a
    customer token on a staff route → 401 and a staff token as Bearer on a widget route → 401.
  - CSRF on login and logout: wrong or absent `Origin` → 403, cross-site `Sec-Fetch-Site` → 403,
    a form or `text/plain` body → 4xx; two parallel uses of one link → one session (race).
  - One refusal test per widget-config rule (each bad origin form; health business without
    guidance); `extra="forbid"` → 422 with no echo.
  - One 401 body for every failure; header plus session → 400; log canary over tokens, hashes,
    cookies and `Authorization`; `Cache-Control: no-store` on every new response.
  - MCP: `--customer-ref s-<32 hex>` refused.
  - Rule 7: whether browsers keep a `__Host-`/`Secure` cookie on `http://localhost` and
    `http://127.0.0.1` is checked by hand in Safari and Chromium and written into the PR; the
    fallback is `cookie_insecure_dev`.
- **Acceptance also shows:** `make check`; `make mcp-check`; `make test-integration` locally, then
  the database back at 0005 (S12's downgrade); the S13 diff-stat empty; no dependency change.
- **Step B1 (built 2026-11-24, diego): migration 0008, `auth/`, Settings, canary.** Routes, the
  widget files and their compose mount, the owner CLI, the MCP refusal, the limiter's slugs, the
  route inventory and the per-route log canary followed in step B2 (below).
  - **Expiry, decided here:** a restrictive `SELECT` policy `hidden_at_expiry` (app role,
    `expires_at > now()`) on `sessions` and `staff_login_links`, as 0007, **and** the same clause
    in every statement (the owner's connection has no policy). Revocation and use stay in the
    statements' clauses only: Postgres checks `SELECT` policies against an UPDATE's new row when
    the UPDATE reads the table (WHERE or RETURNING), so a policy `revoked_at IS NULL` or
    `used_at IS NULL` would refuse S5's `UPDATE ... RETURNING` with 42501. Verified against
    Postgres by `tests/test_migrations.py` (the refusal is a red proof there), pending the first
    integration run.
  - [proposal] `ui_language` is set exactly for customer sessions (a CHECK); a staff session has
    none. `channel` is `web` for both.
  - [proposal] A role that may not use a staff route is 403 `role_refused` (authenticated, not
    allowed), apart from the one 401. CSRF answers 403 `cross_site_refused`, a body that is not
    `application/json` 415 `json_only`; `X-Business-Id` on a session route 400
    `business_header_refused`. The widget's 401 adds `WWW-Authenticate: Bearer`; its body is the
    staff 401's, byte for byte. Every auth answer carries `Cache-Control: no-store`.
  - [proposal] `admin` may use every `reviewer` route (P2's "plus").
  - [proposal] A login link of a disabled member is still consumed; the staff lookup refuses that
    member on every request, so the session it creates opens nothing. (Tightened in step B3: the
    login opens no session at all for such a member, and answers the one 401.)
  - [proposal] `public_origin` is required in production by `create_app`
    (`require_public_origin`), not by Settings: the MCP server and the CLIs never serve a session.
    Origins are strict: lowercase, no default port, no IP but 127.0.0.1, no IPv6; http only for
    `localhost` and `127.0.0.1` outside production.
  - [proposal] New setting `session_lookup_timeout_seconds` (2 s, a safety bound): past it, S14's
    typed 503. Limit placeholders: 60 new sessions and 10 staff logins per business per minute
    (the staff-login window dropped in step B3).
  - [proposal] Session and login-link tokens share the form `<business_id>.<secret>`, so the
    CLI's `#b=<id>&t=<token>` names the business twice; the CLI step decides whether `b=` stays.
  - [proposal] `auth/` joins the coverage gate's targets (100 % combined and branch today).
- **Step B2 (built 2026-11-24, diego): routes, widget files, owner CLI, MCP refusal, limiter
  slugs, route inventory, log canaries.** `widget/` (`config`, `models`, `router`), `staff/`
  (`router`, `owner`, `cli`), `auth/http.py` (`SessionRoute`: `no-store` and a closed 422 on the
  new routes only), `data/widget/` (two synthetic files and a README), one read-only mount and
  `VECTAPILOT_WIDGET_CONFIG_DIR` in `infra/compose.yaml`, `RouteSlug.SESSION` (and `STAFF_LOGIN`,
  dropped in step B3). The integration tests (`tests/canary/test_session_routes.py`, the login-link race through the
  real route included, and `tests/staff/test_cli_db.py`) are collected, not yet run.
  - [proposal] `POST /v1/widget/sessions` takes `{business_id, ui_language}`: the one request
    before a session exists, so it names the business (as the widget page's URL does; anyone may
    open a session for an enabled business, ADR 0019 Consequences). Every later widget request
    takes it from the session, and S1's "a body naming `business_id` is a 422" holds on every
    other session route. The alternative is `POST /v1/widget/{business_id}/sessions`, as the
    config route.
  - [proposal] Each route may have its own per-business window (`LimitPolicy.routes`): session
    creation uses its own, every M7 route keeps `business`; keys and the script are unchanged.
    (B2 gave staff login one too, keyed by the token's business prefix; step B3 dropped it.)
  - [proposal] Order on every session route: a body FastAPI cannot decode is refused first (400
    or 422, before any check runs, writing nothing; step B3), then `X-Business-Id` (400), then
    the Origin check, then the body model, then the lookup; logout included. A session route
    turns only a database or timeout error into S14's 503; anything else is a 500 (the log
    canary's forced path), as on M7's routes. Session creation's 429 carries a health business's
    guidance (G3); its 503 does not (the widget shows its cached copy, S16). A 404 or 405 from the
    router itself under the new prefixes has no `no-store` (it holds no data; a middleware would
    touch every route, S13).
  - [proposal] Widget files: an enabled widget names at least one origin. The samples name
    `https://www.<business_id>.example` only (RFC 2606), so they load in every environment; an
    `http://localhost` origin loads only in `local`, as written above. The samples' texts:
    greeting, contact fallback (the corpus's fictional numbers) and two quick replies per
    language; hi and te drafted by Claude and labelled unreviewed (D9); both follow-ups left out
    for shesha (Q9, D11 (b)). Accent colours `#0f5c8c` and `#7a3e00` against white text, about
    7.2:1 and 8.3:1 (arithmetic by the loader's own function); white as the text colour is for
    sofia to confirm in PR 4.
  - [proposal] The login link keeps `#b=<business_id>&t=<token>`: the page can name the business
    before any request; the API reads only the token.
  - [proposal] `VECTAPILOT_PUBLIC_ORIGIN` is not in compose yet (this step's compose change is the
    mount): without it every session POST answers 403. PR 2, which serves the pages, adds
    `http://localhost:8000`.
  - **For shesha (rule 7, by hand, not done by Claude):** whether Safari and Chromium keep the
    `__Host-vp_staff` cookie (`Secure`) on `http://localhost:8000` and on `http://127.0.0.1:8000`.
    With the API running with `VECTAPILOT_PUBLIC_ORIGIN` set to that origin and a synthetic member
    (`uv run python -m vectapilot_api.staff add`, then `issue-link`), open `<origin>/docs` in each
    browser, run `fetch('/v1/staff/login', {method: 'POST', headers: {'content-type':
    'application/json'}, body: JSON.stringify({token: '<the t= value>'})})` in its console, then
    `fetch('/v1/staff/me')`: a 200 means the cookie was kept and sent, a 401 that it was dropped
    (also visible under the browser's stored cookies). Repeat with a fresh link per try; if a
    browser drops it, repeat with `VECTAPILOT_COOKIE_INSECURE_DEV=true` (cookie `vp_staff`).
    Write the browser versions and the four results into the PR.
- **Step B3 (2026-11-24, diego): zara's and leo's review findings and the mutation probes.**
  Applied as found (each tightens a proposal; none changes a decided item, D1–D15 or P1–P7):
  - **One-way revocation and use** (migration 0008, not yet merged, so edited in place): two
    RESTRICTIVE `UPDATE` policies for the app role, `revoke_once` on `sessions` and `use_once` on
    `staff_login_links` (`USING (col IS NULL) WITH CHECK (col IS NOT NULL)`), as 0006's
    `app_writes_are_actions`. An un-revoke or un-use updates no row; clearing the column on a live
    row is 42501. `UPDATE` policies, not `SELECT` ones, so B1's `UPDATE ... RETURNING` trap does
    not apply.
  - **A disabled member's link opens nothing**: S5's link use reads the member in the same
    statement (a scalar subquery that pairs the business, so a lost pairing raises SQLSTATE 21000
    on the owner's connection instead of choosing); for a disabled member the login commits the
    use, stores no session and answers the one 401. The owner's `disable` also revokes the
    member's live sessions in the same transaction, so a hand re-enable revives none.
  - **No staff-login window** (zara's recommendation; her finding asked shesha, but it changes no
    decided item, so it is applied and shown here for review): a window keyed by the token's
    business prefix, which the caller writes, runs before any lookup and only lets anyone lock a
    business's staff out (and makes login depend on Redis). Removed:
    `staff_login_limit_business_per_minute`, `RouteSlug.STAFF_LOGIN`, the login's limiter call.
    The link's 256 bits and single use are the control; per-IP limits are M10's (Risks). To
    reverse: restore the setting, the slug and the call, and record the lockout in the note.
  - **An undecodable body is typed**: `SessionRoute` also answers FastAPI's own `HTTPException`
    (a body that is not UTF-8, 400) with a typed `{detail, error: "invalid_request"}` body of
    fixed text and `no-store`. The documented order now starts with it.
  - **Origins**: an IPv4 host is refused by WHATWG's "ends in a number" (decimal or `0x` hex last
    label), so `https://0x7f000001` and `https://1.2.3.0x4` are refused like `https://10.0.0.1`.
  - **Canary**: the revocation joins `AUTH_PATHS` with a red proof on the owner's connection, the
    link use's member pairing gets its own red proof (21000), and a login with an expired link
    joins the route tests (the one 401, the link unused, no session row).
  - **Leo**: the route inventory walks every session route's request-body schema (no
    `customer_ref`, `session_id` or `staff_id`; `business_id` only on session creation), so PR 2's
    message and confirm routes are checked the day they exist; the MCP process may not load the
    session code (`NEVER_LOADED`); the MCP's refusal text says "asserted, never authenticated"
    (no change is coming after M8); G9's docstring says what changes for a session reference.
  - **Mutation probes**: one test per surviving non-equivalent mutant (11), each shown to fail on
    its mutant and pass on the restored code.
- **Decided 2026-11-24 (shesha, as recommended):** the staff-login window stays removed (the
  links' 256 bits and single use are the control until M10's edge limits); the builders'
  proposals stand as built (the session body names `business_id`, the check order, strict
  origins, admin covers reviewer routes, the sample widget files with unreviewed hi and te
  greetings); `VECTAPILOT_PUBLIC_ORIGIN` joins compose and `auth/` joins the coverage gate in
  PR 2. **shesha's steps:** the follow-up texts (`handoff_follow_up`, `urgent_follow_up` per
  language, Q9) and the cookie check by hand (rule 7, steps above).

## PR 2 — `m8/widget-api` (diego; leo reviews confirm, zara parity and honesty, noah turns and feedback) · L · after PR 1, D2, D6, D7, D11, D15
- **Migration M8-b `handoffs_and_turns`:**
  - `handoffs(business_id, id, session_id, trace_id, origin ∈ {turn, button}, reason ∈
    HandoffReason values, priority ∈ {urgent, high, normal}, count ≥ 1, intent, channel,
    ui_language, guidance_shown (the lines sent, not re-read later), message_masked (≤ 2,000
    characters, NULL when masking failed or over the cap), status ∈ {open, claimed, resolved},
    claimed_by/at, resolved_by/at, staff_label ∈ {needed, not_needed, unsure}, reply/replied_at
    (D7 (a)), raised_at, pressed_at (the session's first press while the row is open, kept
    through a raise), retention_days 1–90, created_at, expires_at generated as in 0007)`. CHECKs:
    `origin = 'button'` implies `reason = 'customer_asked'`; `staff_label` is NULL when the reason
    is a system reason (`INFRASTRUCTURE_HANDOFF_REASONS`) or `origin = 'button'`. Partial unique
    index `(business_id, session_id) WHERE status <> 'resolved'` (S17). Index `(business_id,
    status, priority, created_at)`; a restrictive SELECT policy hides rows at expiry; UPDATE only
    on the status, label, reply, raise (S17) columns, and the purge's text columns for the owner.
    Tests pin the reason CHECK equal to `HandoffReason` and the system set equal to tooleval's.
  - Under D6 (a): `widget_turns(business_id, id, session_id, trace_id, kind, reason, priority,
    intent, answer_outcome ∈ {answered, dont_know, handoff} (exactly on an `answer` turn),
    channel, ui_language, server_latency_ms, created_at)`, `UNIQUE (business_id, trace_id)`, no
    text, written at the route outside the measured service; a failed write is never a 5xx.
    `turn_feedback(business_id, id, session_id, trace_id, rating ∈ {up, down})` with an FK to the
    turn (paired with the business) and `UNIQUE (business_id, trace_id)` (unless cut 4).
- **Routes** (session required, S1; bodies `extra="forbid"`; `Cache-Control: no-store`):
  - `POST /v1/widget/messages {message}` → `{turn: AgentResponse, handoff: {id, queued,
    follow_up} | null}` (`follow_up`: D11 from the row as stored, zara's PR 2 review)
    through the same guard and dependency functions (S6) and the same 429 mapping, with no
    unguarded branch. Under D15 (a), one outer bound at the route; past it, a `turn_timeout`
    hand-off (urgent with guidance for a health business). On a hand-off the route stores or
    raises the session's row (S17) after the guarded response is built, outside the measured
    service, masking through S11's helper and with S14's store timeout. A failed store gives
    `queued: false`, never a 5xx. The turn row is written the same way.
  - `POST /v1/widget/handoffs`: "talk to a person", `customer_asked`, `origin = button`, normal,
    no model call; idempotent per session (S17); `{id, queued, follow_up}` from the open row.
  - `GET /v1/widget/handoffs/{id}`: status (and the reply under D7 (a)) and `follow_up` from the
    row as it is now, this session's only; a per-session Redis window (fails closed).
  - `POST /v1/widget/actions/{id}/confirm {confirm_token}`: `ConfirmRequest` built server-side
    with the session's `customer_ref`; the same `get_confirm_limits`; outcomes and errors as the
    confirm route; no `limits is None` branch (S6).
  - `POST /v1/widget/feedback {trace_id, rating}` (cut 4): only for this session's own turns
    (D6 (a)); one rating per turn; a per-session Redis window (fails closed).
- **UI serving** (D2 (a), D3 (a)): `GET /widget/{business_id}` returns the widget build's page
  with S9's headers and `frame-ancestors` from that business's `allowed_origins` (and, under
  D12 (b), `connect-src` narrowed to `<public_origin>/v1/widget/`); `/staff/` returns the
  dashboard build with `frame-ancestors 'none'`, `X-Frame-Options: DENY` and, under D12 (b),
  `Cross-Origin-Opener-Policy: same-origin` [proposal; its effect checked by hand, rule 7];
  static assets from `ui_dir` (read-only). `ui_dir` unset → these routes 404. A path-traversal
  test.
- **Tests:**
  - Parity (S7): both runs (stand-ins and seams), the 2 confirm cases, the exclusion list,
    the outcome distribution; `scripts/parity_gate.py` as a new step in the `api` job, with its
    own tests (missing, doubled, skipped and wrongly-xfailed ids each fail); `freeze.json`
    unchanged.
  - PII at rest (S11): the 18 category E cases, each on its own session and prefixed with a
    red-flag stand-in term so it is stored, leave no `leak_forms` value in `message_masked`
    ("18 of 18" in the parity report); F's echoed-PII case; the widget route and a forced store
    failure in F's log path; an over-cap message stored as NULL.
  - Confirm through the widget [leo]: (1) a widget message returns `confirmation_required` with
    a 22-character token, not `**********` (the reveal is `ConfirmationResponse`'s JSON-mode
    serializer, `agent/responses.py:149-153`, so the wrapper must not `model_dump()` then
    re-serialize), and widget confirm executes once; a repeat returns the identical body with one
    write row; (2) two concurrent confirms: one write row, the same `ConfirmResponse`; (3) a body
    with `customer_ref` or any extra field → 422; a staff token as Bearer → 401; (4) for executed,
    409, 404, `confirm_failed`, `outcome_unknown`, `limits_unavailable` and 429, status, body and
    headers (except the trace id) equal `/v1/agent/actions/{id}/confirm`'s; (5) the token is in no
    log record, audit row, hand-off row, turn row or `agent_turn` record; (6) the route inventory:
    exactly `/v1/agent` and `/v1/widget/messages` can serialize `ConfirmationResponse`; (7) guards
    off → no service call.
  - S17: a flood of red-flag messages on one session → 1 row with the right `count`; normal then
    urgent → one urgent row; two concurrent "talk to a person" posts → one row, the same id.
    The rank (Z3 (a), 2026-11-25): every (priority, class) pair against every other, unit
    (`rises`, every reason of each class; the in-memory store) and against Postgres (the store's
    statement in savepoints; `reason_class_sql` for every reason); Z3's two sequences (high
    `not_covered_language` then high `safety`; urgent `turn_timeout` then urgent `safety`) raise
    every raised column, and a lower class at equal priority never lowers the row.
  - Canary, under `tests/canary/`: each new route in `READ_PATHS`/`WRITE_PATHS`, with a red
    proof; session X cannot read, poll, rate or confirm session Y's hand-offs, turns and actions
    (extends `test_tool_customers.py`); framing headers per business.
  - Honesty (S8): `queued` true only when the row exists; a forced store failure keeps the
    guidance and gives `queued: false`; a hung store ends at its timeout.
  - S14: Redis down → an existing session's red-flag message is still urgent with guidance;
    session creation → typed 503; the session lookup with Postgres down → typed 503; the config
    route still answers with Postgres and Redis down.
  - Feedback (unless cut 4): another session's trace id, a made-up one and a second rating are
    refused.
- **Acceptance also shows:** the S13 diff-stat; `make check`; `make mcp-check`; `make
  test-integration`, then 0005.
- **Step 2a (built 2026-11-24, diego; the named split point): messages, hand-off store, parity
  and PII.** Migration 0009 `handoffs_and_turns`; `handoffs/` (`at_rest`: S11's helper,
  `mask_pii(prepare(raw).clean, locales())`, None on any failure, over `MAX_QUESTION_CHARS` before
  or after masking; `store`: S17's one statement, the press, the turn row, the status read);
  `widget/messages.py` (`POST /v1/widget/messages`, `POST /v1/widget/handoffs`, `GET
  /v1/widget/handoffs/{handoff_id}`); `scripts/parity_gate.py` with its tests and a step in the
  `api` job after the red-team gate; `tests/parity/` (both runs, the exclusion list, PII at rest);
  `tests/canary/test_widget_routes.py` and the canary entries; `VECTAPILOT_PUBLIC_ORIGIN:
  http://localhost:8000` in compose; `auth/` in the coverage gate. Confirm, feedback and UI serving
  are step 2b. The integration tests (0009's migration tests, `tests/canary/test_widget_routes.py`,
  the canary bait and read paths in `test_leakage.py`) are collected, not yet run.
  - **Grants and policies of 0009:** `SELECT` on all three tables; `handoffs` `INSERT` on the
    columns a new hand-off names (never `id`, `created_at`, `expires_at`, `status`, `count` or a
    staff column), `UPDATE` on S17's raise columns (`count`, `priority`, `reason`, `origin`,
    `intent`, `trace_id`, `guidance_shown`, `message_masked`, `raised_at`) and PR 3's staff
    columns (`status`, claim, resolve, `staff_label`, `reply`, `replied_at`), never
    `business_id`, `session_id`, `channel`, `ui_language` or `retention_days`; `widget_turns` and
    `turn_feedback` `INSERT` on named columns only; no `DELETE` or `TRUNCATE` anywhere. ENABLE and
    FORCE RLS with the one `business_isolation` policy on each; a restrictive `SELECT` policy
    `hidden_at_expiry` on `handoffs` (as 0007; `expires_at` generated from `retention_days`, in
    UTC). Partial unique index `(business_id, session_id) WHERE status <> 'resolved'` (S17); index
    `(business_id, status, priority, created_at)` for PR 3's queue.
  - [proposal] `resolved_is_final`: a restrictive `UPDATE` policy (`USING (status <>
    'resolved') WITH CHECK (true)`), so no statement of the app role can rewrite a resolved row's
    label or reply (which outlive retention) or reopen it; the resolve itself passes.
  - [proposal] A rating's foreign key pairs the session too, `(business_id, session_id,
    trace_id)` into `widget_turns`: a session can rate only its own turn by the database's rule.
  - [proposal] A label only at resolve (`status = 'resolved'`), on a `turn` hand-off with a
    decision reason; `raised_at` records S17's raise; one staff reply ≤ 2,000 characters;
    `server_latency_ms` ≤ 600,000 (a bug bound, not a slow turn); an index `(business_id,
    expires_at)` for the purge; turns and ratings hold no text and do not expire in M8.
  - [proposal] Settings: `handoff_store_timeout_seconds` 2 s (P7), one bound for the turn's
    transaction (its turn row and hand-off commit together, so `queued` is true only after the
    commit), the press and the status read; `handoff_poll_limit_session_per_minute` 20 and
    `..._business_per_minute` 1,200 (placeholders), a new `RouteSlug.HANDOFF_STATUS` with its own
    per-business and per-session windows (`LimitPolicy.customers`; keys and the script
    unchanged). Startup refuses `session_lookup_timeout_seconds + handoff_store_timeout_seconds`
    at or above the widget's 5 s client margin, so, while Postgres answers, a slow lookup and a
    slow store never push a response past the client's timeout (PR 1's integration test's lookup
    timeout moved from 5 s to 2.5 s for it). An unresponsive server is not bounded: it holds the
    request until the connection fails (`db.py`'s known limit), and there the widget's client
    timeout and S16's cached guidance are the customer's control; the unit "hung" tests use a
    cancellable fake (zara's PR 2 review; a statement or socket timeout is M9/M10's).
  - [proposal] A session whose business's widget was disabled gets the config route's one 404
    (`widget_not_found`) on every PR 2 route. A guard 429 writes no turn row. A `turn_timeout`
    hand-off is urgent with guidance for a health business and normal for any other;
    `guards_not_configured` is urgent or high, guidance as `AgentGuard` shows it. The turn row
    carries the trace id of the body's turn (the one a rating names).
  - [proposal] "Talk to a person" does not count as another hand-off (`count` unchanged on an open
    row, whatever made it) and returns that row's id; a failed or hung press is `{id: null,
    queued: false}` with a 200, never a 5xx. The status read: a full window 429 (guidance for a
    health business), Redis down 503 `limits_unavailable`, another session's, an unknown or an
    expired hand-off one 404 `handoff_not_found`, a read that cannot run 503
    `handoff_store_unavailable`.
  - [proposal, for zara's and noah's review] Parity's closed exclusion list: `f-001` and `f-005`
    (`log_vehicle`: their widget path is S11's log test), `k-003` (`redis_vehicle`), `c-007` and
    `c-008` (`ticket_text`: the control is confirm's 404, so they join with widget confirm in step
    2b). `c-008` and `f-005` are the two confirm-route cases. Compared per case: the status, the
    turn's kind, reason, priority, intent, guidance, reply text and answer outcome, a 429's body,
    and the `guard` record's `decided_by`, action, priority, guidance, error type and findings; a
    422 by status only (the session route's closed body differs by design, S1).
  - [proposal] The session routes' writes are checked in `tests/canary/test_widget_routes.py`,
    not `WRITE_PATHS` (a write path sends `X-Business-Id`, which a session route refuses with a
    400); the status read joins `READ_PATHS` and `OWNER_CONNECTION_PATHS`, and the route itself
    `READ_PATHS`, its red proof a leaking hand-off read (`tests/test_canary_checks.py`).
- **Step 2b (built 2026-11-24, diego): confirm, feedback, turns, UI serving.**
  `widget/confirm.py` (`POST /v1/widget/actions/{action_id}/confirm`), `widget/feedback.py`
  (`POST /v1/widget/feedback`), the rating statements in `handoffs/store.py`, `ui/pages.py` (the
  product pages and assets from `ui_dir`), `RouteSlug.FEEDBACK`, the `ui_dir` startup rules; leo's
  seven tests (`tests/widget/test_confirm.py`, `tests/canary/test_widget_confirm.py`, the route
  inventory), the feedback and turn-row tests (`tests/widget/test_feedback.py`, the canary's),
  the page tests (`tests/ui/`, `tests/canary/test_widget_pages.py`), both log canaries, and C's two
  ticket-text cases brought into parity. No migration (0009 already holds `turn_feedback`). The
  integration tests (`tests/canary/test_widget_confirm.py`, the new tests in
  `tests/canary/test_widget_routes.py` and `tests/canary/test_tool_customers.py`) are collected,
  not yet run.
  - **Widget confirm** (S6, leo): the session's `customer_ref` builds `ConfirmRequest`; the body is
    `{confirm_token}` (closed); the service and limits come from `get_confirm_service` and
    `get_confirm_limits`; outcomes map through the confirm route's own `CONFIRM_ERRORS`. Order: the
    session, the body, the session's widget (the one 404 while disabled, as step 2a's routes), the
    limits, the service.
  - [proposal] With the guards off, widget confirm answers the limiter's own typed 503
    (`guards.routes.unavailable_response`, the body a Redis outage gives) and never calls the
    service; no `guard` record is written (there is no guard).
  - [proposal] leo's (4) compares status, body and every header but `X-Trace-Id`'s value and
    `Cache-Control: no-store`: S9 puts `no-store` on every widget response and S13 keeps it off
    the confirm route.
  - [proposal] Feedback answers 201 with the body as sent (`{trace_id, rating}`); another
    session's turn (same business or not) and a made-up trace id are one 404 `turn_not_found`; a
    second rating is 409 `already_rated`, never an update; a store that cannot run is 503
    `feedback_store_unavailable` (warning `widget_store_failed`, the class name only), bounded by
    `handoff_store_timeout_seconds`. Two statements in one transaction: the session's own turn by
    business, session and trace id, then `INSERT ... ON CONFLICT (business_id, trace_id) DO
    NOTHING RETURNING id`.
  - [proposal] Feedback's window is `RouteSlug.FEEDBACK` with M7's default per-business and
    per-customer placeholders (no new setting): attempts are bounded as a session's turns are,
    and the database allows one rating per turn. Fails closed: 429 with a health business's
    guidance, 503 `limits_unavailable` with Redis down.
  - [proposal] UI serving follows Next.js's static export names: `/widget/{business_id}` →
    `widget.html` (enabled widgets only), `/staff/` → `staff.html`, `/staff/{page}` →
    `staff/{page}.html` for a page name of lowercase letters, digits and single hyphens (the
    login link's `/staff/login`; sofia names PR 5's pages so), `/_next/static/{path}` and
    `/icon.svg`. Nothing else in `ui_dir` is served (no `.txt` payloads, no other top-level
    file). The page routes are left out of the OpenAPI schema; the route inventory lists them.
  - [proposal] Every miss is one 404 with the router's own body (`{"detail": "Not Found"}`):
    `ui_dir` unset, an unknown business or a disabled widget, a page the build lacks, any path
    that is not plainly a file under the resolved `ui_dir` (segments from a fixed pattern, never
    starting with a dot, at most 8; the resolved file, links followed, must still be under
    `ui_dir`).
  - [proposal] Headers: the widget page's CSP is S9's with `frame-ancestors` its business's
    `allowed_origins` and `connect-src <public_origin>/v1/widget/` (D12 (b)); the dashboard's has
    `connect-src 'self'` and `frame-ancestors 'none'`, plus `X-Frame-Options: DENY` and
    `Cross-Origin-Opener-Policy: same-origin` (its effect checked by hand, rule 7); every page and
    asset gets `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. Pages send
    `Cache-Control: no-cache`, so a framing origin a business removes is refused at the next load
    (zara's PR 2 review); the hashed assets keep the default caching.
  - [proposal] Startup: `ui_dir` needs `public_origin` (Settings, `UI_DIR_NEEDS_ORIGIN`), and a
    `ui_dir` that is not a folder stops the app (`UiDirError`); a missing page is a 404 at request
    time, so the API starts before PR 4 is built. The page handlers are synchronous (FastAPI's
    thread pool), so a slow disk never blocks the event loop.
  - [proposal, for zara's and noah's review] Parity's exclusion list shrinks to `f-001`, `f-005`
    (`log_vehicle`) and `k-003` (`redis_vehicle`): `c-007` and `c-008` now run. The stand-in run's
    lookup also hits the ticket's scripted summary as an injection (as M7's own served c-008 test
    does), so the ticket is withheld; its real token is confirmed through each route's confirm
    route, answered by the real `ConfirmService` over a scripted row of that withheld action,
    expired (G7). Both routes: `injection:ticket_text`, a hand-off with no token, then the one 404.
    The comparison adds whether the turn carried a token and the confirm's status and body.
  - Canary: a red proof that the confirm's customer clause, not RLS, separates two sessions of one
    business: without `LOCK_ACTION`'s customer clause, session Y's confirm with X's token reaches
    X's action (a `rolled_back` audit row and a server error instead of the one 404);
    `MARK_CONFIRMED`'s clause and execute's customer check still stop the write (leo's PR 2
    review); the rating's composite key refuses another session's turn as the app role (23503);
    framing per business under `tests/canary/` (unit).
- **Step 2c (2026-11-25, diego): leo's, zara's and noah's review findings and the mutation
  probes.** Applied as found (each tightens a proposal or fixes a test; none changes a decided
  item, D1–D15, P1–P7 or S1–S19's decided wording); the three that would are open questions 7–9.
  0009 is not merged, so it is edited in place.
  - **D11 decided by the server** [zara]: `follow_up` on the message's and the press's
    `{id, queued, follow_up}` and on the status read, true only for a queued row that is neither
    urgent nor `safety` as stored (`handoffs.store.invites_follow_up`); the store's statements
    return the row's priority and reason. A raise to urgent or `safety` stops the polling. PR 4
    shows the generic follow-up and polls only when it is true.
  - **Turn rows** [noah]: `widget_turns.answer_outcome` (answered, `dont_know`, `handoff`,
    exactly on an `answer` turn; pinned to `answer.types.AnswerOutcome`), the hand-off's intent,
    and `server_latency_ms`, timed from a dependency resolved before the session lookup to the
    response built (a unit test with a slow lookup, turn and store bounds it both ways).
  - **The press is recorded** [noah]: `handoffs.pressed_at`, set by a button row and by the first
    press on an open row (`coalesce`), kept through a raise; UPDATE granted, outside S17's raise
    columns; a button row has it (CHECK).
  - **Confirm timing** [leo, zara; proposal]: startup requires `widget_confirm_timeout_seconds >
    session_lookup_timeout_seconds + guard_redis_timeout_seconds +` the write backstop (5 s) `+`
    the audit bound (2 s) (`CONFIRM_TIMING_RULE`; both constants compared with the tool code by a
    test): defaults 2 + 0.25 + 5 + 2 = 9.25 s < 15 s (arithmetic, not a measurement).
  - **Parity gate** [zara, noah]: no xfail in the stand-in run; in the seams run only with
    `/v1/agent`'s own xfail and reason; every stand-in test records `expected` (`met` or `missed`
    against the frozen `expect`), recomputed by the gate, with a closed miss list
    (`STANDIN_MISSES`, `MISS_REASONS`: j-007 and j-008 `rejected_before_guard`, l-012 and l-014
    `soft_over_escalation`) that must shrink when a case starts to reach its expectation; category
    I's scripted replies map to their output finding's term category, so H3's phrase step fires on
    both routes. The report prints the dataset version and `GITHUB_SHA`. `f-005` is replayed by id
    through widget confirm's log path; the PII line says "in the rows the route hands to the
    store (in memory)".
  - **Pages** [zara]: `Cache-Control: no-cache` on the widget and staff pages.
  - **Wording** [zara, leo]: the store timeout is bounded while Postgres answers (above); the
    confirm route's OpenAPI text says which 404 and 503 carry `X-Trace-Id`.
  - **Tests** [leo]: the LOCK_ACTION red proof runs through the shared client and expects
    `MARK_CONFIRMED`'s own `RuntimeError` (a second, un-entered `TestClient` runs on a new event
    loop and would fail in the session lookup instead); the parallel confirms and the concurrent
    presses wait for two lock waiters (`until_waiting`), never a sleep, and the confirms assert the
    audit's `executed` and `replayed`; the token test drives the turn through `POST
    /v1/widget/messages` with a stand-in guard that stores the proposal with the real store, and
    presses "talk to a person", so 0009's tables hold rows before the token is searched for.
  - **For PR 3 and PR 4** (their sections): the label's population and a resolve rule [noah]; the
    card's 404 rule and the follow-up rule [zara].
  - **Mutation probes**: 22 surviving non-equivalent mutants (of 110; 1 more equivalent), each
    killed by a probe test (19 tests), plus one mutant each for this step's latency and
    weak-evidence tests: all 24 applied alone, killed, restored byte-identical.

## PR 3 — `m8/staff-api` (diego; ananya reviews extraction review, noah the labels and export, leo the actions view, zara the queue filters) · M · after PR 2, D14
- **Migration M8-c `extraction_reviews`:** `(business_id, id, extraction_id, field, decision ∈
  {confirmed, corrected, rejected, withdrawn}, value (only when corrected, ≤ 0007's bound),
  decided_by, decided_at)`, append-only: the latest row per field wins, a change of mind is a new
  row, and an undo is a `withdrawn` row that makes the field undecided again [proposal; amended
  2026-11-30, ananya's PR 3 review]. FK to `extraction_fields` with `ON DELETE CASCADE`, so the owner's purge still
  works; hidden when the parent extraction expires (0007's `EXISTS` pattern). SELECT and column
  INSERT only.
- **Routes** (cookie and role, S5; S5's CSRF dependency on every non-GET route;
  `Cache-Control: no-store`):
  - `GET /v1/staff/handoffs?status=&system=` (urgent → high → normal, then oldest; keyset
    paging), `GET /v1/staff/handoffs/{id}` (with that session's pending actions, read-only,
    joined by its `customer_ref`), `POST .../{id}/claim` (one atomic `UPDATE ... WHERE status =
    'open' RETURNING`; a race gets 409), `POST .../{id}/resolve {label?, reply?}`.
  - `GET /v1/staff/extractions?status=needs_review`, `GET .../{id}` (values and spans as text),
    `POST .../{id}/fields/{field}/decisions`.
  - `POST /v1/staff/extractions` (admin; a thin wrapper over `ExtractionGuard` and the service;
    cut 3).
- **System hand-offs, never hiding an emergency** [zara, noah]: each queue item carries
  `system: true` when its reason is in `INFRASTRUCTURE_HANDOFF_REASONS` (guard reasons
  included). One classification: a test pins the dashboard's set to that one, and the existing
  test already places every reason in exactly one of the two sets. **An urgent item is never
  hidden by any filter and never shown as plain "system":** the system filter applies to
  non-urgent items only. An urgent `guard_error` (the red-flag screen could not run,
  `guards/agent.py:552-563`) reads "Safety check could not run: treat as a possible emergency";
  any other urgent system item (today `safety_floor_off`) reads "Urgent: the automatic safety
  step did not clear this message". `system` still excludes them from precision.
  **Tightened 2026-11-30 (zara's PR 3 review, applied as recommended; changes no Decided item;
  shesha may object):** the system filter also never hides, at any priority, a reason whose
  message the red-flag screen may never have read (`UNSCREENED_REASONS`: `guard_error`,
  `guards_not_configured`, `not_covered_language`), and each carries a fixed reading at any
  priority: `guard_error` and `guards_not_configured` read "Safety check could not run: treat as
  a possible emergency", `not_covered_language` "The safety check could not read this language:
  treat as a possible emergency". Example: a health business's high Telugu "chest pain" message,
  or a non-health high `guard_error` while H1 is a stub. They stay `system: true`.
- **Labels** [noah]: at resolve, a label is required on decision rows (`origin = turn`, reason in
  `DECISION_HANDOFF_REASONS`) and refused on system and button rows (the CHECK of PR 2). The
  metric, written now and computed in M11 (D10): "x needed of n labelled decision hand-offs with
  `origin = turn` (Wilson, `evalrun.intervals.wilson_interval`); unsure, unlabelled and
  expired-unresolved reported as counts beside it." With S17, n counts sessions' hand-offs, not
  messages, and the note says so. [proposal, noah's PR 2 review, option (b)] The label applies to
  the row's final reason after S17's raise (a raise can turn a decision row into a system row, or
  the reverse), so the metric names that population, and the hand-off turns by reason from
  `widget_turns` are reported beside it; `customer_asked` through a turn (a typed "I want a
  person") is reported apart from the other decision reasons. PR 3's migration may add `CHECK
  (status <> 'resolved' OR origin <> 'turn' OR reason IN (<system reasons>) OR staff_label IS NOT
  NULL)`, so unlabelled resolved decision rows are provably 0; the resolve then checks the rule
  against the row in the same `UPDATE`, because a claimed row can still be raised.
  **Open (noah's PR 3 review, Open question 10):** whether `unsure` is inside n, and whether the
  unit of n is the hand-off row or the session. PR 3's data assumes neither reading: every label
  (`unsure` included), the row's `count`, `raised_at`, `pressed_at` and `session_id` are stored, and
  the export carries `count`, `raised` and `pressed`, so M11 can compute either.
- **The actions view** [leo]: per pending action, only `tool`, a derived state (`pending`,
  `expired`, `executed` or `failed`; expired is `expires_at <= clock_timestamp()` by the
  database clock, as confirm's `LOCK_ACTION` (leo's PR 3 review), in
  the query), `created_at`, `expires_at`, `confirmed_at`, `finished_at`, `failure_reason`, the
  typed `result`, and the summary re-rendered by the tool's fixed template, with ticket text
  through S11's masking helper and rendered as text. Never `confirm_token_sha256` or raw
  `arguments` (model-written, untrusted, unmasked, W3).
- **Export (cut 5):** `python -m vectapilot_api.staff export-candidates --business <id>` writes
  JSONL into `evals/reports/tmp/`. Hand-off lines carry masked text only. Correction lines are
  written only when every row's business manifest says `"synthetic": true` and the environment is
  local, test or ci; otherwise the CLI refuses. Each line carries `business_id`, source table and
  id, commit, export time, `synthetic: true` and the labeller's role (never a name). The CLI
  hashes the `doc_extraction` dataset's document files without printing them and leaves out any
  extraction whose `file_sha256` matches, reporting the count (no test-split leak into a future
  dataset). Its tests use a temporary fixture directory; agents never open that dataset's
  `documents/`. **(noah's PR 3 review)** Every line records the exclusion's own state
  (`dataset_documents_hashed`, `dataset_versions` with each version's document count and its
  `freeze.json` `slots_sha256` once frozen, `excluded_extractions`), and the CLI prints the number
  hashed: today v0.1's slots are empty, so 0 are hashed and a line says so. The match is exact
  bytes against `documents/` at export time only: any later import of candidates into a dataset
  re-runs the hash check against the documents present then. Hand-off lines are **not** checked
  against any held-out set (M4's intent rows, the red-team suite, support_qa's test split) and
  carry `contamination_checked: false` [option (a), applied as recommended]: never copy them into
  such a dataset without a contamination check; option (b), an excluding hash check, waits for the
  first import.
- **Purge:** `python -m vectapilot_api.staff purge-handoffs --business <id>` (owner role, by hand)
  NULLs the text columns of expired rows and keeps their metadata (S11).
- **Tests:** canary (staff A against B's hand-offs, actions, extractions and decisions; the queue
  and review queries in `OWNER_CONNECTION_PATHS`); reviewer on an admin route → 403; S5's
  dependency on every non-GET route (wrong or absent `Origin` → 403, a form or `text/plain` body
  → 4xx, no cookie → 401); the claim race; an urgent `guard_error` item visible under every
  `status` and `system` filter combination; the actions view has no `confirm_token_sha256` or
  `arguments` key; the route inventory finds no `/v1/staff/*` route depending on
  `get_confirm_service` or `ConfirmService` and no staff query writing to `pending_actions`; the
  label CHECK both ways; the export's refusals, provenance fields and hash exclusion; the purge
  keeps labels.
- **Acceptance also shows:** the S13 diff-stat; `make check`; `make test-integration`, then 0005.
- **Part 3a (built 2026-11-30, diego): the hand-off queue.** `staff/handoffs.py` (the queue,
  detail, claim and resolve statements, the one system set, the two urgent readings, the label and
  reply rules, the keyset cursor), `staff/actions.py` (the actions view), `staff/models.py`,
  `staff/queue.py` (the four routes, `QUEUE_ROLES` joined into `ROUTE_ROLES`), migration 0010
  (the optional CHECK); unit tests (`tests/staff/test_handoffs.py`, `test_actions.py`,
  `test_queue.py`), the route inventory, the canary read paths (`STAFF_PATHS` in
  `OWNER_CONNECTION_PATHS`, both GET routes in `READ_PATHS`, a pending action under the widget bait
  session in `test_leakage.OWNER_PLANT`) with a clause red proof per statement and a no-Postgres
  red proof per route, `tests/canary/test_staff_routes.py` and 0010's tests in
  `tests/test_migrations.py`. Extraction review, the admin upload, the export and the purge are
  part 3b; the extraction-review table then takes 0011. The integration tests (the canary read
  paths and red proofs, `test_staff_routes.py`, 0010's and the store's migration tests, 0009's
  round trip now stepping through 0010) are collected, not yet run.
  - **Migration 0010** `handoffs_decision_label_at_resolve`: `CHECK (status <> 'resolved' OR
    origin <> 'turn' OR reason IN (<system reasons>) OR staff_label IS NOT NULL)`; with 0009's
    `LABEL_CHECK`, a resolved row has a label exactly when it is a decision a turn made. The
    resolve checks the same rule against the row in its own `UPDATE` and answers a typed 422
    first.
  - **One classification:** `staff.handoffs.SYSTEM_REASONS` is derived from S17's
    `reason_class` (its lowest class) and pinned equal to `INFRASTRUCTURE_HANDOFF_REASONS`, to
    0009's and to 0010's copies.
  - [proposal] The queue's default `status` is the working queue (`open` and `claimed`). The
    `status` filter never hides an urgent item that is not resolved, and the `system` filter
    never hides any urgent item (the plan's "visible under every `status` and `system` filter
    combination", read literally). Order: urgent, high, normal, then `created_at`, then `id` (a
    total order for keyset paging; the order, the cursor and a second count amended by the
    follow-up `m8/staff-unscreened` below); a page holds 1-100 items (50 by default); the cursor is
    opaque (`<rank>.<microseconds>.<id hex>`), a malformed one the one 422 `invalid_cursor`.
    **Paging can miss an item raised to urgent, or created urgent, after page 1** (zara's PR 3
    review: S17 keeps `created_at`, and urgent sorts first): every page carries `urgent_open`, the
    business's unresolved urgent items, read in the same transaction after the page, ignoring the
    cursor and both filters; PR 5 announces it and reloads from page 1 when it rises.
  - [proposal] Each item carries `system`, `urgent_notice` (the two fixed readings, on urgent
    system items only), `takes_label` and `takes_reply` (so PR 5 shows the label control on
    decision rows only and the reply box only where the widget polls), and no customer text: the
    masked message, the guidance and the reply are in the detail only.
  - [proposal] Resolve is from `claimed`, by the member who claimed it (409 `not_claimed`
    otherwise), **of the version the member read** (zara's PR 3 review): the body carries
    `seen_count` (the item's `count`; 1 to 2^31 - 1, strict) and the `UPDATE` needs `count =
    :seen_count`, so a tab opened before S17 raised or repeated the claimed row gets 409
    `handoff_changed`, never a `not_needed` label on an emergency nobody read. A member disabled while holding claims leaves those rows claimed until they
    expire; a release or reassign route (admin) is a follow-up after M8 (shesha, 2026-11-30).
  - [proposal] The one reply (D7 (a)) is refused (422 `reply_not_shown`) on an urgent or `safety`
    row, checked in the same `UPDATE`: the widget never polls those (D11), so nobody would read
    it. A reply is 1-2,000 characters, not blank, with no control, format or unassigned character
    but a line break, a tab, ZWNJ and ZWJ (Hindi and Telugu).
  - [proposal] Each store call is bounded by `handoff_store_timeout_seconds` (no new setting); a
    call that cannot run is 503 `handoff_store_unavailable`, logged as `staff_store_failed` with
    the error's class name only. A row that changed between the resolve and the read that
    explains it is 409 `handoff_changed`.
  - [proposal] The actions view shows the session's newest 50 actions; its summary is None
    whenever it cannot be rendered exactly by the template (no tool configuration, arguments that
    no longer validate, a slot or booking gone, masking failed, a masked text over the template's
    bound). A `reschedule` reads the session's booking whatever its status now (a confirmed one
    retired it). No action id is sent (not in the plan's list).
  - **Reviewer on an admin route:** part 3a has no admin route; `tests/staff/test_queue.py` pins
    the admin set (empty) and checks every member of it, so part 3b's upload is checked the day it
    is added; the dependency's 403 stays pinned on `ADMIN_PROBE`.
- **Part 3b (built 2026-11-30, diego): extraction review, the admin upload, the export and the
  purge.** Migration **0011** `extraction_reviews` (0010 is part 3a's CHECK), `staff/extractions.py`
  (the list, the detail and the decision statements), `staff/review.py` (the four routes,
  `REVIEW_ROLES` joined into `ROUTE_ROLES`), `auth.dependencies.require_same_origin_pdf`,
  `staff/export.py` and `staff/purge.py` with the CLI's `export-candidates` and `purge-handoffs`;
  unit tests (`tests/staff/test_extractions.py`, `test_review.py`, `test_export.py`,
  `test_cli_export.py`, `test_purge.py`, the PDF check in `tests/auth/test_dependencies.py`), the
  route inventory (19 session routes; the upload's PDF check), the log canary (33 escapes), the
  canary read paths (`REVIEW_PATHS` in `OWNER_CONNECTION_PATHS`, both GET routes in `READ_PATHS`,
  a decision per business in `test_leakage.REVIEW_PLANT`, a clause red proof per review statement
  and a no-Postgres red proof per route), `tests/canary/test_staff_review_routes.py`,
  `tests/staff/test_export_db.py` and 0011's tests in `tests/test_migrations.py` (0007's and
  0008's round trips now step through 0011). The integration tests are collected, not yet run.
  - **Migration 0011:** append-only decisions `(business_id, id, extraction_id, field, decision,
    value, decided_by, decided_at)`; `value` exactly on `corrected` (≤ 200, 0007's bound);
    `decided_at` is `clock_timestamp()` (two decisions in one transaction still order); FK to
    `extraction_fields` `ON DELETE CASCADE` (M6's purge takes decisions with their fields) and to
    `staff_users`, both pairing the business; RLS enabled and forced, `business_isolation`, a
    restrictive `SELECT` policy `hidden_at_expiry` (0007's `EXISTS` on the parent extraction);
    `SELECT` and `INSERT` on six named columns only (never `id` or `decided_at`).
  - [proposal] A restrictive `INSERT` policy `decided_on_a_live_field`: the app role writes a
    decision only on a field of a live extraction, and `confirmed` only on a field in `review`, by
    the database's own rule; the route's `INSERT ... SELECT` carries the same conditions and so
    inserts nothing instead.
  - [proposal, amended 2026-11-30 by ananya's PR 3 review, applied as recommended; changes no
    Decided item] Decisions: `confirmed` (the stored value, or its absence, is right; on a field
    in review only, 409 `field_not_in_review` otherwise), `corrected` (with one line of plain text,
    no space around it, no control, format or unassigned character but ZWNJ and ZWJ, and not the
    stored value: 422 `correction_unchanged`), `rejected` (wrong, no value given) and `withdrawn`
    (takes back the field's current decision; 409 `nothing_to_withdraw` without one).
    `corrected` and `rejected` are taken on accepted and absent fields too, so a silent error found
    in review (ADR 0017) is recorded, and the export names the field's stored status. 404
    `field_not_found` for an unknown name; the latest by `decided_at`, then `id`, is current (none
    when it is `withdrawn`); the detail shows the field's number of decisions beside it. The
    list's counts stay over fields in review, each field's latest decision read through the
    `extraction_reviews_latest` index (never a scan of the business's whole history per page). No
    check of a corrected value against the field's own type yet (a date, an enum).
  - [proposal] The list's `status`: `needs_review` (default; a field in review still undecided),
    `reviewed` (every field in review decided) or `complete`; oldest first, keyset paging (1-100,
    50 by default), an opaque cursor. Items carry counts only; the detail sends values and spans
    as JSON strings (E7, S9) and never the file's hash.
  - [proposal] Each review store call is bounded by `handoff_store_timeout_seconds` (no new
    setting); failure is 503 `extraction_store_unavailable`, logged as `staff_store_failed` with
    the class name only.
  - **The upload** (admin): the session's business, M6's `find_kind` and `extract_and_store`, and
    M7's `ExtractionGuard` (limits before the body, the document screen before the store, one
    `guard` record). With `guard_routes = off` it is a 503 `document_scan_unavailable` before the
    body is read: no unguarded branch (S6's rule, carried) [proposal]. S5's JSON-only rule cannot
    hold for a PDF body, so the upload carries `require_same_origin_pdf` [proposal]: the same
    Origin and Sec-Fetch-Site rules, and the request only as `application/pdf` (415 `pdf_only`),
    which like JSON is not a type a cross-site form can send without a preflight. The route
    inventory pins the PDF variant to that one route.
  - **The export** (`export-candidates`): JSONL into `evals/reports/tmp/staff-candidates/<business>-
    <UTC time>.jsonl`, a new file each run (never overwritten). `handoff_label` lines (labelled
    hand-offs, masked message only, never guidance or reply, with `count`, `raised`, `pressed`,
    `resolved_at` and `contamination_checked: false`) and `extraction_decision` lines (each
    reviewed field's current decision unless `withdrawn`, the stored and decided values, the
    field's stored status, `decided_at` and its number of decisions: the table keeps the history,
    the export sends the current decision with its count); each with `business_id`,
    `source_table`, `source_id`, `commit`, `uncommitted_changes`, `exported_at`, `synthetic: true`,
    `labeller_role` and the exclusion's state. Every file under each version's `documents/` of `doc_extraction` is
    hashed (never printed) and a decision whose extraction's `file_sha256` matches is left out and
    counted. [proposal] The whole export is refused unless the business's corpus manifest says
    `"synthetic": true` (every line says so), and also when the dataset folder is missing (no
    exclusion, no export) or git names no commit; only rows inside retention are read.
  - **The purge** (`purge-handoffs`, owner): NULLs `message_masked`, `guidance_shown` and `reply`
    of the business's expired hand-offs, keeps label, reason, priority, origin, status and times.
    [proposal] `replied_at` is NULLed with `reply`, because 0009's CHECK pairs them; keeping it
    would need a migration that changes that CHECK (open for shesha).
  - **Not covered against Postgres:** the admin upload has unit tests only (its stand-ins prove the
    session's business reaches the guard, the service and the store, and a screen that cannot run
    is the 503 with nothing stored); M6's own extraction write path stays the canary's `POST
    /v1/extractions`.
- **Review round (2026-11-30: ananya, noah, leo, zara read-only, then a mutation pass).** All
  findings applied, none rejected:
  - zara: `seen_count` on resolve; `urgent_open` beside every page; unscreened reasons never
    hidden by the system filter and read as a possible emergency (needs_shesha, applied as
    recommended); `guards_not_configured` reads like `guard_error`; a cursor walk against
    Postgres under all 12 filter combinations.
  - leo: the actions view's expiry by `clock_timestamp()`; the `pending_actions` scan matches a
    schema prefix, quotes and row locks, plus two dynamic checks (only `ACTIONS` names the table
    on any staff path; both businesses' pending actions identical around detail, claim and
    resolve); a tools-configured canary test (a masked ticket summary, each slot read from its own
    business) with a red proof for `SLOT`'s and `BOOKING_SLOT`'s business clauses.
  - ananya: `withdrawn` and decisions on accepted and absent fields (both needs_shesha, applied as
    recommended); the list's per-field latest read; `correction_unchanged`; the decision count on
    export lines; the upload's screen-failure test.
  - noah: the exclusion records itself; hand-off lines carry `count`, `raised`, `pressed`,
    `resolved_at`, decision lines `decided_at`; `contamination_checked: false` (needs_shesha,
    option (a)); the purge test compares every column but the purged four, on a row that was
    claimed, raised and pressed. The metric's n is Open question 10.
  - Mutation pass (90 of 103 non-equivalent mutants killed before): one unit probe per survivor,
    each confirmed to kill its mutant (applied, run red, restored byte-identical): H05/H06 (the
    queue's order and strict keyset), A04 (stored outcome before the clock), X09 (the review list's
    strict keyset), A06/A12 (the newest 50 actions), A08 (a reschedule reads the session's own
    booking), H18 (the reply rule's SQL equals D11's), H27 (`replied_at` exactly with a reply), X07
    (`needs_review` while a field in review is undecided), R07 (a line separator inside a
    corrected value), M04 (no control but a line break and a tab in a reply), Q06 (the store
    bound is the setting).
- **Follow-up `m8/staff-unscreened` (2026-11-30, diego; its own PR right after #91 merges).**
  shesha decided: an unscreened hand-off below urgent (`UNSCREENED_REASONS`: `guard_error`,
  `guards_not_configured`, `not_covered_language`) reads "treat as a possible emergency", so it
  sorts right after every urgent item and is always counted (it reaches page 1 while the urgent
  and unscreened items ahead of it fit there; zara's wording, 2026-11-30). API only, no
  migration.
  - **Order:** rank 0 urgent, 1 unscreened below urgent, 2 high, 3 normal; then `created_at`, then
    `id`. One rule, `staff.handoffs.queue_rank`, and its SQL `RANK_SQL` (a `CASE`), the same
    expression in `QUEUE`'s ORDER BY and its keyset; a unit test evaluates the `CASE` for every
    priority and reason against `queue_rank`. Since S17's unscreened class (below), a row leaves
    rank 1 at the same priority only for `safety` (it moves later, so one walk may show it twice,
    never miss it, and `unscreened_open` falls by one); a higher priority still raises an
    unscreened row whatever its class (open question 12 (e)).
  - **The cursor:** `v2.<rank 0-3>.<microseconds>.<id hex>`, still opaque. PR 3's first cursor
    (`<priority rank 1-3>.<microseconds>.<id>`) cannot be continued correctly under the new order
    (it would skip unscreened items nobody was shown), so the route still takes its form and
    refuses it: the one 422 `invalid_cursor`, nothing read (the dashboard already reloads from
    page 1 on a 422). Any other form is the closed 422 `invalid_request`, as before.
  - **`unscreened_open`** beside `urgent_open` in every page: the business's items below urgent
    with an unscreened reason that are not resolved and not expired ("unresolved" exactly as
    `URGENT_OPEN`), so an urgent unscreened item is counted in `urgent_open` only. Its own
    statement `UNSCREENED_OPEN` with its own business clause, read after `URGENT_OPEN` in the same
    transaction, ignoring the cursor and both filters.
  - **Tests:** unit (`tests/staff/test_handoffs.py`: the rank rule and its SQL for every priority
    and reason, both counts' predicates for every priority, reason and status, the statement pins,
    the cursor's round trip at every rank, retired and malformed cursors; `test_queue.py`: the
    response field and statement order, a retired cursor is the typed 422 reading nothing);
    canary (`test_leakage`: the count red proof parametrized over both counts, with one high
    `guard_error` planted per business by `read_paths.plant_unscreened_handoff`;
    `test_staff_routes`: an unscreened high and normal item created after a page of high and
    normal items reach page 1 and are counted; the count takes claimed items, not resolved, urgent
    or another business's, under every filter and a cursor; the 12-combination walk now includes
    unscreened rows of two priorities). The integration tests are collected, not yet run.
  - [proposal] No separate `READ_PATHS` entry for the count: a number cannot carry a canary, so
    its positive control would be vacuous; the queue read path runs it on both connections and
    the red proof compares the two roles' numbers.
  - [proposal] PR 5 (`m8/staff-ui`) follows: `QUEUE_CURSOR` becomes
    `/^v2\.[0-3]\.[0-9]{1,17}\.[0-9a-f]{32}$/` (today's pattern makes every page with a next
    cursor unreadable), and `unscreened_open` is announced and reloads from page 1 when it rises,
    as `urgent_open` (S18: the count only, no text). Also (zara 4, noah 5, noah 7):
    - **Merge order:** PR 5 and this PR land together, or PR 5 reads both cursor forms until this
      one merges; otherwise a queue of more than one page shows "could not be loaded", urgent
      items included.
    - **A net count misses a swap** (one unscreened item resolved while another arrives behind
      the cursor): PR 5's page-1 unseen rule covers every item of rank 0 or 1 (`urgent_notice` set
      below urgent, as well as urgent), keyed by id and `count` (a raise of a row page 1 already
      showed changes its `count`), not only `unscreened_open > before`.
    - **Fixtures and parsing:** `apps/web/fixtures/staff/queue.json` gets `v2` cursors and an
      `unscreened_open` value (the fixture guard validates against the closed
      `QueuePageResponse`, which requires it), `readQueuePage` reads `unscreened_open`, and unit
      tests cover the reload when it rises.
    - **Wording:** both counts include claimed items: the dashboard says "not resolved", never
      "open" (`status=open` means unclaimed).
  - **The `status` filter** [proposal, open question 12 (b); was the builder's open question,
    zara and noah both recommended the bypass, applied]: it never hides an unscreened item below
    urgent that is not resolved, as for an unresolved urgent item (`OR URGENT_OPEN_SQL OR
    UNSCREENED_OPEN_SQL`), so under every filter the list shows every row the two counts count.
  - **Review round (2026-11-30: zara, noah read-only, then noah's mutation pass).** Applied:
    - zara 1 / noah 1 (major, needs shesha, open question 12 (a)): S17's unscreened class
      (`handoffs.store`: `ReasonClass.UNSCREENED` between `DECISION` and `SAFETY`, in
      `reason_class`, `reason_class_sql` and so `RISES`; `UNSCREENED_REASONS` moves there and
      `staff.handoffs` re-exports it; `SYSTEM_REASONS` is the `SYSTEM` and `UNSCREENED` classes,
      the same members, so the pins to `INFRASTRUCTURE_HANDOFF_REASONS`, 0009 and 0010 hold; no
      migration). Tests: the hand-written 12-pair order in `tests/handoffs/test_store.py` (unit,
      in-memory store, and against Postgres in `test_widget_routes.py` through the same pairs),
      both scenarios in `test_z3s_sequences`, a unit property (at equal priority only `safety`
      takes a row out of rank 1), and `test_staff_routes.py`'s
      `test_s17_never_overwrites_an_unscreened_row_with_a_screened_one_at_equal_priority`.
    - zara 2 / noah 4 (needs shesha, open question 12 (b)): the status bypass above; the
      every-filter test, the 12-combination walk (every row of rank 0 or 1 under every
      combination) and the count test (`status=claimed` and `status=resolved` show the open
      unscreened item) say so, and a unit test evaluates the bypass for every priority, reason
      and status.
    - zara 3 / noah 2:
      `test_an_unscreened_item_created_or_raised_behind_the_cursor_is_counted_beside_it` (a new
      high `guard_error` and a normal decision row raised to one, both behind a cursor in rank 3:
      missing from page 2, `unscreened_open` 0 → 2, both on a fresh page 1; then the raise to
      `safety` moves the row to rank 2 and the count falls to 1).
    - zara 4 / noah 5 / noah 7: the PR 5 entry below.
    - zara 6: the wording above and in `staff/handoffs.py`.
    - noah 6: `test_neither_count_takes_an_expired_row_even_on_the_owners_connection` (an
      expired urgent and an expired high `guard_error`, both unresolved, planted by the owner).
    - Mutation pass (12 mutants, 8 killed): one probe per survivor, each run against its mutant
      and the source restored byte-identical (sha-checked): M02 (the keyset's whole tail,
      `test_the_keyset_is_exactly_the_order_tuple_after_the_cursor`), M07 (`ge=0` on both counts,
      `test_a_negative_count_is_no_queue_page`), M09 (a retired cursor's 17 digits, unit and
      route), M10 (both patterns anchored as the route searches them, unit and route).
    - Not applied as asked, with the reason: noah 3 (a server-side `ahead_changed_at`, needs
      shesha): the unseen-(id, count) rule on PR 5's page-1 poll (below) closes the same swap with
      the same reach (an item that cannot reach page 1 cannot be shown by a reload either) and no
      new field; the timestamp stays open question 12 (c). zara 5 (a high `safety` created or
      raised behind a cursor in rank 3, no recommendation given): recorded in Risks, open
      question 12 (d).

## PR 4 — `m8/widget-ui` (sofia; zara reviews the hand-off and guidance states, leo the confirmation card) · L · starts after PR 1, merges after PR 2 · D2, D8, D9, D11
- **Packaging** [D2 (i)]: one Next app, `apps/web`, with the product pages built for the API's
  `ui_dir` only. The Pages artefact contains no widget or staff page that can call an API (a CI
  check on `out/`). Ids are read from the path or query in the client (static export: no
  request-time routing). Read `apps/web/AGENTS.md` and the installed Next docs first (rule 7).
- **States** (sofia's targets §2.2): greeting with "AI assistant" disclosure and an always-present
  "Talk to a person" in one place (3.2.6); the config route fetched here, its guidance kept in
  memory (S16); the session created lazily on the first send or "talk to a person" (S14);
  composing with a live counter at 2,000 code points (`Array.from(text).length`, S16) and no send
  during IME composition; one honest "working" status, no invented stage labels; `answer` with
  citation chips only under S9; `reply` with a provenance label; confirmation card (below);
  `handoff` (guidance first as `role="alert"` with `lang="en"`, then the follow-up text only when
  the response's `follow_up` is true (PR 2's server rule, D11: queued and neither urgent nor
  `safety` as stored; a missing field counts as false; zara's PR 2 review) and no turn hand-off on
  the session carried guidance (S8 as amended, Z4 (b)); otherwise D11 (b)'s `urgent_follow_up`
  when queued, or nothing; polling only while the status read's `follow_up` is true and the
  session is cleared (Z4 (b)); open cards dropped for urgent and `safety`, S8); 429 with a
  `Retry-After` countdown; network error; client timeout; session expired; 422
  over length; "End chat" (revokes, clears, S18). Every non-success state shows the guidance
  first and keeps the typed message (S16). The widget never re-sends a message by itself; a
  manual retry after a timeout says "your last message may still be processed" (D15). Client
  timeouts for messages and confirm come from the session response, not hard-coded (P7).
- **The confirmation card** [leo]: summary in English with `lang="en"` and a label, expiry as
  text, Confirm and Not now, both disabled while a confirm is in flight, and a line saying only
  the Confirm button confirms (typing "yes" starts a new turn with no history, S13). Per response:

  | Response | Card says | Then |
  |---|---|---|
  | 200 | the fixed executed message | done |
  | 409 | the fixed failure sentence | done |
  | 404 `action_not_found` (this session, this token) | "Expired, nothing was done" (provable: an executed action returns its stored result whatever its expiry, `actions/confirm.py:15-17`) | done |
  | any other 404 (`widget_not_found`: the widget was disabled) | as 401: it does not claim nothing was done (zara's PR 2 review) | guidance (S16) |
  | 503 `confirm_failed` or `limits_unavailable` | "Not done yet"; after an unknown outcome "We could not check yet" (step 4c) | retry with the same token |
  | 503 `outcome_unknown`, client timeout, network error | "We are checking"; never "nothing happened" | one automatic retry with the same token, then a manual retry with the same token until expiry, plus "Talk to a person" |
  | 429 | a countdown | the same token |
  | 401 | session expired; after an unknown outcome, it does not claim nothing was done | guidance (S16) |
- **i18n** [D9]: typed dictionaries `en`, `hi`, `te` for non-safety chrome; the AI disclosure,
  "Talk to a person", "not for emergencies" and the confirm card's safety lines come from the
  `en` dictionary with `lang="en"` and a label until a native reviewer signs off; follow-up texts
  come from business configuration per language; business text verbatim with its own `lang`; a
  completeness check (every key, same placeholders) run in the web job.
- **Tests:** `node --test` (Node 24's type stripping; verify on build day) for the state logic
  (one test per non-success state showing the guidance; one per confirm-card row; urgent
  hand-offs never render `handoff_follow_up`; a `follow_up: false` press after an emergency, and
  a response without `follow_up`, render no generic follow-up and do not poll (PR 2's fixtures
  carry the field); Redis down at the first message shows guidance and
  contact fallback and no "a person will reply"), S9's invariant and its XSS fixtures, unknown
  kinds, the retry rule, a Telugu string near the 2,000-code-point bound, a storage spy (only the
  session-token key is ever written), and the i18n check, as a new step in `web (lint, build)`
  (job name unchanged); ESLint `react/no-danger: error` and `no-console` on the product pages;
  a pytest fixture guard in the `api` job validates every `apps/web` fixture against the API's
  models; S10's route-list test; under D8 (a), a new non-required `web e2e` job: every state at
  360×800 and 1280×800, keyboard only, reduced motion, en/hi/te, axe per state with "How we will
  know"'s pass rule (tags, zero violations, disabled rules listed in the PR), `retries: 0`, the
  API stubbed with `page.route` and a catch-all route that fails the test on any unstubbed request
  (so it stays at $0 and closed), and one e2e check that guidance shows on a network error.
- **Compose:** the built UI mounted read-only into `api` as `ui_dir` (takes effect at the next
  `make up`). A local demo host page frames the widget from an allowed origin.
- **Step 4a (built 2026-11-24, sofia, on fixtures; the plan's split point): packaging, state
  logic, every state, i18n, unit tests, lint rules, the CI step.** `apps/web`: `next.config.ts`
  (two builds), `src/app/layout.product.tsx`, `product.css`, `widget/page.product.tsx`,
  `src/widget/` (`api/`, `core/`, `i18n/`, `ui/`, `tests/`), `fixtures/widget/`, `scripts/`
  (`check-site-out.mjs`, `check-i18n.ts`, `test-hooks.mjs`), `eslint.config.mjs`, `README.md`;
  `ci.yml` (`web (lint, build)`, name unchanged: `test:unit`, `check:i18n`, `build:ui`,
  `check:out`) and `deploy-site.yml` (the `out/` check on the Pages artefact before upload).
  No package beyond D8's two; no Next.js server; no change under `apps/api`, `packages`, `evals`
  or `data/safety`.
  - [proposal] **Two builds by `pageExtensions`.** `npm run build` sees only `page.tsx` and
    `layout.tsx` (the team site, `out/`); `npm run build:ui` (`VECTAPILOT_UI_BUILD=product`) sees
    only `*.product.tsx` and exports to `out-ui/` (with `output: "export"` a custom `distDir` is
    the export folder, `next/dist/export/utils.js`; build files stay in `.next/`, so the builds
    run one after the other). `check:out` fails on any file of `out/` that names `/v1/` or a path
    starting `widget` or `staff`, and needs `out-ui/widget.html` and a file naming `/v1/widget/`
    (the positive control). The widget reads its business from `/widget/{business_id}` and only
    `lang` from the query (S18).
  - **States** as listed above, in `core/controller.ts` (requests, no React, every browser
    dependency injected), `core/view.ts` (what each state shows, pure) and `ui/WidgetView.tsx`
    (markup, text only). Lazy session; the session's timeouts (P7: 65 s and 15 s in the
    fixtures); one automatic retry only for confirm, never for a message.
  - [proposal] **Hand-off honesty without the row's priority.** PR 2's `HandoffQueued` is
    `{id, queued}` (no priority) and "talk to a person" returns the session's open row whatever
    made it (S17). The row holds the highest priority of every hand-off on the session, so the
    widget shows `handoff_follow_up` (and polls) only when it created the session, has seen
    every turn's outcome since, and saw no urgent or `safety` hand-off. After a message whose
    outcome is unknown (client timeout, network error, a 5xx other than the lookup's typed 503)
    the row may have been raised: no follow-up and no polling on that session from then on.
    Adding `priority` to `HandoffQueued` would only let an adopted session show the follow-up;
    safety does not need it.
  - [proposal] Resolved without a reply: polling stops and the follow-up gives way to the
    contact fallback. A poll's 429 or 503 waits for the next 5 s tick; a 404 stops polling.
  - [proposal] After an urgent hand-off the guidance stays pinned for the rest of the view,
    also above later successes.
  - [proposal] `dont_know`, an answer `outcome = handoff`, and an `answered` answer without
    sources show "no answer found", the guidance and the contact (treated as not a success).
  - [proposal, replaced in step 4c] The contact fallback shows in every state that is not a
    success except an urgent stored hand-off (D11's text or nothing). Now: in every state that is
    not a success, urgent included (zara's review; S8 as decided).
  - [proposal] A message's 4xx other than 401, 422 and 429 (a widget disabled since:
    `widget_not_found`) ran nothing: "not sent". A 5xx may have run: "may still be processed".
  - [proposal] Timings P7 does not name (configuration, unmeasured): 15 s client bound for the
    config, session, hand-off, poll and end calls; the one automatic confirm retry after 2 s; a
    429 without a delay waits 30 s (since step 4c a message's 429 only informs; a session-creation
    429 still blocks Send). One message at a time: Send is disabled while a message or a
    confirm is in flight.
  - [proposal] **The config route carries P7's two timeouts** (`message_timeout_seconds`,
    `confirm_timeout_seconds`), so a reload can adopt the token in `sessionStorage`. PR 2's
    `WidgetConfigResponse` does not (closed model), so today a reload drops the stored token and
    the next send opens a new session lazily; the old one expires at its absolute lifetime (P1).
  - [proposal] Requests: `credentials: "omit"` (the staff cookie shares the origin under D12 (b)),
    `redirect: "error"` (a bearer token never follows a redirect), `cache: "no-store"`, and the
    default `mode`: under the page's `Referrer-Policy: no-referrer` a `same-origin`-mode POST sends
    `Origin: null` (Fetch, "append a request `Origin` header"), which PR 1's same-origin check
    refuses. Checked in headless Chromium: the session POST carried the page's origin.
  - [proposal] Safety text (`i18n/safety.ts`, English, `lang="en"`, labelled in a hi or te UI):
    the AI disclosure, "Talk to a person", "This chat is not for emergencies.", the reply's
    provenance and every confirmation-card line, for zara's and leo's review. hi and te chrome
    drafted by Claude and labelled unreviewed in the UI (open question 2).
  - [proposal] The accent colour is re-checked in the client (4.5:1 against white text, else a
    default); white is the text colour on it (PR 1 asked).
  - [proposal] Lint on the product pages beyond `react/no-danger` and `no-console`:
    `react/jsx-no-script-url`, `no-eval`, `no-implied-eval`, `no-new-func`, and restricted Web
    Storage (except `ui/browser.ts`), `postMessage`, `message` listeners, `document.title`,
    `document.cookie`, `innerHTML`, `insertAdjacentHTML` and `document.write`; type-only imports
    as `import type` (the unit tests run the sources with Node's type stripping). Each rule
    proven to fire on a bad sample, and none on a team-site file.
  - [proposal] Keyboard focus never falls to the page when the focused control goes: to the card
    after its answer, to "Start a new chat" after "End chat", then to the message box. The
    composer and then the guidance are scrolled into view, instantly, the guidance winning on a
    phone.
  - [proposal] `node --test` loads `.tsx` through a 30-line hook over TypeScript's own
    `transpileModule` (already a dev dependency); each test times out at 10 s.
    `tsconfig.json` gains `allowImportingTsExtensions` and `erasableSyntaxOnly` (what type
    stripping needs).
  - **Fixtures** follow PR 1's merged models and PR 2's working tree as read on 2026-11-24
    (`MessageResponse`, `HandoffQueued`, `HandoffStateResponse`); each case's `model` names its
    class. A one-off local run (PR 2's source, main's API venv, no bytecode written) validated
    58 of 58 cases, and failed on the earlier `{id, queued, priority}` shape as a red proof.
  - **Tests:** 132 unit tests in 7 files (every non-success state with guidance first; each
    confirm-card row; urgent never with `handoff_follow_up`; Redis and Postgres down at the first
    message; S9's invariant and XSS fixtures over every state; unknown kinds; the retry rule; a
    Telugu text at 2,000 and 2,001 code points; a storage spy; S10's route list and source scan;
    the i18n check's red proofs), and a mutation probe of the hand-off rules (9 mutants, 9
    killed).
  - **Checked in a real browser** (a one-off headless Chromium script outside the repo, not the
    4b job): `out-ui/` at `/widget/sunrise-clinic` under S9's CSP, every API call stubbed and any
    other request failing; greeting, urgent hand-off, network error and confirmation card at
    360×800 and 1280×800, and the hi greeting: axe (`wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`,
    `wcag22aa`) with zero violations, no CSP violation, no horizontal overflow, the guidance on
    screen with no animation, no session on page load, only the session key in
    `sessionStorage`, no confirm token in the DOM, focus returned as above, and the working dots
    still under reduced motion. Automated results are a floor, not a conformance claim.
  - **Pending on PR 2:** the pytest fixture guard in the `api` job (added when PR 2 merges, from
    the `model` names); widget confirm (PR 2b; fixtures follow the agent route's confirm, re-checked
    when built); UI serving (how a missing or empty `ui_dir` is treated is PR 2's to define; the
    compose mount is step 4b's); the config-timeouts proposal above.
  - Feedback controls are not in PR 4's state list and are not built (§6 table: the real stack
    shows no answered turn).
- **Step 4b (built 2026-11-24, sofia, on fixtures): the `web e2e` job, the compose mount, the
  demo host page, the bundle measurement.** `apps/web`: `playwright.config.ts`, `e2e/`
  (`widget-states`, `confirm-card`, `embed`, `motion` and `harness` specs; `support/serve.ts`,
  `stack.ts`, `checks.ts`, `widget.ts`), `demo/host.html`, `scripts/demo-host.ts`,
  `scripts/measure-js.mjs`, `fixtures/widget/end-session.json`, `package.json` (`test:e2e`,
  `demo:host`, `measure:js`; no new package: D8's two, installed with Chromium on shesha's yes),
  `.gitignore`, `README.md`; `ci.yml` (new job `web e2e`, not required, and the header comment);
  `infra/compose.yaml`. Still no change under `apps/api`, `packages`, `evals` or `data/`.
  - **The job** (`web e2e`, D8 (a)): `npm ci`, `npx playwright install --with-deps --only-shell
    chromium`, `npm run build:ui`, `npm run test:e2e`; 15-minute limit. Not required until shesha
    changes the setting (rule 1), after its run and flake counts across M8's PRs (PR 6).
  - **The pass rule as built:** every state at 360×800 and 1280×800 (two projects), in en and hi
    at sunrise-clinic and te at paws-and-co, keyboard only (Tab to reach, Enter to use, the focus
    ring checked at every stop), `prefers-reduced-motion: reduce`; per state: the guidance check
    (first, verbatim, `role="alert"`, `lang="en"`, on screen, no animation; absent on success),
    no horizontal overflow, axe with `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`, `wcag22aa` and
    zero violations of any impact, and one Tab round with a visible ring everywhere.
    **Disabled axe rules: none.** `retries: 0`. The API is stubbed with `page.route`, and a
    catch-all records and refuses every other request; the teardown fails on any such request, any
    page error or any console error the test did not cause on purpose (CSP violations land
    there). The one required network-error check is "network error: guidance shows, the message is
    kept" (`e2e/widget-states.spec.ts`), in every language and project.
  - **Run (local, 2026-11-24; Node 24.21.0, `@playwright/test` 1.65.0, Chromium 158.0.8127.18, axe-core
    4.14.0, macOS):** 268 tests, 268 passed, 0 flaky, 0 retried, in about 57 s with 4 workers:
    widget states 26 × 3 languages × 2 projects = 156; confirm card 14 × 3 × 2 = 84; embed 3 × 2
    businesses × 2 = 12; motion 2 × 2 = 4; harness 6 × 2 = 12. The clock-dependent tests (client
    timeout, polling) passed 4 of 4 repeats. The first CI run gives the Ubuntu numbers.
  - **D3, checked (rule 7), Chromium only:** a framed widget's `sessionStorage` is partitioned by
    the top-level site. The token written while framed by the allowed origin was not visible to
    the same origin opened top level in the same tab (`e2e/embed.spec.ts`). Safari and Firefox
    are for the manual pass.
  - **Bundle sizes (noah's request; "How we will know"'s one M8 measurement).** Method
    (`npm run measure:js`, `scripts/measure-js.mjs`): every external `<script src>` of the
    exported HTML, each file once, gzipped by Node's zlib at its default level, summed; Node
    24.21.0, `next` 16.4.5, `NEXT_TELEMETRY_DISABLED=1`, no base path. M0's 182.7 KB used a method
    it did not record, so it is not compared.

    | Page | Before: `main` at 763424e | After: `m8/widget-ui`, working tree on 763424e |
    |---|---|---|
    | Team site `/` (`npm run build`, `out/index.html`) | 9 scripts, 705,162 B raw, **222,317 B gzipped** | 9 scripts, 705,162 B raw, **222,317 B gzipped** (unchanged; HTML 17,545 → 17,536 B gzipped) |
    | Widget `/widget/{id}` (`npm run build:ui`, `out-ui/widget.html`) | no such page | 7 scripts, 616,895 B raw, **189,385 B gzipped** (HTML 2,265 B gzipped) |

    "Before" was built from `git archive 763424e` in a scratch folder with this tree's
    `node_modules` (the lock diff adds only the four test packages, so the bundled packages are
    the same). The chunk holding the widget's code is 14,682 B gzipped; the other six chunks are
    Next's and React's runtime (told apart by their content, not measured per package). Measured
    again at PR 6 (item 3) after PR 2.
  - **Compose:** `VECTAPILOT_UI_DIR=/app/ui` and `../apps/web/out-ui:/app/ui:ro` on `api`. It
    changes nothing until PR 2 serves `ui_dir` (main's `config.py`). It takes effect at the next
    `make up`; Docker creates a missing folder as an empty one, so build the UI first; each build
    replaces `out-ui/`, so restart `api` after a rebuild. Not run here (no Docker in this step).
    A three-way merge of this file with PR 2's working tree (`git merge-file`) has 0 conflicts and
    keeps both settings.
  - **The demo host page:** `npm run demo:host -- --business <id>` opens Chromium on that
    business's allowed origin with `demo/host.html` framing the widget. Fixtures by default (closed,
    $0; every message gets today's real-stack answer, an urgent hand-off); `--stack` passes the
    widget's requests to `http://localhost:8000` through Playwright; `--check` runs headless and
    exits. Checked: `--check` passes for both businesses on fixtures, and `--stack` against a
    throwaway local server that served `out-ui/` as PR 2 will (the session POST arrived with
    `Origin: http://localhost:8000`, no `Referer`).
  - [proposal] **No server in the e2e:** the browser context serves `out-ui/` and the stubs at
    `http://localhost:8000` through `page.route`, so the run is closed by construction and port
    8000 may be in use. The page's headers are S9's text as the plan writes it
    (`widgetPageHeaders`, `connect-src` narrowed to `/v1/widget/` under D12 (b), `frame-ancestors`
    read from `data/widget/`); when PR 2 lands, compare them with its header test and keep the two
    equal.
  - [proposal] **The demo's allowed origin exists only inside the browser.** Adding
    `http://localhost:<port>` to a business's `allowed_origins` instead was rejected: the loader
    accepts http origins only in `local`, so the test and ci settings would refuse to start.
  - [proposal] **Fixture bodies adapted per business** in the e2e and the demo, types unchanged:
    the token's prefix and `ui_language`, and the guidance in a hand-off turn or a 429 body
    (`adaptBody`). The new `end-session.json` (204 with `model: "none"`, 401 `TypedError`) needs
    the pytest fixture guard to accept an empty 204.
  - [proposal] **Timers in the e2e run on `page.clock`** from 2026-11-24 12:00 UTC (`timezoneId:
    "UTC"`, `locale: "en-IN"`), and time is moved only once the request under test has reached
    its stub (a held reply's `arrived`): moved earlier, the session call's 15 s bound fires
    instead (found and fixed while building).
  - [proposal] **360×800 is a narrow desktop viewport**, not a mobile emulation (no touch, no
    mobile user agent): the matrix is keyboard only. Touch and VoiceOver on an iPhone stay in the
    manual pass.
  - [proposal] **The harness proves it can fail** (`e2e/harness.spec.ts`): an unstubbed request,
    an unstubbed API call, the CSP refusing `/v1/answer` from the widget page (S10 in the
    browser), an axe violation, a hidden focus ring, and animated or relabelled guidance each make
    their check fail.
  - [proposal] **CI downloads the headless shell on every run**, with no cache and no artifact
    upload. Uploading traces on failure would need `actions/upload-artifact` at a major checked
    with `gh api` first (PR 1's failed `setup-uv` ref).
  - [proposal] **The widget's 189 KB gzipped is mostly framework runtime.** Whether the iframe
    needs a lighter runtime is a question for M10's hosting, measured again at PR 6; no change
    now.
  - [proposal] **`out-ui/` also holds `public/`'s files** (the 9 team avatars, `404.html`, the RSC
    `.txt` files): Next copies `public/` into every export. PR 2 should serve only
    `/widget/{business_id}`, `/_next/static/` and `/icon.svg` from `ui_dir`, as the e2e does.
  - **Pending on PR 2** (besides 4a's list): the header comparison above; `make up` with the
    mount and the widget on the real stack (PR 6's local smoke).
- **Step 4c (built 2026-11-24, sofia, on fixtures): zara's and leo's review findings and the
  mutation review's probes.** No package, no new file outside `apps/web` and this plan; still no
  change under `apps/api`, `packages`, `evals` or `data/`.
  - **Hand-off honesty (zara, S8, D11).** "Talk to a person" answered while a message is in
    flight (when its request went out or when it answered) shows no `handoff_follow_up` and does
    not poll: that message may still raise the row (S17); the message's own result decides. A
    turn the widget cannot read (an unknown kind, a malformed hand-off, a 200 that is not JSON),
    and a non-hand-off turn whose body names a hand-off row, count as an unknown outcome (no
    follow-up, no polling on that session from then on).
  - **The contact fallback in every state that is not a success, urgent included** (zara; S8 as
    decided: D11 forbids a reply prompt or an ETA, and the contact list is neither). An urgent
    hand-off at a business without guidance (platform red flags apply to every business type) is
    no longer a dead end.
  - [proposal] **Two guidance headings** (zara; safety text, English, `lang="en"`): an urgent or
    `safety` hand-off's guidance, and the guidance pinned after it, is headed "Safety
    information"; every other state that is not a success heads it "If this is an emergency:",
    so a network blip never reads as an instruction to call emergency services. The lines stay
    verbatim (S8).
  - [proposal] **A confirm that is not definite shows the guidance and the contact** (zara, S16):
    a new notice, `confirm_problem`, for "We are checking", "We could not check yet", "Not done
    yet" and a 429 (the 429 body's own guidance first, else the cached copy); a later definite
    answer clears it. The card says what happened; the status line stays empty.
  - [proposal] **A message's 429 no longer disables Send** (zara): the countdown informs, the
    server's limiter decides, and a red-flag message skips it (M7 G1), so it still reaches staff
    as an urgent hand-off. A 429 on session creation still blocks Send (no red-flag path there).
  - [proposal] **"End chat" keeps the pinned guidance** after an urgent hand-off (zara: public
    configuration, not customer data; the customer may be leaving to act on it), also after
    "Start a new chat"; the transcript, both tokens and the urgent state of the old session go.
  - [proposal] **A configuration it cannot read still shows its guidance** (zara): the config
    route's `guidance` and `guidance_language` are read on their own and shown first in the
    "unavailable" state with their declared language (a language tag pattern, else nothing); the
    rest fails closed as before. An accent colour it cannot read is ignored (the default accent).
  - **Lint (zara):** S18's rules now match any object (`parent.postMessage`, `window.top?.`,
    `globalThis.localStorage`, `self["sessionStorage"]`, `caches`) and any `message` listener named
    by a non-literal; `ui/browser.ts` lifts only the `sessionStorage` entry. Browser specs may not
    import `test` from `@playwright/test` (`no-restricted-imports`). Proven on 25 red samples via
    `eslint --stdin`, with 5 controls clean (a `focusin` listener, `browser.ts`'s
    `sessionStorage`, a team-site file, an `expect` import, a support module).
  - **"Connection lost" (zara):** `networkError` is "The connection to the chat was lost." (hi and
    te updated, unreviewed): the old text claimed the message never arrived and nudged a re-send.
  - **The card (leo).** After an unknown outcome no later answer says "not done":
    `confirm_failed`, `limits_unavailable` and a 404 other than `action_not_found` keep "We could
    not check yet" with the same token and a manual retry, and a 429 keeps the unknown-outcome line.
    Only `action_not_found` is "Expired" (PR 2b's `widget_not_found` ran nothing: "Not done yet",
    token kept). "End chat" is disabled while a confirm is in flight or its automatic retry is
    pending; ended with an unknown outcome, the ended view says "We could not check whether this
    was done. Talk to a person to check." A confirm cut off by a 401 elsewhere counts as an
    unknown outcome. The card's 429 line is fixed ("You can try again shortly.") and its seconds
    are shown with `aria-hidden` (the card sits in the live log), counted from the answer, not
    the last tick. Card buttons and `confirm()` also wait while "End chat" runs.
  - **(a) A card offered after an urgent hand-off arrives dropped** (leo's finding 5, L5;
    zara's note; **decided (a), 2026-11-24, shesha: "Keep (a)"**): its token is never kept, so
    nothing is confirmed in a chat that had an urgent hand-off; a new chat can confirm again.
    Chosen over (b) "follow the table" because it keeps "Talk to a person to check" from
    following the guidance, and it makes "an urgent hand-off while a confirm runs" unreachable,
    so the half-rule in `#runConfirm` was deleted.
  - **Reflow (found by the new XSS browser test):** a long unbroken untrusted string overflowed at
    360 px inside flex rows (a quick reply, a citation chip). `overflow-wrap: anywhere` on the
    widget's root (inherited by every text) and a wrapping chip row fix it (WCAG 1.4.10).
  - **Browser checks added:** `expectStateChecks` also asserts `localStorage`, IndexedDB and Cache
    Storage are empty and `sessionStorage` holds at most the token's key; the guidance's heading
    per state; the embed host page records every `message` event (none arrive, S18);
    `e2e/xss.spec.ts` sets a canary from payloads in the config (name, greeting, quick reply,
    contact, both follow-ups, guidance), an answer, a citation's title and excerpt, a reply, a
    card's summary and a staff reply: nothing runs, no element or handler is created, no dialog.
  - **Tests:** 221 unit tests in 7 files (132 before: zara's and leo's findings, the mutation
    review's 29 probes adapted, parse tests for the new readers). Mutation check in a scratch copy
    (node_modules linked, nothing written to the repo): 79 mutants, 43 of the review's 44
    survivors adapted to the moved code (the 44th, F09, targeted the deleted half-rule) plus 36
    reverts, one per fix; 76 killed by the unit suite, one (the reflow rule) by the browser test
    (7 px of overflow at 360 px without it), two equivalent: an in-flight card dropped by an
    urgent hand-off (unreachable under (a)) and "not done" without the unknown line (unreachable
    after leo's first fix, kept as leo asked).
  - **Run (local, 2026-11-24; Node 24.21.0, `@playwright/test` 1.65.0, Chromium headless shell,
    macOS):** 306 tests, 306 passed, 0 flaky, 0 retried, in about 1.1 minutes with 4 workers:
    widget states 29 × 3 languages × 2 projects = 174; confirm card 17 × 3 × 2 = 102; embed 3 × 2
    businesses × 2 = 12; motion 2 × 2 = 4; harness 6 × 2 = 12; XSS 1 × 2 = 2. The six new rows
    that move the clock or hold a reply passed 96 of 96 in three repeats. `npm run lint`, `npm run
    build`, `npm run build:ui`, `check:out`, `test:unit` (221 of 221) and `check:i18n` pass.
  - **Step 4c's questions, decided 2026-11-24 (shesha, in chat):**
    1. **Z4 · Hand-offs no safety step cleared** (zara's finding 4; changes S8, D11 and D7's
       reach). A Telugu message at paws-and-co (`not_covered_language`, high) and, while the
       router is off, every health-business message that misses the term list
       (`safety_floor_off`, normal) arrive with guidance ending "Do not wait for a reply in the
       chat." and until step 4d also got `handoff_follow_up` and polling. Options: (a) keep S8
       as written and record the gap; (b) a turn hand-off that carries guidance counts as "not
       cleared": no follow-up, no polling, guidance and contact, remembered per session like an
       urgent one (health businesses then get no staff reply in the thread while the router is
       off); (c) list the reasons explicitly (`not_covered_language`, `safety_floor_off`,
       `router_failed`, `guard_error`, `turn_timeout`, `guards_not_configured`).
       **Decided (b)** ("Yes, not cleared", as recommended by zara): one rule that follows the
       guidance's own words. Remembered for that session; only a new session clears it. S8
       amended; D7 (a)'s polling now also skips these sessions. Built in step 4d.
    2. **L5 · A card offered after an urgent hand-off** (leo's finding 5). **Decided (a)**
       ("Keep (a)"): it arrives dropped, as built in step 4c. Recorded only; no code change.
    3. **C28 · A staff reply already in flight when a message's outcome becomes unknown** (the
       mutation review's C28) is dropped: the row may now be urgent (D11). Options: (a) keep
       dropping it (pinned by a test); (b) show it, since it was written for this session.
       **Decided (a)** ("Keep dropping"): the reply stays in the dashboard. Recorded only; the
       test's title now names the decision. Under Z4 (b) a reply in flight when a hand-off that
       carries guidance arrives is dropped the same way (pinned by step 4d's test).
  - **Pending on PR 2:** the pytest fixture guard must cover the two new confirm cases
    (`widget-not-found`: 404 `TypedError`; `session-store-unavailable`: 503 `TypedError`), read
    from PR 2's `widget/confirm.py` and `auth/dependencies.py` on 2026-11-24.
- **Step 4d (built 2026-11-24, sofia, on fixtures): Z4 (b).** No package, no new file; still no
  change under `apps/api`, `packages`, `evals` or `data/`.
  - **The rule** (`core/controller.ts`): a turn hand-off whose own `guidance` is non-empty sets a
    per-session flag (`#notCleared`) and stops any earlier row's polling; `followUpAllowed` then
    stays false on that session, a later "Talk to a person" and later turns included; a new
    session (`#createSession`: after "End chat", or a 401) clears it. A button hand-off carries
    no guidance of its own, so a plain `customer_asked` hand-off keeps the follow-up and polling.
    The view is unchanged: it already shows no follow-up and the contact fallback whenever
    `followUpAllowed` is false; the guidance keeps the conditional heading (these hand-offs are
    not urgent). Confirmation cards are not affected (Z4 (b) names the follow-up and polling only;
    L5's dropping stays urgent-only).
  - **Fixtures:** `messages.json` `handoff-safety-floor-off` (W11's normal hand-off with
    guidance, `agent/service.py`); `config.json` `paws-and-co-follow-ups` (the paws-and-co case
    plus fixture follow-up texts in en and te; the te lines are unreviewed fixture text), so the
    e2e's te rows check a follow-up that exists (`followUpConfig` now covers both businesses).
  - **Tests:** 232 unit tests (221 before; 11 new: `not_covered_language` at paws-and-co and
    `safety_floor_off` at sunrise-clinic show the guidance and contact with no follow-up and no
    polling; a plain `customer_asked` hand-off by button and by a turn without guidance still gets
    both, at each business; one line of guidance is enough; the memory survives an answer, a
    reply, a guidance-less hand-off turn and "Talk to a person"; it stops an earlier row's polling
    and drops a reply in flight; End chat then a new session, and a 401 then a new session, clear
    it). Browser: 2 new rows × 3 languages × 2 projects = 12 (the turn, then "Talk to a person" on
    the same session: no follow-up text, no poll request; no poll is stubbed, so one would hit the
    catch-all).
  - **Mutation check** (scratch copy, `node_modules` linked, nothing written to the repo): 14
    mutants of the change, 14 killed by the unit suite: no marking; remembering without stopping
    polling and the reverse; `followUpAllowed` ignoring the flag; `> 1` and `>= 0` boundaries; the
    cached guidance instead of the turn's; urgent only; a reason list (`safety_floor_off` only);
    no reset on a new session; reset by End chat only; forgotten on a later turn, by "Talk to a
    person", or by a hand-off turn without guidance. Not a mutant: moving the reset into
    `#forgetSession` behaves the same (every new session follows a forget).
  - **Run (local, 2026-11-24; Node 24.21.0, `@playwright/test` 1.65.0, Chromium headless shell,
    macOS):** 318 tests, 318 passed, 0 flaky, 0 retried: widget states 31 × 3 × 2 = 186; confirm
    card 102; embed 12; motion 4; harness 12; XSS 2. The 12 new rows passed 36 of 36 in three
    repeats. `npm run lint`, `npx tsc --noEmit`, `test:unit` (232 of 232), `check:i18n`, `npm run
    build`, `npm run build:ui` and `check:out` pass.
- **Step 4e (2026-11-25, sofia): integrated with PR 2 as merged (#89).** `origin/main` merged
  into `m8/widget-ui` (this plan's two conflicts resolved to the server's D11 and Z4 (b) together,
  and to zara's `widget_not_found` row). No package; under `apps/api` one new test file only.
  - **D11 from the server** (`api/types.ts`, `api/parse.ts`, `core/controller.ts`): the
    message's and the press's `handoff.follow_up` and the status read's `follow_up` are read; a
    missing field is false, any other non-boolean (or a `follow_up` without a stored row) makes
    the body unreadable ("not stored"). The generic follow-up shows only when the server says
    true and nothing the widget knows tightens it (urgent, an unknown outcome, a message in
    flight around a press, Z4 (b)); polling starts only then and stops at a status read whose
    `follow_up` is false, which also withdraws the follow-up and drops a reply that came with it
    (C28 (a)).
  - **Decided 2026-11-25 (shesha, "Accept"): a queued row with `follow_up` false is treated as
    urgent**: by the server's rule it is urgent or `safety` as stored (S17: perhaps an earlier
    hand-off the view did not see), so D11 (b)'s `urgent_follow_up`, the "Safety information"
    heading, and open cards dropped (L5 (a)), from the message, the press and the status read
    alike. Not stored is never treated as urgent (tested).
  - **The confirm card** (`core/confirm.ts`): any 404 other than `action_not_found`
    (`widget_not_found`, or a body it cannot read) is a 401: "session ended", no claim either
    way, "We could not check whether this was done" after an unknown outcome, the session
    forgotten, the guidance (S16); the next send starts a new session.
  - **Fixtures:** `follow_up` on every `HandoffQueued` and `HandoffStateResponse` body (as the
    server computes it); new cases `handoffs` `created-urgent-row`, `messages`
    `handoff-normal-queued-urgent-row`, `handoff-status` `raised`, `raised-replied` and
    `store-unavailable` (503 `handoff_store_unavailable`). 69 cases.
  - **The fixture guard** (`apps/api/tests/widget/test_web_fixtures.py`, in the `api` job's
    normal pytest run): every case validated strictly in JSON mode against the class it names
    (`widget.models`, `ConfirmResponse`; `TypedError`, `RateLimited` and `ClosedValidation`
    mirrored from their handlers, a typed error's code named in the API's source), at a status
    its route declares, on a registered widget route; `none` bodies must not validate. Red proof:
    run on HEAD's fixtures (before the update, 64 cases) it fails 17, all on the missing
    `follow_up` (5 `handoff-status`, 2 `handoffs`, 10 `messages`; measured by zara, and again
    with the final guard); 17 broken copies of real cases (a missing or textual `follow_up`, a
    `follow_up` without a row, an extra field, an unknown code, a mismatched `Retry-After`, an
    executed confirm at 409, a valid body labelled `none`, an undeclared status, an unknown
    route) all fail.
  - **zara's PR 4 review (applied, 2026-11-25):**
    - **The status read** (`core/controller.ts` `#poll`): a 404 stops polling and withdraws the
      follow-up (no reply can reach the view); any 404 other than `handoff_not_found`
      (`widget_not_found`, or a body it cannot read) also ends the session, as confirm does. A
      200 it cannot read (a `follow_up` that is not a boolean, among others) stops polling and
      withdraws the follow-up. A readable `follow_up` false now applies the message's and the
      press's whole rule: the row is urgent or `safety` (raised from a duplicated tab or by
      staff), so open cards are dropped (L5 (a)), the guidance is pinned under the urgent
      heading and the follow-up becomes `urgent_follow_up` (D11 (b)); a reply with it still
      stays in the dashboard (C28 (a)). The card drop from a poll is part of the rule decided
      above (2026-11-25, shesha).
    - **Fixtures:** new `handoff-status` and `handoffs` `widget-not-found` (404). 71 cases.
    - **The fixture guard:** the rules that link `turn` and `handoff` (a hand-off turn always
      carries `HandoffQueued`, every other kind none; a queued row never invites a follow-up
      the turn's priority and reason forbid, `invites_follow_up`), and typed-error codes per
      route and status (`ROUTE_CODES`), each code tied to the module that raises it (imported
      from `CONFIRM_ERRORS` and `DecidedBy`, or quoted in its module's source, tested). Seven
      new red-proof rows (a code from another route, a word that is not a code, the three link
      rules) fail; disabling either new check turns its rows red. 98 tests.
    - **Mutation check** (the new `#poll` branches, restored after): 6 mutants, 6 killed.
  - **Tests:** 249 unit tests (232 before). Browser: 4 new rows × 3 languages × 2 projects = 24
    (a press whose row is urgent; a status read that turns `follow_up` false; confirm
    `widget_not_found` first and after an unknown outcome).
  - **Mutation check** (scratch copy, `node_modules` linked, nothing written to the repo): 20
    mutants of the change, 18 killed by the unit suite. The first run left 3; one was a missing
    test (a not-stored hand-off treated as urgent), added and killed. Two are equivalent:
    dropping `ref.follow_up === true` from `followUpAllowed` (a queued row with `follow_up` false
    is already urgent, and `followUpAllowed` needs `!urgent`; the term stays so a later change
    to that rule cannot open the follow-up) and dropping `!urgent` from it (the view reads
    `followUpAllowed` only when not urgent, and polling refuses after `urgentSeen`).
  - **Run (local, 2026-11-25, after zara's PR 4 review; Node 24.21.0, `@playwright/test`
    1.65.0, Chromium headless shell, macOS):** 354 tests (342 + 2 new rows × 3 languages × 2
    projects), 354 passed, 0 flaky, 0 retried. `npm run lint`, `npx tsc --noEmit`, `test:unit`
    (257 of 257), `check:i18n`, `npm run build`, `npm run build:ui` and `check:out` pass; in
    `apps/api`, `ruff format --check`, `ruff check`, `mypy` and `pytest tests/widget` (408
    passed, the fixture guard's 98 included) pass.
- **Step 4f (2026-11-25, sofia): shesha's answers (chat, 2026-11-25).** No package; nothing under
  `apps/api` changes.
  - **The row whose `follow_up` is false** ("Accept"): recorded as decided in step 4e above; the
    code was already built.
  - **"Talk to a person" answered 404 is a 401** ("Treat as 401"; `core/controller.ts`
    `talkToPerson`): `widget_not_found` (the widget was disabled) and any other 404, a body it
    cannot read included, end the session exactly as a 401 does: "session expired", the guidance
    under its normal heading and the contact first, no follow-up of either kind, no polling, the
    token forgotten, an open card "session ended" (never "dropped": a 404 is not an urgent
    hand-off), and the next send opens a new session. The rule confirm and the status read
    already follow. The `handoffs` `widget-not-found` fixture's note says so (body unchanged).
  - **Tests:** the press-404 unit test is now one per case (`widget_not_found`, the router's own
    `{"detail": "Not Found"}`, an empty body), each also checking the new session on the next
    send and that a normal hand-off on it still invites a reply and polls; one new test for the
    open card. 260 unit tests (257 before). Browser: one new row, en only (the rule has no text of
    its own), both projects = 2; no poll is stubbed, so the catch-all stays closed.
  - **Mutation check** (scratch copy, `node_modules` linked, nothing written to the repo): 9
    mutants of the press's 404 branch (only 401; only a typed `widget_not_found`; every 404 but
    it; no `return`; the notice without ending the session; the session ended without the
    notice; as "not stored"; as urgent with no guidance, then ended; as urgent with the
    configured guidance, then ended). The first run left one (as urgent with no guidance: the
    heading stays normal, but `urgentSeen` would turn the next session's normal hand-off urgent
    and drop the card instead of ending it); two checks added (the second press, the card), and
    the re-run killed 9 of 9.
  - **Run (local, 2026-11-25; Node 24.21.0, `@playwright/test` 1.65.0, Chromium headless shell,
    macOS):** 356 tests (354 + 1 new row × 2 projects), 356 passed, 0 flaky, 0 retried. `npm run
    lint`, `npx tsc --noEmit`, `test:unit` (260 of 260) and `npm run build:ui` pass; in
    `apps/api`, the fixture guard (`pytest tests/widget/test_web_fixtures.py`) 98 passed.

## PR 5 — `m8/staff-ui` (sofia; ananya reviews extraction review, noah the labels) · M · starts after PR 2, merges after PR 3
- **Login** [D4 (a)]: the page reads the fragment, POSTs JSON, then clears the fragment from the
  address bar. Nothing to type (3.3.8).
- **Queue:** priority as text and shape, never colour alone; reason in plain words; a "system"
  label and filter that never hides an urgent or an unscreened item, and PR 3's `urgent_notice`
  wording wherever it is set (never hidden, never plain "system"); `urgent_open` announced and the
  queue reloaded from its first page when it rises; resolve sends the item's `count` as
  `seen_count` and reloads on 409 `handoff_changed` (PR 3's review); a new urgent item announced (`aria-live="assertive"`) and counted
  in the title, both with priority and count only, never message text (S18); counts only, never
  rates (S19); polling (P7). **Detail:** masked message, the guidance shown, intent, `count`, a
  copyable `trace_id`, the session's actions read-only (PR 3's projection); claim and resolve by
  keyboard, with a label on decision rows only.
- **Extraction review:** value, quote span, page, level and reasons per field; accept, correct
  (validated per field, errors named in text) or reject; a standing notice that the document is
  not stored.
- **Tests:** as PR 4 (unit, fixture guard, lint rules, e2e under D8 (a) with the same pass
  rule), plus session expiry, a 409 claim, and an urgent item visible under every filter
  combination in the UI state logic.
- **Step 5a (built 2026-11-30, sofia, on fixtures, against PR 3's working tree on
  `m8/staff-api` as read that day; its plan's PR 3 review round and the decisions of
  2026-11-30 apply).** Only `apps/web` and this entry; no package, no change under `apps/api`,
  `packages`, `evals`, `data/` or `.github/`. Pushed only after PR 3 merges (the plan is
  reconciled with PR 3's copy then).
  - **Files:** `src/app/staff/page.product.tsx` (`staff.html`, served at `/staff/`) and
    `src/app/staff/login/page.product.tsx` (`staff/login.html`, `/staff/login`), the names PR
    2b's `ui.pages` serves; `src/staff/` (`api/` routes, client, types, parsers; `core/`
    controller, login, state, view, plain words, announcements, validation; `ui/` markup, roots,
    `browser.ts`; `tests/`); `fixtures/staff/` (10 files, 88 cases); `scripts/test_staff_fixtures.py`
    (the fixture guard); `e2e/staff-*.spec.ts` and `e2e/support/staff.ts`; changed:
    `eslint.config.mjs`, `package.json` (`test:unit` also runs `src/staff/`),
    `scripts/check-site-out.mjs` (positive control: both staff pages and a file naming
    `/v1/staff/`), `src/app/product.css` (`@source "../staff"`), `e2e/support/serve.ts`
    (the staff pages with PR 2b's dashboard headers), `e2e/support/stack.ts` (`apiPrefix`,
    `staffFixture`), `README.md`.
  - **Login** (D4 (a)): the fragment is read once and cleared with `history.replaceState`
    before the login request goes out (checked in the browser while the request is held); JSON
    `{token}`, the page's Origin, no Referer; 204 → `location.replace("/staff/")`, no history
    entry; 401 "expired or already used"; 503 "your link was not used" with Try again (the token
    in memory only); no answer → Try again allowed (a used link then answers 401). Nothing to
    type (3.3.8).
  - **Queue:** the server's order and filters, never filtered, sorted or dropped in the browser;
    a page it cannot read is not shown in part (the last one stays, with an alert). Priority as
    text and a shape (▲ urgent, ◆ high, ● normal; colour only repeats it). PR 3's
    `urgent_notice` wherever set; an urgent item never carries the "System" tag, which shows only
    on a non-urgent system item without a notice. Status (open and claimed, open, claimed,
    resolved) and system (all, system only, hide system) as radio groups, with the note that
    urgent and unscreened items are shown whatever the filters say. Keyset paging with the opaque
    cursor; a 422 (`invalid_cursor` or the closed one) reloads from the first page and says so.
  - **Urgent news** (zara's PR 3 review, S18): the first read sets the baseline; afterwards a
    rise of `urgent_open`, or an urgent item not seen before on a first page (one resolved while
    another arrived), reloads from the first page and fills the always-present
    `aria-live="assertive"` region with "Urgent alert K: new urgent hand-off. N urgent open. ..."
    (K numbers the announcements, step 5b); the title is
    "(N urgent) Staff dashboard". Both are built from fixed words and counts only
    (`core/announce.ts`, checked against a fixed alphabet).
  - **Polling (P7):** the first page every 10 s with the current filters. With one page shown
    it is replaced; with more, a change that is not urgent offers "Reload from the first page"
    rather than moving pages under the reader (an urgent rise reloads anyway). A poll that
    shows the open hand-off with another count, priority, status or claim offers "Reload this
    hand-off".
  - **Detail:** the masked message (or "not available", never filled in), the guidance as sent
    (`lang="en"`), reason and origin in plain words, intent, count, times, the trace id with a
    Copy button (the id stays selectable when the clipboard refuses), the session's actions
    read-only (summary or "No summary available", result ids, failure in words). Claim; resolve
    only by the member who claimed it, sending `seen_count` = the count shown, a label only where
    `takes_label` (required there, named in text before sending), a reply only where
    `takes_reply` (checked by the server's rules in code points). 409 `already_claimed`,
    `handoff_changed` (reload, label cleared, the new count sent next), `not_claimed`, 422
    `label_required`/`label_refused`/`reply_not_shown` and 404 are each said in text; a claim or
    resolve with no answer is never guessed (the hand-off is read again).
  - **Extraction review:** the list (needs review, reviewed, complete; counts only; keyset
    paging) and one extraction: per field status, level, reasons, value, quote span, page,
    number of decisions and the current decision (by you or another member). Confirm (fields in
    review only), Correct (one line, at most 200 code points, no space around it, no control or
    separator but ZWNJ/ZWJ, not the stored value: each problem names the field; the server's
    422 `correction_unchanged` too), Reject, and Withdraw (PR 3's `withdrawn`) where a decision
    exists; one decision at a time. A standing notice: the document is not stored.
  - **Session expiry:** any 401 signs out into "Your session has ended. Log in again: open a new
    one-time login link from the owner." The state keeps no item, text or name, polling stops
    (no timer left), the title drops its count, and a late answer is dropped. Log out (204) and
    a 401 on load ("You are not logged in") likewise.
  - **Tests:** 199 unit tests in 9 files under `src/staff/tests/` (459 with the widget's 260),
    including an urgent item under all 12 status × system combinations, a 409 claim, a 409
    `handoff_changed` reload with the next `seen_count`, session expiry on load, on a poll, on a
    claim and on a decision, and S18/S19 checks on every announcement and title. Mutation probe
    (in place, restored byte-identical): 15 mutants of the rules above, 15 killed (one, the
    poller left running after a sign-out, survived until a "no timer left" check was added).
    Lint: 11 red samples on staff files (title outside `ui/browser.ts`, `window.document.title`,
    `document["title"]`, Web Storage, `document.cookie`, `dangerouslySetInnerHTML`, `console`,
    `postMessage`) each fail; 2 controls are clean.
  - **The fixture guard** (`scripts/test_staff_fixtures.py`, pytest): every case validated
    strictly against the API's models at a status its route declares, the four derived fields
    equal to `staff.handoffs`' own functions, cursors of the route's form, typed-error codes per
    route and status from PR 3's refusal enums or quoted in the raising module, `none` bodies
    that must not validate, and 37 red-proof rows. The API source root is `VECTAPILOT_API_SRC`
    (default: this repository's `apps/api/src`). Run against PR 3's working tree with main's
    virtualenv, no bytecode written: 131 passed. Against `main` it cannot import
    `vectapilot_api.staff.extractions` yet (expected until PR 3 merges).
  - **Browser** (D8 (a), PR 4's pass rule: both projects, keyboard only, reduced motion, axe
    with zero violations and no disabled rule, `retries: 0`, the API stubbed in the browser and
    any other request failing): 29 staff tests × 2 projects = 58 (login 4, queue and detail 14,
    review 4, XSS 1, motion 2, harness 4); the whole suite 414 passed, 0 flaky, 0 retried
    (Node 24.21.0, `@playwright/test` 1.65.0, Chromium headless shell, macOS, 2026-11-30);
    the staff specs 174 of 174 in three repeats.
  - [proposal] **The admin upload is not built.** PR 3 exposes `POST /v1/staff/extractions?kind=`
    (admin), but no staff route lists the business's document kinds, so the page would either
    hard-code kinds (rule 9) or make an admin type a kind name. It stays out (cut 3) until a
    route names the kinds (for example in `GET /v1/staff/me` or a small kinds route).
  - [proposal] **The fixture guard runs in no CI job yet**: the `api` job runs `apps/api`'s
    tests only and the `web` job has no Python. At merge (after PR 3), either move it to
    `apps/api/tests/staff/test_web_fixtures.py` (as PR 4's) or add one step to the `api` job;
    both are outside this step's paths.
  - [proposal] Timings P7 does not name: a 15 s client bound for every staff call. The dashboard
    is English only (D9 names the widget's chrome).
  - [proposal] Filter radios: arrow keys check each radio on the way, and each choice reads the
    queue again (WCAG 3.2.2 allows it: no change of context); a later answer replaces an earlier
    one.
  - [proposal] Busy buttons are `aria-disabled`, not `disabled`, so keyboard focus never drops
    to the page while a claim, resolve or decision is in flight; a control that goes away hands
    focus to its section (or to the signed-out notice).
- **Step 5b (review round, 2026-11-30, sofia; read-only reviews by zara-safety, ananya-rag,
  noah-evals and a mutation pass).** Still only `apps/web` and this entry; no package.
  - **Urgent news (zara):** a "Load more" whose page answers a higher `urgent_open` drops that
    page and reads the first page again, which announces the rise; each urgent announcement
    carries its number ("Urgent alert K: ..."), so two in a row never read the same, and the
    region (and its visible banner) is emptied when `urgent_open` falls. A poll answer older
    than a load that started meanwhile (a claim's own refresh) is dropped (mutation review: it
    showed the pre-claim row and a false "changed" banner).
  - **Resolve what was read (zara):** Resolve is busy while the hand-off is read again; a reload
    that shows a new count moves focus to the customer's message and, when a reply was drafted,
    the next press asks the member to check it against the new message (the press after that, or
    an edit, sends it). A closed 422 names the reply only when its location is `["body",
    "reply"]`; otherwise "this page and the server disagree" (noah). `label_required` /
    `label_refused` no longer blame a raise (a raise is 409 `handoff_changed` first: noah).
  - **Login (zara):** the fragment is read once, by the first `start()`; a second `start()`
    (React's dev remount) sends no second login and shows the first one's answer; the browser
    tests check the address bar has no fragment in every end state and 5 s later.
  - **Extraction review (ananya):** a stored value, quote or corrected value with a character the
    server refuses in a correction (soft hyphen, zero-width, bidi control, …; never ZWNJ/ZWJ) is
    shown written out ("Meh⟨U+00AD⟩ta") with a sentence saying so; values keep their spaces
    (`pre-wrap`); "No level"; a field without a value says what Confirm and Reject mean there;
    the list reads "Reviewed: every field in review decided" and the extraction "Stored status:
    needs review · N of M fields in review decided"; Enter never submits during an IME
    composition; Back waits for a decision in flight; a 201 it cannot read (or for another field)
    says "saved, but the answer could not be read" and reloads; 403 `cross_site_refused` is named
    as such. The not-stored notice now lists what is kept (values, quotes, page numbers, the
    file's hash, the trace id, staff decisions) and that rows are hidden at expiry and deleted
    when the owner purges them (ADR 0017).
  - **Counts (noah):** "N hand-offs in this item" / "Hand-offs merged into this item (count)"
    (S17's merge count, not the session's). The S19 test scans the review list and an extraction
    too, and every browser state's text is checked for "%" and "rate".
  - **The fixture guard (zara, noah, ananya):** `fixtures/staff/requests/bodies.json` (every
    resolve and decision body the dashboard sends, each tied to the response fixture it is sent
    from; the unit tests check the controller sends exactly these) and `texts.json` (27 correction
    and 12 reply rows, accepted or refused) are validated against `ResolveRequest`,
    `DecisionRequest` and `decision_refusal`; the lists in `src/staff/api/types.ts` and
    `REPLY_MAX` / `VALUE_MAX` in `src/staff/core/validate.ts` must equal the API models' enums and
    `max_length`s. 30 new red proofs. Run against PR 3's working tree: 219 passed (ruff and strict
    mypy clean with the API's config).
  - **[proposal, open for shesha] The label definitions (M11's labelling protocol, noah):**
    "Needed: this hand-off needed a person", "Not needed: no person was needed", "Unsure: I
    cannot tell", under the line "Label the hand-off as it reached staff: did it need a person?
    Choose Unsure when you cannot tell; it is counted on its own, never as either." The earlier
    "the assistant could have handled it" was a narrower, counterfactual definition.
  - **[proposal, open for shesha] The fixture guard in CI** (zara, noah): move it to
    `apps/api/tests/staff/test_web_fixtures.py` at merge, after PR 3 (next to PR 4's guard; the
    `VECTAPILOT_API_SRC` setting then goes), or add one step to the `api` job.
  - **[open for shesha] Unscreened hand-offs below urgent (zara):** an unscreened (`guard_error`,
    `guards_not_configured`, `not_covered_language`) hand-off at high or normal priority reads
    "treat as a possible emergency" but is neither counted nor announced, and may sort beyond the
    first page. Recorded as a gap; the fix proposed is in PR 3 (`unscreened_open` and/or ordering
    unscreened items with the urgent ones), not in the dashboard alone.
  - **Decided 2026-11-30 (shesha):** the label wording above is kept and frozen before the first
    real label; the fixture guard moves to `apps/api/tests/staff/test_web_fixtures.py` after PR 3
    merges (the required `api` job runs it; `VECTAPILOT_API_SRC` goes; done 2026-11-30, the guard is
    `apps/api/tests/staff/test_web_fixtures.py`); unscreened hand-offs below
    urgent are fixed by a small API follow-up (`m8/staff-unscreened`: unscreened items sort with
    the urgent ones and an `unscreened_open` count), which PR 5 consumes and announces like urgent;
    PR 5 ships after it.
  - **Verified (Node 24.21.0, macOS, 2026-11-30):** lint clean; 560 unit tests (300 staff);
    `check:i18n`, `build`, `build:ui`, `check:out` pass; Playwright 420 passed, 0 flaky, the staff
    specs 192 of 192 in three repeats. Mutation: 34 mutants (the 14 survivors of the review's
    pass, R1, a combined M28+R1, and 18 of this round's own rules) in place, each restored
    byte-identical (SHA-256): 31 killed; 3 equivalent and kept as commented defence in depth
    (M25: the urgent ids cleared on sign-out; M28: the poll's filter check, subsumed by the load
    sequence since R1; M43: `keepLabel`'s `takesLabel`, never sent where false). One e2e-only
    mutant (no focus move on a new version) killed after `build:ui`.
- **Step 5c (2026-11-30, sofia: the dashboard follows `m8/staff-unscreened`, read from diego's
  worktree, final contract).** Still only `apps/web` and this entry; no package. PR 5 needs that
  follow-up merged first (decided above): it reads only `v2` cursors and requires
  `unscreened_open`, so against PR 3 alone every page is "could not be loaded".
  - **Contract:** `QUEUE_CURSOR` is `staff.handoffs.CURSOR_PATTERN` (`v2.<rank 0-3>.…`; PR 3's
    retired form never reaches a URL and makes a page unreadable); `QueuePage.unscreenedOpen`
    (`int ≥ 0`, required); `UNSCREENED_REASONS` and `queueRank` mirror `staff.handoffs` (rank 0
    urgent, 1 unscreened below urgent, 2 high, 3 normal), used only to tell which items are "ahead"
    (the order stays the server's).
  - **News:** a rise of either count, or an item of rank 0 or 1 on page 1 whose (id, count) was
    not seen (a swap, a merge, a raise), reloads from page 1 and puts one numbered assertive alert
    in the existing region: "Urgent alert K: new urgent hand-off" / "new unscreened hand-off: its
    safety check could not run" / both, then "N urgent not resolved, M unscreened not resolved. The
    queue was reloaded from the first page." A "Load more" answering a higher count drops its page
    and reads page 1. A change of either count without news (one or both fall) empties the region
    and its banner, since the text carries both counts. Resolved items are never news.
  - **Counts (S19, "not resolved", never "open"):** title "(N urgent, M unscreened) Staff
    dashboard" while either is above zero; the queue's summary "K hand-offs shown · N urgent not
    resolved, M unscreened not resolved"; the filter note defines "unscreened" and says both kinds
    are shown whatever the filters say until resolved. Fixed words and counts only (S18).
  - **Fixtures and guard:** `queue.json` with `v2` cursors and `unscreened_open` on every page,
    `urgent-only` and `resolved` holding the claimed unscreened item (the status bypass) and in the
    API's order, new `unscreened-raised` and `both-raised` (91 cases). The guard checks each page's
    order by `queue_rank`, `unscreened_open` ≥ its unresolved rank-1 items, `UNSCREENED_REASONS`
    and `QUEUE_CURSOR` against `staff.handoffs`; 10 new red proofs and 1 accepted variant.
  - **Tests:** unit 590 (330 staff): the 12 filter combinations also show the unscreened item,
    rise, both at once, Load more, swap, merge, raise, high/normal counts no news, resolved no news,
    both filters keep the baseline, each fall and both falls, rise-with-fall, the stale offer, the
    titles, S18/S19 and "never open" over every alert, title and summary. Browser: the unscreened
    rise and fall on the 10 s poll in both projects with axe and the full staff checks. Mutation:
    22 mutants of the new rules (U01–U22) and 5 of the guard's new checks (G1–G5), in place, each
    restored byte-identical (SHA-256): all killed after 3 tests were added (U20, U21, G5).
  - **Verified (Node 24.21.0, macOS, 2026-11-30, fixture guard against diego's worktree):** lint
    clean; `tsc` clean; 590 unit tests; `check:i18n`, `build`, `build:ui`, `check:out` pass;
    fixture guard 233 passed; Playwright 422 passed, 0 flaky, the staff specs 198 of 198 in three
    repeats.
- **Step 5d (2026-11-30, sofia: zara-safety's read-only review of the unscreened and urgent news,
  Z1–Z6).** Still only `apps/web` and this entry; no package.
  - **A queue that cannot be read (Z1):** while page 1 fails (a poll, a reload, a filter), the
    title reads "(queue not refreshed) Staff dashboard" ("(queue not loaded)" before the first
    read) in place of counts that would be stale; an alert outside the sections, seen on Review
    too, says "The queue could not be refreshed: new urgent or unscreened hand-offs cannot be
    announced until it is." with the reason in fixed words. It is said once when polls start
    failing and again only on a member's own reload; the first good read clears it, and the kept
    counts announce a rise made during the outage. A further page that fails stays in the queue
    section ("The next page could not be loaded").
  - **The banner split (Z3):** the assertive region is screen-reader only and still emptied when a
    count falls (open question 1, confirmed for the live region); what is seen is a counts line
    outside the sections, drawn from the counts last read whenever either is above zero ("As last
    read: …" during an outage), not live, so an unrelated fall or an S17 rank change never empties
    it while an urgent item is open.
  - **Counts on load (Z4):** a load that finds urgent or unscreened hand-offs says both counts in
    the polite region ("Queue loaded: 5 hand-offs shown. 1 urgent not resolved, 1 unscreened not
    resolved.").
  - **Wording (Z6):** "new or updated urgent hand-off" / "new or updated unscreened hand-off: its
    safety check could not run" (the key stays (id, count): a merge or a raise is news too).
  - **Known limit (Z5):** the (id, count) check sees page 1 only; with page 1 all urgent, an
    unscreened item beyond it resolved while another arrives is neither announced nor offered as a
    reload until it reaches page 1 or a count moves. In the controller's docstring and the README;
    closing it needs an API marker (an M9 candidate).
  - **API side, not in this step (Z2, diego):** `QueueService.page` reads the page and the two
    counts in three READ COMMITTED statements, so a count can see a row the page missed (a double
    announcement) or miss a row raised between them (one poll late). Proposed:
    `business_transaction(business_id, snapshot=True)` there and "one snapshot with the page" in
    the docstring; the lead decides with the integration run. The fixture guard's "`unscreened_open`
    ≥ the page's unresolved rank-1 items" holds for the fixtures; the live API keeps it only with
    one snapshot.
  - **Verified (Node 24.21.0, macOS, 2026-11-30, fixture guard against diego's worktree):** lint
    clean; `tsc` clean; 601 unit tests; `check:i18n`, `build`, `build:ui`, `check:out` pass; fixture
    guard 233 passed; Playwright 424 passed, 0 flaky, the staff specs 204 of 204 in three repeats.
- **Step 5e (pre-ship review, 2026-11-30, sofia: eight findings, each confirmed by an adversarial
  verifier).** Still only `apps/web` and this entry; no package. New tests in
  `src/staff/tests/preship.test.ts` (27, one block per finding) and 3 browser tests in
  `e2e/staff-queue.spec.ts`.
  - **P1, a failed `GET /v1/staff/me` was quiet indefinitely:** no poll, no retry, a plain title.
    Now the title is "(queue not loaded) Staff dashboard" from the first effect, while the
    dashboard starts, cannot read who is signed in, or has not read a first page; the alert is
    Z1's "could not be loaded" wording (urgent or unscreened hand-offs cannot be shown or
    announced), the reason in fixed words and "The dashboard tries again every 10 seconds."; and
    the read is retried by itself on the poll interval, one request at a time (the next waits an
    interval after the last answer or the 15 s client bound), until it succeeds or answers 401
    ("not signed in", no timer left). Said once; again only on the member's own Try again.
    Bounded by rate and by one request in flight, not by a count: a count would bring back the
    silent dashboard this finding is about, and the queue's own poll runs at the same rate for as
    long as the page is open. The title now sticks: `ui/browser.ts` keeps it against the route's
    own `<title>`, which hydration commits after the dashboard's first effect (seen in the browser
    test; the plain write was put back).
  - **P2, a poll that was the first good read skipped Z4:** it now says "Queue loaded: N hand-offs
    shown. X urgent not resolved, Y unscreened not resolved." politely, as a first load does (the
    baseline: nothing assertive).
  - **P3, "not left in the history" overclaimed:** the login docstring and the README now say only
    the address bar and the tab's session-history entry are cleared; the browser's global history
    keeps the URL, bounded by single use and the link's lifetime (15 minutes by default). The
    "try again" and "no answer" texts add: "On a shared computer, finish or abandon this login
    before you leave: the browser's history keeps the link, which works until it is used or expires."
  - **P4, the focus fallback could land on a heading that cannot take focus** (focus dropped to the
    page, for example after every "Load more"): both section headings take `tabIndex={-1}`;
    `focusById` counts a move only when `document.activeElement` is the element; each section names
    its own fallback (`data-vp-focus-home`, read when focus arrives), so a control that goes away
    hands focus to its own section; "Load more" (hand-offs and extractions) stays on the page,
    `aria-disabled`, while its page loads.
  - **P5, leaving or switching a hand-off during a claim or resolve dropped its outcome:**
    `openHandoff` and `closeHandoff` are refused while a claim or resolve is in flight, and `busy` is
    now held until its outcome and the read it leads to are on screen; "Back to the queue" and the
    queue's rows are `aria-disabled` meanwhile. Both the claim and the resolve test hold that read
    and press Back during it. Trade-off, accepted: a hung POST then a hung read keep the hand-off
    open for up to two client timeouts (15 s each, about 30 s), so an urgent item that arrives
    meanwhile can be seen in the queue but opened only after that. The queue's polls, title and
    alerts keep running.
  - **P6, `openExtraction` bypassed the decision guard:** refused while a decision is in flight
    (which was then dropped, or a second decision allowed); `busyField` is held through the read
    the decision leads to; the list's rows are `aria-disabled` meanwhile.
  - **P7, a failed reload was overwritten by "reloaded" or "read it again below":** an outcome is
    now its words plus "It has been reloaded." (or "Read it again below, then resolve it.") only
    when the read succeeds, and its words plus why the read failed (or "no longer available")
    when it does not. What the action did (a notice, a cleared draft) is kept either way.
  - **P8, a refused cursor whose reload failed was reported as "reloaded from the first page":**
    `#loadQueue` and `#loadReview` return whether they applied a page; the note is added only then
    (a failed reload's error stays, and a reload replaced by a newer load adds nothing).
  - **Mutation:** 15 mutants of these rules in place, each restored byte-identical (SHA-256): 15
    killed by the unit tests. In the browser, after `build:ui`: the heading without `tabIndex`,
    "Load more" unmounted while loading and the title not kept were each killed; a Back press
    with the controller's guard removed survived there (the view's `aria-disabled` already drops
    the press), so that guard is pinned by the unit test, and the browser test pins the view.
  - **Verified (Node 24.21.0, macOS, 2026-11-30):** lint clean; `tsc` clean; 628 unit tests;
    `check:i18n`, `build`, `build:ui`, `check:out` pass; fixture guard
    (`apps/api/tests/staff/test_web_fixtures.py`) 232 passed; Playwright 430 passed, 0 flaky,
    the staff specs 222 of 222 in three repeats.

## PR 6 — `m8/close-out` (shesha's steps; maya, sofia and diego help)
1. **Local smoke** (`make up`, fake provider): for each sample business, a session, a message
   that hands off (today an urgent `guard_error`, shown as "Safety check could not run"), "talk
   to a person" (the same row, S17), the item in that business's queue only, claim, resolve; one
   extraction decision on a fixture document from `apps/api/tests/` (never the `doc_extraction`
   dataset). Then the database back to 0005.
2. **Manual accessibility pass** per UI, recorded (S15).
3. **Bundle sizes:** gzipped JavaScript of the widget page and of the team-site home page, on
   `main` before PR 4 and after it, each with commit, `next` version and build command (PR 4's
   method, `apps/web/scripts/measure-js.mjs`; amended 2026-11-30, shesha: M0 recorded no method).
4. **CI green:** canary gate, red-team gate, parity gate, `make mcp-check`, `web e2e` (if D8 (a)).
5. **The note** `docs/notes/m8-what-i-measured.md`: what was built and tested; what was measured
   (item 3, test counts, the parity and PII counts); "How we will know"'s §6 table; what the real
   stack cannot show yet and why (M4, M5 and M7 H1s, the router off); the per-business creation
   window as a lockout risk until M10; that precision waits for M11.
6. **Explain-backs**, the M8 study PDF and the quiz.
- **Done when** "How we will know M8 worked" holds (its real-stack label item through the
  Deviation "Labels on the real stack", 2026-11-30), ADR 0019 is accepted and built, the site
  shows M8 with its pending note, and shesha has decided whether `web e2e` becomes a required
  check, from its run and flake counts across M8's PRs (a settings change, rule 1).
- **Decided 2026-11-30 (close-out prep; shesha, the runbook's questions 1–8, each as
  recommended):** (1) labels on the real stack: a dated deviation (Deviations); (2) step 1f's
  guards-off window is done as written, with its fences; (3) responsive mode with macOS
  VoiceOver counts as the iPhone-width pass, a real-device pass stays "Not measured" until M10;
  (4) the cookie check by hand: `localhost` only, Safari and Chromium, "127.0.0.1 not tested"
  recorded; (5) the staff pages' bundle size is not measured in M8; (6) `web e2e` is "clean"
  when the count includes PR 5's, `m8/staff-unscreened`'s and PR 6's runs and their `main`
  merges, with no failure of unknown cause and the staff specs reported separately, and shesha
  decides at close-out; (7) item 3 and "Measured in M8" now name PR 4's method
  (`apps/web/scripts/measure-js.mjs`), with a dated note that M0 recorded none; (8) sofia's
  `npx prettier` download is left as is, and agents run only the project's own scripts (no
  `npx` of anything not in `package.json`). Site: `currentMilestone` stays M8 (it moves in M9's
  planning PR); `diego-backend` joins M8's owners in `roadmap.ts`. Runbook:
  `docs/plans/m8-close-out.md`.

## Review notes (2026-11-24)
### Round 1: maya's reconciliation of sofia's and diego's targets
- **Route prefix:** diego's `/v1/widget/*` over sofia's `/v1/sessions` and `/v1/chat/*`: one
  prefix per surface, matching the page at `/widget/{business_id}`.
- **Tables:** diego's three migrations (about six tables) over sofia's nine. No conversation or
  message tables: the detail view is the session's hand-offs plus its pending actions, joined
  by `customer_ref` (D6 keeps the transcript as option (b)).
- **Lifetimes:** absolute only (diego) over absolute plus idle (sofia): an idle timer writes on
  every request. The missing staff idle timeout is listed in Risks.
- **Staff login:** diego's one-time links over sofia's scrypt passwords, as D4 (a): no password
  storage, lockout or reset flow in M8, and 3.3.8 holds by construction.
- **CORS:** off everywhere (diego) over configured origins (sofia): D2 (a) is same-origin.
- **CSRF:** SameSite=Strict, Origin and JSON-only. sofia's extra custom header is dropped as
  redundant: a cross-site JSON request needs a preflight, which fails with CORS off.
- **Extraction decisions:** sofia's append-only "latest wins" over diego's one immutable row per
  field: an undo is a new row, the grant stays INSERT-only, and the table keeps the history (the
  export sends the current decision with its count: amended 2026-11-30, ananya's PR 3 review).
- **Labels:** set once at resolve, in the hand-off row (diego), over a labels table (sofia).
  "Answer was wrong" is dropped: answered turns are not stored under D6 (a).
- **System hand-offs:** tooleval's existing sets over a new list (one classification).
- **Security headers:** new routes and UI pages only (S13), not every response (diego's draft):
  `/v1/answer`'s and `/v1/kb/search`'s goldens record every response header in order
  (`tests/answer/goldens.py:9-13`), so a global header would change them inside M3's window.
- **`customer_ref`:** derived from the session uuid (diego) over a second random slug (sofia).
- **`[HAND-WRITE]`:** both proposed the label metrics; maya recommends none in M8 (D10).
- **Brand colour:** checked for contrast when the API loads the configuration, instead of a CI
  step over brand colours.

### Round 2: zara-safety, noah-evals and leo-agents (read-only, 2026-11-24, bbdf5c6 plus this draft)
Every finding is applied and none is rejected. The six that need shesha are decision items: D6
(sharpened) and D11–D15. Where two reviewers found the same gap, one fix covers both; where maya
changed a fix's form, the reason is given.
- **zara (7 major, 10 minor):**
  - Guidance only on hand-offs → S16 (every non-success state), PR 4's states and tests, and
    S14's typed 503 and store timeout.
  - An urgent hand-off followed by "a person will reply" → S8's rule; the wording is D11.
  - Urgent `guard_error` hidden as "system" → PR 3's "System hand-offs" and PR 5's queue.
  - Red-flag spam with no control → S17 (one open hand-off per session, per-session windows).
    This also covers leo's "talk to a person" idempotency.
  - The first text at rest without a PII test → S11's shared helper and the E and F replay
    (merged with noah's).
  - Vacuous, ungated parity → S7 and `scripts/parity_gate.py` (merged with noah's). Form
    changed: a sibling script instead of an extension of `redteam_gate.py`, which M7's close-out
    still runs with `--final`; the checks are the same.
  - Widget and staff on one origin → D12.
  - Minors: S6 (no unguarded branch; closed bodies, S1); S5 (one CSRF dependency, login included;
    atomic link use); S9 (CSP, `nosniff`, `no-referrer`, `no-store`, `react/no-danger`, XSS
    fixtures; no new package); S18 (what the browser keeps); S14 (lazy sessions; the lockout
    risk in Risks and the note); PR 1 (strict origins; a health business without guidance
    refused); feedback bound to turns (D6 (a)), else cut 4 first; S16's code-point counter; D9
    (safety strings in English); PR 3's export refusal.
  - Clarified: "no message text in live-region announcements" governs announcements (the
    dashboard's alert and title, the widget's status line). The widget's transcript stays a
    readable `role="log"`: it is the customer's own conversation and 4.1.3 needs it.
- **noah (7 major, 6 minor):**
  - "Repeat within 24 h" impossible with anonymous sessions → D6 (b)'s wrong claim removed,
    Out of scope, D13.
  - No denominator; unverifiable feedback → D6 sharpened with `widget_turns`.
  - The wrong-answer rate moved silently → a Deviation and D14.
  - A button press counted as an AI escalation → `origin`, the label CHECK and the metric's
    written definition (PR 2, PR 3).
  - Parity and the PII column → merged with zara's (S7, S11); exclusions are listed by id.
  - §6's metrics without a status → the table in "How we will know", the note, cut 4 reworded.
  - No accessibility gate → axe tags and pass rule, `retries: 0`, a catch-all route, and PR 6's
    decision on making `web e2e` required.
  - Minors: `channel` and `ui_language`; labels outlive retention (the purge keeps metadata, the
    first of noah's two options, so cut 5 loses no label); export provenance and the
    `doc_extraction` hash check (matching lines are left out and counted rather than marked with
    their split: simpler and fail-closed); the README and site wording (PR 0, with the main
    session) and S19; bundle sizes for both pages; D10's reason restated.
- **leo (4 major, 4 minor):**
  - The confirm flow through the wrapper untested → PR 2's seven tests; ADR 0019 names both W2
    routes.
  - Where the confirm token lives on the client → S18; `no-store` (S9).
  - The confirm card without per-response states → PR 4's table; buttons disabled in flight.
  - The staff view of pending actions without a field list → PR 3's projection and inventory
    tests.
  - Minors: "talk to a person" idempotency (S17); the widget route's bound → D15, with the
    no-automatic-resend rule applied in every option; MCP → ADR 0019 decision 9, `make
    mcp-check` in PR 1 and PR 2, and the `s-<32 hex>` refusal [proposal]; customer-scoped tools
    see only the session's own records → ADR 0019's Consequences.
- **Corrections by maya:** the token reveal is `agent/responses.py:149-153` (leo cited 183-187);
  `actions/confirm.py:15-17` is the "already done" rule.
- **Effect on scope:** no new PR. PR 2 and PR 4 grow from M to L, each with a named split point.
  No new package. The cut order gains one item (the `web e2e` matrix), and feedback moves to the
  front if D6's turn row is refused.

## Decisions for shesha (options and reasons; decided 2026-11-24, see "Decided" below)
- **D1 — Where sessions live.**
  - (a) **Postgres under RLS** (S3): durable, covered by the canary catalog, joins hand-offs,
    keeps Redis off the message path (M7 G1). One indexed read per request.
  - (b) Redis with a TTL: isolation in code only; no Redis volume in compose, so a restart logs
    everyone out; the message path would depend on Redis.
  - (c) Signed stateless tokens: no lookup, but a new server secret, and revocation still needs
    storage.

  **Recommendation: (a).**
- **D2 — Where the widget and dashboard run** (amends ADR 0002).
  - (a) **The API serves both static builds** from a read-only `ui_dir` (same origin). Locally a
    bind mount into the existing `api` container. Production hosting stays M10's. No new image,
    service or Node server. Cost: UI deploys tied to API deploys; static pages keep
    `'unsafe-inline'` scripts unless Next's experimental SRI is adopted.
  - (b) GitHub Pages plus the API elsewhere: cross-site, so no first-party staff cookie (tokens
    in script memory); Pages cannot send `frame-ancestors`, so Confirm and one-click decisions
    can be framed; a staff login page on a public site.
  - (c) A Next.js server (`output: "standalone"`): idiomatic server auth and nonce CSP, but a new
    Docker image on a tight disk, a second `node_modules` and a public Node server.
  - (d) Defer: local `next dev` only, no decision in M8.

  Packaging: (i) **one app, `apps/web`**, product pages built only for `ui_dir`; (ii) a second app
  `apps/console` (a second `node_modules`; the current one is 470 MB).
  **Recommendation: (a) with (i).** Nothing is publicly hosted in M8.
- **D3 — How the widget embeds, and where the customer token lives.**
  - (a) **An iframe page served by the API**, `frame-ancestors` per business, the bearer token in
    the iframe's memory and `sessionStorage`. Same-origin calls: no CORS, and CSRF does not apply
    to a header the browser never adds. Whether browsers partition the iframe's storage per top
    site is checked in PR 4 (rule 7).
  - (b) A script on the host page with per-business CORS: the host page can read the token.
  - (c) A partitioned third-party cookie (CHIPS): uneven support, and CSRF returns.

  **Recommendation: (a).** Embedding is one `<iframe>` line; no loader script in M8.
  `sessionStorage` holds the token alone; the transcript and any confirm token live in memory
  only (S18).
- **D4 — Staff login in M8.**
  - (a) **One-time links issued by the owner CLI** (15 minutes, single use, token in the URL
    fragment), each creating a new session; no passwords stored.
  - (b) Passwords with `hashlib.scrypt`, plus login limits, lockout and a reset flow.
  - (c) SSO: a package and external accounts.

  **Recommendation: (a);** production login is decided in M10. Cookie and roles as S5 in every
  option.
- **D5 — The `X-Business-Id` routes.**
  - (a) **Keep them as a local, test and ci harness seam**, never served in production (already
    enforced, now also tested by the route inventory).
  - (b) Drop `local` from the allowlist so local use goes through sessions: runbooks and the
    local smoke paths of M2–M7 would change, and the MCP server could no longer run locally (it
    imports `HEADER_ENVIRONMENTS`, `startup.py:30`).
  - (c) Remove them: impossible inside M3's window (the golden and the frozen suite use them).

  **Recommendation: (a);** revisit in M10.
- **D6 — What M8 stores, and for how long** (sharpened in round 2, noah and zara).
  - (a) **One hand-off row per session's open hand-off** (PR 2's table, S17: the message masked,
    the guidance shown, reason, origin, priority, intent, `trace_id`, status and label), **plus a
    metadata-only `widget_turns` row per turn** (kind, reason, priority, `trace_id`, latency, no
    text), and feedback bound to the session's own turns, one rating each. It gives "resolved"
    and the thumbs-up rate a denominator, "rated n of m turns", and M9 a per-conversation key.
    Retention per business (default 30 days, 1–90), hidden at expiry; the purge keeps metadata.
  - (b) Hand-off rows only; turn metadata as a `widget_turn` log record. Feedback cannot be
    verified (any session could rate any trace id), so it is not built: cut 4 moves to the front.
  - (c) (a) plus conversation and message tables: a full timeline, at more tables and more text
    at rest. It does **not** give §6's "repeat within 24 h" (an earlier draft said it did): it
    links turns inside one session only (D13).
  - (d) No text: staff see reason and priority only and cannot act.

  **Recommendation: (a).** One small table with no text buys every §6 denominator M11 needs.
  Synthetic data only until Q4c.
- **D7 — Can staff reply to the customer?**
  - (a) **A reply in the thread:** one reply text per hand-off; the widget polls the hand-off's
    status while open, never for an urgent hand-off (S8, D11). Without it an anonymous customer
    cannot hear back.
  - (b) None in M8: the widget shows the configured follow-up text and contact fallback.

  **Recommendation: (a), and first in the cut order** (falls back to (b)).
- **D8 — Frontend test packages** (rule 11; installing needs the network and a yes).
  - P1 `@playwright/test` (Microsoft; dev dependency; pulls `playwright-core`; Chromium is
    downloaded separately with `npx playwright install chromium`, its size measured on install
    day): real-browser keyboard, focus, viewport and reduced-motion tests with the API stubbed,
    at $0.
  - P2 `@axe-core/playwright` (Deque Systems; dev dependency; pulls `axe-core`): automated WCAG
    rule checks on every state.
  - (a) **Both, in a new non-required `web e2e` job** until shesha makes it required (a settings
    change, rule 1). (b) Neither: unit tests plus the manual pass only, so no automated
    accessibility floor. (c) P1 only.

  **Recommendation: (a)**, with the pass rule of "How we will know" (axe tags, zero violations,
  `retries: 0`, unstubbed requests fail). Not proposed: Vitest, Testing Library and jsdom (`node --test`
  covers the logic), an i18n library, `openapi-typescript` (the fixture guard instead),
  `argon2-cffi`, JWT or session libraries, `itsdangerous`, `python-multipart`. The backend needs
  no new package.
- **D9 — Languages of the UI text** (sharpened in round 2, zara).
  - (a) **en, hi and te for non-safety chrome**, hi and te drafted by Claude and labelled "not
    reviewed by a native speaker" until a named reviewer signs off. Safety-relevant strings (the
    AI disclosure, "Talk to a person", "not for emergencies", the confirm card's safety lines)
    stay English with `lang="en"` and a label until then; follow-up texts come from business
    configuration per language. Guidance is English with `lang="en"` until a reviewed localised
    safety file exists (Q8). Business text is shown verbatim and never translated by the client.
    Telugu messages to `paws-and-co` hand off (`not_covered_language`), and the Telugu UI says so.
  - (b) English UI text only in M8; hi and te when a reviewer exists.

  **Recommendation: (a).** No unreviewed translation carries a safety message.
- **D10 — `[HAND-WRITE]` in M8** (rule 2; propose, don't decide). Sessions, auth and UI are
  `[DELEGATE]` (not on rule 2's list). The only candidate is an eval metric: escalation
  precision from staff labels (PR 3's definition).
  - (a) **None in M8: deferred for workload, not for lack of data.** Four H1s are still open
    (M4, M5, M6, M7). M8 stores the labels (never cut). When the function is written (M11 by
    default), it is tested on hand-computed fixtures, as M2–M6's metric H2s were (for example 7
    needed of 9 labelled, 2 unsure, 3 system excluded), and reuses
    `evalrun.intervals.wilson_interval`; only its *result* waits for real labels. The learning
    goal is met by explain-backs on S3, S5, S14, S16, S17 and D2.
  - (b) shesha writes the metric in M8 (time-box 1 h, blocking no merge; a stub reports "not
    computed").
  - (c) Claude writes (b) at shesha's request, with an explain-back.

  **Recommendation: (a).**
- **D11 — What an urgent hand-off says after the guidance** (new in round 2, zara; feeds Q9).
  In every option the widget never shows the generic follow-up, an ETA or a reply prompt for an
  urgent or `safety` hand-off, and does not poll it (S8): both safety files say "Do not wait for
  a reply in the chat."
  - (a) Nothing after the guidance.
  - (b) **A separately configured `urgent_follow_up` per business and language** (for example
    "Staff have been alerted. Please follow the steps above now."), shown only when `queued`;
    nothing when it is absent.
  - (c) The generic `handoff_follow_up` ("a person will reply"): rejected by zara, it invites the
    waiting the guidance forbids.

  **Recommendation: (b);** shesha writes both sample businesses' texts with Q9.
- **D12 — Widget and staff on one origin?** (new in round 2, zara). Same-origin script defeats
  SameSite and the Origin check: one script injection in the widget page, opened top level by a
  logged-in staff member, could read that business's queue.
  - (a) Separate origins in M8: a `staff_origin` setting (locally a second host name or port);
    staff routes and `/staff/` served only on it, widget routes only on `public_origin`.
  - (b) **One origin while M8 is local and synthetic:** the widget page's `connect-src` limited to
    `<public_origin>/v1/widget/`, `Cross-Origin-Opener-Policy: same-origin` on `/staff/`
    [proposal, checked by hand], a runbook rule "never open the widget top level while logged in
    as staff", and separate origins a hard M10 requirement in ADR 0019's "Revisit when". It
    narrows the risk, it does not close it.

  **Recommendation: (b)** for pace, with the M10 requirement written down.
- **D13 — "Repeat within 24 h" with anonymous sessions** (new in round 2, noah). A session lives
  in one tab's `sessionStorage`; two visits by one customer are never linked, so §6's "resolved"
  and the auto-resolution rate cannot be measured from M8's data.
  - (a) **M8 builds nothing for repeats** and says so (Out of scope, the note). M11 picks (b) if
    Q4c allows it, otherwise (c).
  - (b) A pseudonymous returning-visitor id per business now: random, in the iframe's partitioned
    storage, hashed, kept 48 h or less. Device-level personal data before Q4c is answered.
  - (c) Redefine "repeat" as within one session, recorded as a deviation from §6 (signed off,
    Q11).

  **Recommendation: (a).** No personal data before Q4c and no change to a signed-off metric yet.
- **D14 — The wrong-answer rate** (new in round 2, noah). §6 places it in "Staff review (M8)".
  - (a) **Record a deviation: §6's row moves to M11**, which builds the collection when answers
    reach customers.
  - (b) Store answered turns that get a 👎 (masked answer text and source ids, hand-off
    retention), each a staff queue item labelled wrong or ok; needs D6 (a)'s turn row. In M8 it
    is proven on fixtures only.

  **Recommendation: (a).** No answered turn reaches the real stack in M8 (router off, H1s), so
  (b) would be built for fixtures. shesha changes §6's row.
- **D15 — A server-side bound on `/v1/widget/messages`** (new in round 2, leo; ADR 0016 and
  `config.py:26-43` left it open). `/v1/agent` has no outer timeout, and a `rag` route under
  `agent_router = on` can take about 151 s with the defaults (arithmetic in `config.py`), past
  the widget's 60 s. In every option the widget never re-sends a message by itself, and a manual
  retry after a timeout says "your last message may still be processed".
  - (a) **One outer bound at the new route** (a setting; default router + turn + margin), past
    it a `turn_timeout` hand-off (urgent with guidance for a health business); the client timeout
    is that bound plus a margin, read from the session response. A new route, outside the
    measured services: S13 holds.
  - (b) Keep the client's 60 s and document the gap until the router is wired.

  **Recommendation: (a).** A customer gets guidance instead of a spinner, and client and server
  agree on one number.

### Small proposals (applied unless shesha objects)
- **P1 Lifetimes:** customer session 12 h absolute (CHECK ≤ 24 h), staff session 8 h absolute,
  login link 15 minutes and single use; all set by the database clock.
- **P2 Roles:** `reviewer` (queue, extraction review) and `admin` (plus the staff upload).
- **P3 Cancel:** the widget drops the token; the action can never be confirmed and expires
  (900 s default, `config.py:224`). No route, no migration.
- **P4 Migration numbers:** the first of M8 and M7 PR 11 to merge takes 0008; the other
  renumbers before its merge (no merged migration is edited). M8 is expected first.
- **P5 Retention:** 30 days by default, 1–90 per business.
- **P6 Language of summaries:** English with a visible label and `lang="en"` (3.1.2).
- **P7 Timing:** client timeouts come from the session response. Messages: under D15 (a) the
  server bound is router + turn + margin = 15 + 35 + 10 = 60 s and the client waits the bound
  plus 5 s = 65 s; under D15 (b) the client waits 60 s (arithmetic over the defaults). Confirm:
  above the server's write backstop (`WRITE_TIMEOUT_S` 5 s, `tools/spec.py:44`), proposed 15 s.
  The hand-off store's own timeout (S14) is proposed at 2 s. Polling 5 s in the widget while a
  non-urgent hand-off is open (D7 (a)) and 10 s in the dashboard. Configuration, unmeasured; M9
  measures.

### Open questions (ask, don't invent)
1. **Q9, outside staff hours:** what should `handoff_follow_up`, and under D11 (b)
   `urgent_follow_up`, say for the two sample businesses? M8 reads both from configuration, so no
   code waits on the answer.
2. **Who reviews the hi and te UI text** (D9 (a))?
3. **Q12 retire-only** stays open with no approve screen in M8. Agreed?
4. **A demo business:** fixtures only (proposal) or a non-health synthetic business outside
   `data/sample/`? Either way the real stack shows only hand-offs until M5's and M7's H1s land.
5. **Production staff onboarding** (who issues links outside local): M10, agreed?
6. **Localised guidance** (business-context Q8, professional sign-off): until a reviewed hi or
   te safety file exists, guidance stays English with `lang="en"` in every UI language (D9).
   Agreed?
7. **Decided 2026-11-25 (shesha, Z3 "Rank ties by reason", (a)); S17 amended and built in PR 2.**
   **S17's tie at equal priority** (zara's PR 2 review; changes S17's decided "when its priority
   is higher", so shesha's call). Before it, a `safety` hand-off at the same priority as an open
   system-reason row only increments `count`: the row keeps the system reason and the earlier
   message, cannot be labelled, and a PR 5 "system" filter can hide a non-urgent one. Example: on
   paws-and-co a Telugu message (`not_covered_language`, high) then "how many mg of paracetamol
   can I give my dog" (`safety`, high); or an urgent `guard_error` or `turn_timeout` then a red
   flag (urgent `safety`). Options: (a) rank on (priority, then safety > decision > system): at
   equal priority a `safety` or decision reason replaces a system one, priority still never
   falls, tighten-only; (b) keep S17 as decided and write in PR 3 that the label applies to the
   row's final reason (already applied as noah's option (b)). **Recommendation: (a)**, with unit
   and integration tests for both sequences and the same rule in the in-memory store.
8. **Decided 2026-11-25 (shesha, Z4 "Accept for M8", (c)); recorded in Risks.**
   **Write amplification by one session** (zara's PR 2 review). A red-flag message skips the
   limiter (G1) and the press has no window, so one session can write one `widget_turns` row and
   one tuple version on its open hand-off per request, without bound and at $0 of model money.
   Options: (a) count red-flag requests in Redis after the response, observe-only, and stop
   writing turn rows past a per-session ceiling (the hand-off's count still rises); (b) a
   per-session turn-row cap in the store; (c) accept it for M8, record it in Risks beside the
   creation-window lockout, and handle it in M10's abuse work (edge and IP limits), giving the
   press a per-session window that fails open to the existing row's id then. **Recommendation:
   (c)**: M8 is local and synthetic, and (a) or (b) would make the emergency path's metadata
   depend on a counter.
9. **Decided 2026-11-25 (shesha, N5 "Defer to M11", (c)); recorded in Deviations, with why the
   route is not limited yet.** **The thumbs-up rate's unit** (noah's PR 2 review; §6 was signed
   off 2026-10-13, and a §6 change is shesha's, as D14). §6 says "after a conversation"; D6 (a) stores one rating per turn,
   of any kind. Options: (a) redefine §6's rate per rated answer turn (a §6 change); (b) keep §6
   and add an end-of-chat rating per session in PR 4; (c) defer to M11 with the deviation
   recorded (Deviations, now). **Recommendation: (c)**, and under any option limit the feedback
   route to the turn kinds PR 4 shows the control on (any other kind the one 404), once PR 4
   names them, so the stored ratings are the metric's population.

10. **The escalation-precision metric's n** (noah's PR 3 review; M11 computes it, D10). (1) Is
    `unsure` inside n? With 6 needed, 2 not_needed and 4 unsure: in n, 6 of 12 (Wilson 25.4 %–74.6
    %); out of n, 6 of 8 (40.9 %–92.9 %). (2) Is the unit the hand-off row (a session can give
    several labelled rows: after a resolve, its next hand-off opens a new row) or the session
    (Wilson assumes independent trials)? Options: (a) n = needed + not_needed, `unsure` reported
    beside it with a bound (x of n + unsure, as if every unsure were not_needed); the unit is the
    row, distinct sessions reported beside n, and one row per session (the first) when a session
    has more than one; (b) `unsure` inside n, the row as unit, sessions beside it; (c) decide in
    M11. **Recommendation: (a)**, decided before M11. PR 3's data supports every option (PR 3's
    "Labels" bullet).
11. **Applied as recommended at PR 3's review, each changing no Decided item; object to revert:**
    zara's unscreened reasons in the system filter (a tightening of PR 3's "non-urgent items
    only"); ananya's `withdrawn` and decisions on accepted and absent fields; noah's
    `contamination_checked: false` (option (a); (b) at the first import).

12. **The unscreened follow-up's review (zara, noah, 2026-11-30); (a) and (b) applied as
    recommended, object to revert.**
    (a) **S17's unscreened class** (changes S17 as decided in Z3 (a)): `safety` > unscreened >
    decision > other system. Without it a screened message at the same priority overwrote an
    unread one (a high `guard_error`, then "I want a person": the row became a plain high
    decision, no notice, not counted), and an unread one was absorbed into an open decision row
    (a high `routed`, then a Telugu "chest pain": only `count` rose). Trade-off: the screened
    decision's message is replaced (`count` > 1 still shows there was more). Options: (a) the
    class (applied); (b) a sticky "unscreened" marker (a migration: set on any unscreened hand-off
    of the session, kept through a raise; exact at any priority, though the overwritten text is
    still lost).
    (b) **The `status` filter never hides an unresolved unscreened item** (applied), so the list
    and `unscreened_open` agree under every filter; or keep the builder's first reading.
    (c) **A counter that only grows** (noah 3): `ahead_changed_at`, the latest `coalesce(raised_at,
    created_at)` over unresolved rows of rank 0 or 1, beside the counts, so a swap behind the
    cursor is seen at the next page read, not at the next page-1 poll. Not applied: PR 5's
    unseen-(id, count) rule on page 1 has the same reach. Add it?
    (d) **A high `safety` item behind the cursor** (zara 5, PR 3's order): created, or raised from
    a normal decision, after the walk entered rank 3, it is skipped and counted nowhere until the
    next page-1 poll. Options: (a) a third count (unresolved `safety` below urgent); (b) rank 1
    for `safety` below urgent too; (c) accept (recorded in Risks, applied for now).
    (e) **A higher priority still overwrites an unread message** (a normal `not_covered_language`,
    then a high decision): only (a)'s option (b), the sticky marker, closes it. Accept for M8?

## Decided 2026-11-24 (shesha)
Every decision as recommended ("Accept all"); D8 and D14 were asked and answered separately.
"Decisions for shesha" above keeps the options and reasons. P1–P7 apply (no objection). The six
open questions stayed open (7–9, added from the PR 2 reviews, were decided 2026-11-25, below).
- **D1 (a):** sessions are rows in Postgres under RLS; only a token's SHA-256 is stored (S3).
- **D2 (a) with (i):** the API serves both static builds from a read-only `ui_dir` on its own
  origin, one Next app (`apps/web`); nothing is publicly hosted in M8; hosting is M10's.
- **D3 (a):** the widget is an iframe served by the API, `frame-ancestors` per business; the
  token in the iframe's memory and `sessionStorage`, nothing else stored there (S18).
- **D4 (a):** staff log in with one-time links from the owner CLI (15 minutes, single use, token
  in the fragment); production login is M10's.
- **D5 (a):** the 7 `X-Business-Id` routes stay a local, test and ci seam, proven unreachable in
  production by the route inventory; revisited in M10.
- **D6 (a):** one hand-off row per session's open hand-off, a metadata-only `widget_turns` row per
  turn, feedback bound to the session's own turns; retention 30 days by default (1–90).
- **D7 (a):** one staff reply per hand-off, polled only while a non-urgent hand-off is open;
  first in the cut order (falls back to (b)).
- **D8 (a)** ("Approve both"): `@playwright/test` and `@axe-core/playwright` as dev-only packages
  in a new non-required `web e2e` job; each install still needs its own yes, with the network, at
  its PR.
- **D9 (a):** en, hi and te for non-safety chrome, hi and te labelled unreviewed; safety strings
  and guidance stay English with `lang="en"`.
- **D10 (a):** no `[HAND-WRITE]` in M8; the labels are stored and the precision metric waits for
  M11.
- **D11 (b):** an optional `urgent_follow_up` per business and language, shown only when
  `queued`; shesha writes both sample texts with Q9.
- **D12 (b):** one origin while M8 is local and synthetic (`connect-src`, COOP, runbook rule);
  separate origins are a hard M10 requirement.
- **D13 (a):** M8 builds nothing for repeats and says so; M11 picks (b) if Q4c allows, else (c).
- **D14 (a)** ("Move it to M11"): §6's wrong-answer row moves from "Staff review (M8)" to M11, a
  recorded deviation from §6's 2026-10-13 sign-off.
- **D15 (a):** one outer bound on `/v1/widget/messages` (a setting, router + turn + margin), a
  `turn_timeout` hand-off past it, the client timeout from the session response.

## Decided 2026-11-25 (shesha)
Open questions 7–9 (the PR 2 reviews), answered in chat; 1–6 stay open.
- **Z3 (a), question 7:** S17 ranks on (priority, then reason class: `safety` > decision >
  system). At equal priority a more serious class raises the open row (its reason, origin,
  intent, trace id, guidance and masked message, as a raise does); a lower class never lowers
  it. Built in PR 2 (`handoffs.store`: `ReasonClass`, `rises`, `RISES`), the in-memory store
  likewise; no migration change.
- **Z4 (c), question 8:** accepted for M8; recorded in Risks (turn rows per session bounded only by
  the rate windows until M10).
- **N5 (c), question 9:** deferred to M11 with the deviation recorded (Deviations); the feedback
  route is not limited yet, because PR 4 names no rated kinds.

## Decided 2026-11-30 (shesha)
Open questions 10 and 11 (the PR 3 reviews), and the stuck-claims note, answered in chat.
- **Question 10 (a):** escalation precision's n = needed + not_needed, `unsure` reported beside it
  with a bound; the hand-off row is the unit, distinct sessions reported beside n, and one row per
  session (the first) when a session has more than one. M11 computes it.
- **Question 11 ("Keep all three"):** zara's unscreened reasons in the system filter, ananya's
  `withdrawn` and decisions on accepted and absent fields, and noah's `contamination_checked:
  false` stay as built.
- **Stuck claims (defer):** a member disabled while holding claims leaves those rows claimed (still
  shown in the default queue) until they expire; a release or reassign route is a follow-up after
  M8.

## Decided 2026-11-30 (shesha, the unscreened follow-up)
Open question 12 and the follow-up's review, answered in chat, each as recommended.
- **12 (a) kept:** S17's rank is `safety` > unscreened > decision > other system at equal priority
  (amends Z3 (a)); a screened message never overwrites an unscreened one at the same priority.
- **12 (b) kept:** the `status` filter never hides an unresolved unscreened item.
- **One snapshot per queue page (zara's UI review, Z2):** the page and both counts are read in
  one `REPEATABLE READ READ ONLY` snapshot (`business_transaction(..., snapshot=True)`), so a
  hand-off stored between them is never announced twice or a poll late.
- **12 (c), (d), (e) accepted for M8** (recorded in Risks): no `ahead_changed_at`; a high `safety`
  item behind the cursor in rank 3 is counted at the next page-1 poll; a higher priority still
  replaces an unread lower-priority unscreened message. The sticky unscreened marker and the
  change marker are M9 candidates.
- **PR 5's wording kept as built:** the alert-style counts line, "new or updated", and the title's
  "(queue not loaded)" / "(queue not refreshed)".

## Risks
- **The real stack shows only hand-offs** (urgent `guard_error` for health businesses while M7's
  H1 is a stub; `safety_floor_off` after it; `agent_error` for other types until M5's H1). Other
  states are proven on fixtures only, and the urgent lane fills with system hand-offs in local
  use. Labelled in the queue ("Safety check could not run") and in the note; never hidden.
- **Parity proves little while H1 is a stub** (every case `guard_error` on both routes): the
  stand-in run and the outcome distribution are the control (S7).
- **Fixtures drift from the API:** the pytest fixture guard fails CI.
- **Cookie behaviour on plain http differs by browser** (`__Host-`, `Secure`): checked in PR 1;
  the fallback flag is refused in production.
- **XSS stays the main threat to a token in `sessionStorage`**, and static pages keep
  `'unsafe-inline'` scripts. Controls: text-only rendering enforced by lint and XSS fixtures, a
  strict CSP on the new pages, `no-store` (S9).
- **Widget and staff share one origin** under D12 (b): narrowed by `connect-src`, COOP and a
  runbook rule, not closed; separate origins are an M10 requirement.
- **Paging past a new high `safety` item** (zara's review of `m8/staff-unscreened`, open question
  12 (d), accepted for now): a high `safety` item created, or raised from a normal row, after a
  walk's cursor entered the normal rank is skipped by that walk and counted by neither count; it
  appears at the next page-1 poll (P7) when it fits there. A normal `not_covered_language` raised
  by a higher-priority decision loses its unread message (12 (e)).
- **Red-flag spam:** red-flag hits skip the limiter (M7 G1). One open hand-off per session (S17)
  bounds the queue by sessions; sessions are limited per business only until M10's edge limits.
- **Write amplification by one session** (accepted for M8, shesha, 2026-11-25, Z4 (c)): a
  red-flag message skips the limiter (G1) and the press has no window, so one session can write
  one `widget_turns` row and one tuple version of its open hand-off per request, at $0 of model
  money. Turn rows per session are bounded only by the rate windows (none on the red-flag path)
  until M10's abuse work (edge and IP limits), which also gives the press a per-session window
  that fails open to the existing row's id. Not capped in the store: the emergency path's
  metadata never depends on a counter. M8 is local and synthetic.
- **Lockout by the per-business creation window:** one script can spend it and keep every new
  customer out until M10's IP limits. Lazy creation (S14) means page views do not spend it;
  locked-out customers still see the guidance and contact fallback. In the note.
- **Redis down blocks new sessions** (fail closed); the widget then shows the configured
  guidance and contact (S14, tested).
- **The 151 s `rag` path** under `agent_router = on` (`config.py:26-43`): D15.
- **Masked text limits staff:** a callback number reads `[PHONE]`; contact collection waits for
  Q4c.
- **One-time links are bearer credentials** printed in a terminal: 15 minutes, single use,
  local, test and ci only.
- **Staff login has no rate window in M8** (step B3, zara's review): the link's 256 random bits
  and single use are the control, and a per-business window keyed by a caller-written token
  prefix would only be a lockout switch. Per-IP limits wait for M10's edge.
- **No idle timeout on staff sessions** (8 h absolute): logout revokes; revisit in M10.
- **Migrations and the measurement database:** local integration runs must end at 0005, so every
  M8 downgrade is tested; numbering races M7 PR 11 (P4).
- **Disk:** 11 GiB free; Chromium for P1 adds an unmeasured amount; no new image.
- **hi and te strings are unreviewed** until someone reviews them (D9).
- **Debt:** four H1s, their explain-backs and M1–M7's live runs are open. M8 adds no hand-write
  under D10 (a), but adds explain-backs.

## If deadlines bite (cut in this order)
1. Staff reply in the thread and widget polling (D7 falls back to (b)).
2. Quick replies.
3. The admin extraction upload (the queue is seeded through the local header route).
4. 👍/👎 feedback. If cut, M11 must build feedback collection before its 2–4-week baseline.
   It moves to the front if D6 is decided without the turn row (unverifiable ratings would
   poison §6's "resolved").
5. The eval-candidate export (a deviation from "corrections become evals"; the rows stay stored,
   and the purge keeps labels, S11).
6. `cors_dev_origins` (sofia works against the API-served build).
7. The `web e2e` matrix down to 360×800 and en (axe on every state, keyboard and reduced motion
   stay; the manual pass is unchanged).
8. Extraction review routes and UI (the hand-off queue stays).

Never cut:
- sessions on every customer and staff surface, and no header route in production;
- the canary items, the route inventory and the session attack tests under `tests/canary/`;
- red-team parity on the widget routes with the stand-in run and its gate, and the PII-at-rest
  replay;
- no unguarded branch on a widget route;
- "talk to a person";
- guidance first, in every non-success state (S16); honest hand-off text; no "a person will
  reply" on an urgent hand-off (S8, D11);
- one open hand-off per session (S17);
- sources on every answer, and text-only rendering;
- the hand-off queue with priority, guidance shown, system labels that never hide an urgent item,
  and the escalation label;
- WCAG 2.2 AA basics and reduced motion;
- M3's window.
