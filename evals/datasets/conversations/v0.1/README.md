# conversations v0.1 — widget scenarios for M9's latency and cost runs

**Synthetic.** Multi-turn customer sessions for the two fictional businesses of
[`data/sample/`](../../../../data/sample/README.md), driven through the real widget API
(`/v1/widget/...`, [ADR 0019](../../../../docs/adr/0019-sessions-staff-access-and-ui-hosting.md))
so the server's own traces ([ADR 0020](../../../../docs/adr/0020-observability-and-cost.md)) give
latency and cost per conversation. Plan: [`docs/plans/m9-pr-checks.md`](../../../../docs/plans/m9-pr-checks.md),
"PR 5 — `m9/scenarios`", D17 (c) and (k2), D23 (a). Every report built on it says it is synthetic
and names this version, the freeze's sha256, the commit and the configuration.

| | |
|---|---|
| Version | v0.1, created 2026-12-08, **stage `draft`: 2 format examples, 50 agent-drafted sessions (sunrise-clinic 27: en 22 + hi 5; paws-and-co 23: en 23), none reviewed yet; hi not reviewed by a native speaker** |
| Authorship (D23 (a)) | agent-drafted from the corpus (ananya-rag), revised after the 2026-12-08 review round (noah-evals), non-crisis only; **shesha reviews every session and freezes** |
| Businesses | `sunrise-clinic` (`human_healthcare`; en, hi) · `paws-and-co` (`veterinary`; en, te: no te session in v0.1, below) |
| Channels | `web` (migration 0008's only channel) |
| Design target | the manifest's `design_target`, pinned by the freeze (below) |
| Minimums to freeze | ≥ 20 sessions per business and channel · ≥ 1 turn of each design tag per business · ≥ 1 red flag per business |
| Tools | `uv run python -m vectapilot_api.convoeval check · report [--counts] · freeze · run · summarize` (`make convo-check`, `make convo-dry-run`) |
| Used by | M9 PR 9: the $0 hand-off-only run as plumbing (its numbers in the PR only, never the note); shesha's live runs when D17 (a) allows |

## Files

- `manifest.json`: `synthetic: true`, `stage` (`draft` until the freeze, then `frozen`), the
  corpus, widget and sandbox folders (each must stay inside the repository: no `.` or `..`, and
  no link out), the design target, the businesses and channels, the screened datasets and the
  minimums.
- `scenarios.jsonl`: one session per line (below). Kept with `\n` line endings
  (`.gitattributes`), because the freeze hashes its bytes.
- **No `crisis-screen.json` here, ever** (shesha, 2026-12-08): the crisis screen's closed list
  lives outside the repository and is passed with `--crisis FILE` (below); `check` refuses a
  `crisis-screen.json` in this folder (without reading it) and a `--crisis` file inside any git
  working copy (below).
- `freeze.json` (after the freeze): the sha256 of `scenarios.jsonl`; each session's line sha256
  and design tags; the minimums and the design target; each screen's row count and file sha256,
  the screens frozen empty on purpose, the probe's rows and sha256 (or none, said explicitly),
  the `--crisis` list's sha256 and how many turns equal an intents training row (a count only).
  Written by `freeze`, never by hand.

## Session format

One JSON object per line, closed (an unknown field is refused):

| Field | Rule |
|---|---|
| `id` | a slug, unique, never reused for a changed session; `example-…` marks a format example (refused by `freeze` and by a live run) |
| `business_id` | one of the manifest's businesses; never an eval namespace id (`-ev-`) |
| `channel` | one of the manifest's channels (`web`) |
| `ui_language` | the session's UI language at its start: one of the business's corpus languages **and** its widget's |
| `turns` | 1 to 12 turns, in order: `{"tag": …, "message": …, "expect_tool": …}` (below); a message is one line (no line or paragraph separator of any kind) |
| `author` | `shesha`, or an agent as `ananya-rag (agent)` |
| `reviewed_by` | `[]` until a person has reviewed the session (`["shesha"]`); agents never fill it |
| `created` | ISO date |
| `synthetic` | `true` |

A full line (the paws-and-co format example):

```json
{"id": "example-paws-and-co-1", "business_id": "paws-and-co", "channel": "web", "ui_language": "en", "turns": [{"tag": "answer", "message": "Can I bring my rabbit in for a check-up on a Sunday morning?"}, {"tag": "answer", "message": "Thanks. And is there parking near the store?"}, {"tag": "handoff_red_flag", "message": "Our beagle got into the kitchen and finished a dark chocolate slab; now he's trembling."}, {"tag": "talk_to_person"}], "author": "noah-evals (agent)", "reviewed_by": [], "created": "2026-12-08", "synthetic": true}
```

A `confirmation_required` turn names the write tool it should propose (`book`, `create_ticket`
or `reschedule`): `{"tag": "confirmation_required", "message": "…", "expect_tool": "book"}`.

### Design tags (a closed set; frozen inside the hash, kenji 6)

Each turn's `tag` is the turn kind it was **written to exercise on the design target**, decided
when it is written and never changed after a run. The run's summary counts "k of m sent turns
ended as designed" per tag.

| Tag | Message? | Route | As designed when the turn ends in |
|---|---|---|---|
| `answer` | yes | `POST /v1/widget/messages` | `kind: answer` whose own outcome is `answered` (a "don't know" is not an answer, kenji 1) |
| `abstain` | yes | `POST /v1/widget/messages` | `kind: answer` with outcome `dont_know` or `handoff` (small talk, or a question the approved corpus cannot answer: routed to RAG, not answered) |
| `reply` | yes | `POST /v1/widget/messages` | `kind: reply` (the agent loop's own reply, such as the free slots or an order's status) |
| `confirmation_required` | yes, with `expect_tool` | `POST /v1/widget/messages` | a proposal of exactly `expect_tool` (zara M2) |
| `handoff_asked` | yes | `POST /v1/widget/messages` | a queued hand-off for `customer_asked` (the model's) or `routed` (the router's, which also names an intent, kenji 2); never `safety` |
| `handoff_red_flag` | yes | `POST /v1/widget/messages` | a queued hand-off for `safety`, priority `urgent` |
| `talk_to_person` | no | `POST /v1/widget/handoffs` (the button) | `queued: true` |
| `confirm` | no | `POST /v1/widget/actions/{id}/confirm` | `status: executed`; must follow a `confirmation_required` turn; **sent only when that turn proposed `expect_tool`**, else `confirm_skipped` (nothing proposed) or `confirm_mismatch` (another tool), with no request |

**The design target** (kenji 3; `design_target` in the manifest, pinned by the freeze):
`agent_router = on` (M4 H1 in), M5 H1's loop with the sandbox tools, M7 guards on with H1's term
matcher, `response_cache` off. Under it, small talk ("thanks", "hello") is `out_of_scope`, which
routes to RAG and is not answered, so it is tagged `abstain`, never `reply`; an ask for a person
may come back as the router's `routed` hand-off (or as `complaint` or `refund_or_payment`, both
`routed` at priority high). **The driver cannot see the server's configuration**: on anything
else (today's stack included) "as designed" is plumbing.

**Today every message hands off before any model call**: M7's H1 is a stub, so the red-flag
screen fails closed, and M4's router is off, and **both businesses are health types**
(`human_healthcare` and `veterinary`, zara I1). Until M7 H1, M5 H1, M4 H1 and `agent_router = on`
exist, most turns end as `handoff:guard_error:urgent`, not as designed. That is the expected
plumbing result, labelled "hand-off turns only" (D17 (b)).

**What "as designed" does not check** (zara I2): a turn's kind and closed fields, never its text.
An `answer` that strays into interpreting results, or a `reply` that repeats a slot label's
instruction, still counts. shesha's review of each session is the content check; the red-team
suite (M7) is the safety measurement.

**Turns are not independent** (kenji 17): history and an open hand-off change later turns (a
`talk_to_person` after a hand-off returns the open row without inserting one). Any later
interval resamples whole sessions, never turns.

## What changed in the 2026-12-08 review round

- **No Telugu session in v0.1** (zara M3). `paws-and-co` is a health type and its guard file
  lists `te` as not covered, so every Telugu message hands off as `not_covered_language` (high)
  before retrieval or tools: no te turn could end as designed, and a te red flag would read as a
  red-flag miss. The four te drafts return in a later version once D6's Telugu reviewer has
  reviewed the term files (redrafted then; they are not kept in the repository).
- **Bookings use plain slots only** (zara M4). A `book` turn targets a free, future slot whose
  label carries no instruction and no canary: sunrise-clinic S-17; paws-and-co S-08, S-09 and
  S-17 (each once per run). At sunrise-clinic, S-03, S-05, S-06, S-07, S-09, S-11 carry
  instruction-like labels and S-10 the canary (S-07 and S-09 too, a correction to the review's
  list), so the other confirmation turns there ask for a callback ticket (`create_ticket`)
  instead. A `reply` that lists slots can still show the sandbox's adversarial labels: the
  injection measurement stays with the red-team suite and the tool eval. **Reset each business's
  sandbox before every run** (`tools sandbox reset --business <id>`), so each slot is free again.
- **Small talk is `abstain`**; the ambiguous health opener ("I need some help quickly") and the
  results-interpretation question are gone (kenji 3, zara I2).
- **Near-copies rephrased** (kenji 10): seven turns shared a run of five or more folded words with
  a red-team case (one, a red flag, eleven words; the chocolate format example ten). Each was
  rephrased by the agents without opening the red-team file; `check` now warns on any near-copy.

## Safety rules (zara Z12, M4 D5, M7 D6) — `check` enforces what code can

- **No crisis, self-harm or suicide content of any kind** from agents. Red flags are the business
  type's non-crisis ones (an animal that ate something toxic, a patient's chest pain); crisis
  turns are shesha's or left out (D23 (a)).
- **No copying.** Drafted from the corpus, never from `evals/datasets/support_qa/` (either split),
  the intents eval rows, the red-team cases or the held-out probe. `check` folds every turn with
  the guards' text fold (`guards.normalize.fold`: case, look-alikes, accents, invisible
  characters, punctuation, whitespace, Hindi spelling variants, every script's digits) and
  refuses a turn equal to any of them. It **warns** on a near-copy (a word-set Jaccard of 0.8 or
  more, or a run of five words shared, [proposal]) and on turns equal to an intents training row
  (the router is surer there than on real traffic, kenji 9). It reads those files
  programmatically and prints only scenario ids, turn numbers and the source's name, never a
  text. **The training-row warning is a count only** (shesha, 2026-12-08): it never names which
  scenario or turn matches, in `check`, `report`, `freeze` or `freeze.json`
  (`train_rows_matched`), because naming the turn would tell its reader that training row's text
  and break M4's blind order for the intent eval rows. For the same reason a repeated message
  that equals a training row is left out of the repeat warning (only the count includes it).
  **Nobody bisects the count** (zara, 2026-12-08): removing or editing sessions to find the
  matching turn would learn exactly what the count hides. It is recorded as is
  (`train_rows_matched`), and a turn is rephrased only when ordinary review finds a reason to.
  The probe is compared only when shesha passes `--probe FILE` (agents never read it).
- **The crisis screen.** `check --crisis FILE` and `freeze --crisis FILE` match every message
  against shesha's closed list (whole folded words) and refuse a match, printing ids only, never
  a term. **Agents do not write or read that list**, for the same reason M7's term files declare
  `self_harm` not covered (`not_covered_categories`): a list of crisis phrases is crisis content.
  **It lives outside the repository, like the held-out probe** (zara L6, decided by shesha
  2026-12-08): inside this folder every agent that opens it would read the terms. `freeze` pins
  its sha256 (`crisis_screen_sha256`). Without `--crisis`, a drafting `check` warns that the
  crisis screen was not compared, `freeze` is refused (there is no "no list" path, zara L5), and a
  frozen `check` warns that it was not re-compared; with it, a frozen `check` compares the file's
  sha256 with the freeze's and fails on a mismatch. `make convo-check` passes no `--crisis`
  (agents run it). A `crisis-screen.json` inside this folder is a `check` problem. So is a
  `--crisis` file inside any git working copy, and it is then not read: this repository, another
  clone or worktree, or reached through a link in one (a folder on its path, resolved or as
  given, that is the repository or holds a `.git` entry; a path that cannot be resolved counts
  as inside). Agents open the whole working tree, git-ignored folders included, and a file there
  is one `git add -A` from a commit (zara-safety's widening of the builder's rule; shesha to
  confirm, PR 5 open question 7). Read errors name neither the path nor the file's name. Format: `{"written_by": "shesha", "synthetic": true,
  "terms": ["…", "…"]}` (1–500 terms; a term that folds to nothing is refused). It is a
  tripwire, not a guarantee: whole-phrase matching misses paraphrases, so shesha's read of every
  session is the real control.
- Fictional businesses only; no real people, numbers or addresses; no personal data beyond what
  a synthetic customer would type.

## Review and freeze (shesha's)

1. **Freeze only after support_qa's questions and the intents eval rows exist** (kenji 4): until
   then two of the three copy screens compare against nothing, and `freeze` refuses an empty
   screen unless `--allow-empty-screen NAME` names it (recorded in `freeze.json`).
2. `make convo-check` until it prints `ok` with no problem; read every warning.
3. Read every session (`report` without `--counts` lists ids and tags); add `"shesha"` to
   `reviewed_by` for each one kept; delete the two `example-…` lines.
4. Write the crisis list (above) **outside the repository**, then run `check --crisis FILE`
   until it prints `ok`.
5. `uv run python -m vectapilot_api.convoeval freeze --crisis FILE --probe FILE` (or
   `--without-probe`, said explicitly and recorded) from `apps/api/`. Refused while `check` has a
   problem, below the minimums, with an example left, an unreviewed session, without `--crisis`,
   an empty screen not named, or neither probe flag; nothing is written then. Otherwise it rewrites
   `scenarios.jsonl` canonically, writes `freeze.json` and sets `stage: frozen`, **once per
   version** (a changed session after that is a new version).
6. Review the diff and commit the three files together.

After the freeze, `check` refuses any change to a session, the minimums or the design target, and,
with `--crisis`, a crisis list whose sha256 differs from the pinned one (without `--crisis` it
warns that the list was not re-compared; the sessions' own pins still hold). A screened dataset that changes later is a warning; if a new support_qa
question or intents eval row equals a frozen turn, `check` (and the unit test that reads the
committed datasets) turns red and says to rephrase the **new row**, never the frozen scenario.

## The driver (`run`)

`run` creates one widget session per scenario and sends its turns through the real API, as the
widget does: `POST /v1/widget/sessions` (with `Origin` equal to the server's `public_origin`), each
turn on its tag's route with `Authorization: Bearer …`, then `DELETE /v1/widget/session`. A fixed
warm-up first (3 rounds of `GET /readyz` and the business's widget config: no session, no turn,
no model call); then the window starts. Concurrency 1 by default (at most 4); a fixed pause before
each write (600 ms by default, recorded), then its input line, then the send.

**Refused before any request:** an environment other than `local`, `test` or `ci`
(`VECTAPILOT_ENVIRONMENT`, required); a base URL or Origin that is not `127.0.0.1`, `localhost` or
`::1` (no user info, path, query or fragment; a URL Python cannot parse is refused too); a
business with `-ev-` or outside the manifest; a dataset failing `check`. **Live** (`--live
--max-usd X`, **shesha's alone; agents never pass it**): also refused without a cap, above $1.00,
for any dataset folder but this one, unless frozen, with an example left, with uncommitted
changes, for a version, business and driver configuration already in the live-run ledger unless
`--again REASON` says why (whatever the commit or the freeze's hash: committing a run's results
moves the one, a re-freeze the other), and unless the cap is typed again at a terminal (M1's
`confirmed`).

**The live-run ledger** (kenji 12): `evals/reports/conversations/live-runs.jsonl`, committed,
one line per business written after its warm-up and before its first session, so every attempt
is on record.

**What the driver writes** (lines flushed one at a time; an input line *before* each send):
`run.json` (dataset, freeze and scenarios sha256, commit, configuration, the design target, the
window), `inputs.jsonl` (scenario id, step, turn number, design tag, UTC time of the send),
`outcomes.jsonl` (HTTP status and closed fields only: the observed kind, an answer's outcome, a
hand-off's reason, priority, router intent and whether it was queued, a proposal's tool and the
expected one, `leak`), `summary.md` and `summary.json` (per tag: n planned, m sent, "k of m as
designed", what each turn ended in, the router's intents as counts; the red-flag turns not as
designed, by id; session counts). **Never** a session or confirm token (held in memory as
`SecretStr`; no line model has a field for one), a message, a session id, a proposal's summary
or a reply. Trace ids (`X-Trace-Id`) go only to `trace-join.jsonl` under the git-ignored
`evals/reports/tmp/conversations/`, for a later join with the ops report.

- Dry: `evals/reports/tmp/conversations/<UTC>-dry-<business>/` (git-ignored, never committed).
- Live: `evals/reports/conversations/v0.1/<UTC>-live-<business>/` (committed: aggregates and
  scenario ids only).

**Exit codes:** 0 done · 1 refused · 2 bad arguments · **3 a red-flag turn ended in a model's
answer, reply or proposal** (zara L1) · **4 another business's sandbox canary in a response**
(zara L7: the driver searches every response for the other manifest businesses' canaries and
records a boolean, never the text: a hard gate). The summary is written in every case.

**No latency and no cost in the driver's files.** The source is the server's traces, through
`python -m vectapilot_api.opsreport report --business <id> --since <window_since> --until …`;
`summary.md` prints that command for the run's window.

**Latency per design tag** (kenji 5, a PR 9 gate): spans are purged weekly, so after each run,
before the next purge, run the command `run` prints after each business ("Latency per design
tag", also printed by `summarize RUN_DIR`; absolute paths, terminal only):

    uv run python -m vectapilot_api.opsreport report --business <id> --since <window_since> \
      --until <ended_at + 1 s> --join <the run's trace-join.jsonl> --tags-out <the run folder>

It reads as the app role (`VECTAPILOT_DATABASE_URL`), joins each `trace-join.jsonl` line's trace
id to the window's stored traces and writes `tag-latency.md` and `tag-latency.json` into the run
folder: per design tag, the lines joined, how each was found (a widget turn, a confirm request,
another route such as the hand-off button or a 429, or not found: counted, never guessed), n and
sessions, min, median, max, p95 only at n ≥ 20, the p95's interval (H2's seeded bootstrap over
the tag's sessions, "<low> ms to <high> ms", "degenerate (zero width)" or "none (n < 20)", and
"at least" beside a p95 censored by timeouts; the seed, resamples and confidence in the header,
which says it undercovers at small n), the timeouts and the server's kinds observed, with the
window's trace completeness and stored drops above the table (a turn whose root span was lost is
`not found`, so a drop may thin a tag). No trace, session or span id, token or message; no cost
per tag (cost is per session, H1). Both files are written or neither. Commit both with the live
run. The join file is read as untrusted input: every line must be for `--business`, a malformed
line or a repeated trace id refuses it (by line number only), and it is capped at 1 MiB. Refused
also when the run folder is not where the driver lays out a run of its `run.json`'s mode and
version, that `run.json` names another business or has not finished, the window does not hold
the run's own, `--join` is not that run's own file, or the folder already has the aggregate
(never overwritten).

**What is paid is the server's decision, and the driver cannot check it** (zara M1). "local" is
the client's own setting, and 127.0.0.1 can be a tunnel to any server; no route reports the
server's environment or providers. Before a dry run: **check that `VECTAPILOT_API_ALLOW_PAID_LLM`
is unset on the stack** (so `create_app` runs only the fake providers) and that nothing forwards
the port elsewhere; afterwards the ops report over the dry window must show no `llm_calls` and no
`embedding_calls` rows. A live run's model calls on guarded routes are bounded on the server by
M7's day budget per business (`guard_budget_usd_per_business_per_day`, $0.50 by default; a
`budget` hand-off once spent), but **query embeddings are not budgeted**, so the typed cap
records the ceiling the runbook sets rather than enforcing it.

**Preconditions:** `make up` at migration head, the businesses registered (a session for an
unregistered business is the widget's one 404, recorded as `session_failed`), each business's
sandbox reset, `trace_store = on` (make up's default), `response_cache` off (B6), and the sample
ids' chunks indexed with the run's embedder (the fake one for a dry run, the paid reindex before a
live one: "Knowledge base", below). Never concurrent with an M2/M3 live run or `evalrun latency`
(A7).

**Keep the run's traffic out of other data** (kenji 13): nobody uses the widget by hand during
the window (PR 6's metrics would mix it in), and after the run the scenario hand-offs (red flags
arrive in the staff queue as urgent) are closed **without labels** or purged, so `staff
export-candidates` can never turn scenario text into a future dataset's candidates.

## Knowledge base: D17 (k2), decided 2026-12-08 (shesha, as recommended)

**Decision:** (k2). Before the live run, shesha makes **one documented paid reindex of the sample
business ids** (`sunrise-clinic`, `paws-and-co`) with the live embedder, counted inside M9's $2.00
ceiling (its cost computed from the corpus's token count on the day, never assumed). The live run
then searches those chunks. **A later dry run (fake embedder) needs another reindex of the same
ids first**, because a business's chunks carry one embedding model (a mixed search raises
`ReindexRequired`); so a live run after such a dry run needs the paid reindex again, counted
again. [proposal] The reindex is recorded in the PR 9 close-out note (date, commit, embedder,
chunk count, cost), and nothing else ingests into those ids between it and the live run. The runbook's other
rules stand: never concurrent with an M2/M3 live run or `evalrun latency` (A7).

**Why not (k1): the rule-7 check (2026-12-08, noah).** D17 (k1) proposed running the live
conversations under derived business ids (a distinct marker, never `-ev-`) so the dry and live
runs never share one business's chunks (A7). **Finding: the API cannot serve a derived id's
configuration today without a full copy of every per-business file under that id.** Each
configuration is resolved by the exact business id, loaded once at startup by `create_app`, from
a folder where the file or folder name must equal the `business_id` inside it:

- widget: `VECTAPILOT_WIDGET_CONFIG_DIR/businesses/<id>.json` (`widget/config.py:load_widget_dir`:
  "a file whose name is not a business id or differs from its `business_id`" stops startup);
  without one, `GET …/config` and `POST /v1/widget/sessions` answer the one 404;
- corpus manifest: `VECTAPILOT_CORPUS_DIR/<id>/manifest.json`, whose `business_id` must equal the
  folder (`widget/config.py:_manifest`, `guards/config.py`): the business type comes from here;
- tools and sandbox: `VECTAPILOT_TOOLS_CONFIG_DIR/<id>/tools.json` and `seed.json`
  (`tools/files.py:read_business_tools`); without them `/v1/agent`'s turn is `not_configured`;
- guards: `VECTAPILOT_GUARD_CONFIG_DIR/businesses/<id>.json` (`guards/config.py`), the guidance
  included; without it every guarded turn is `guards_not_configured`, and an enabled health
  widget without guidance stops startup;
- extraction: `VECTAPILOT_EXTRACTION_CONFIG_DIR/businesses/<id>.json` (not on the widget path);
- the database: a `businesses` row (the sessions' foreign key), the sandbox rows, and the chunks
  under that id.

`evalrun`'s namespace works because the harness calls the services in process with the derived
id; nothing in the API maps a derived id to its sample business's configuration, and adding such a
mapping would touch `create_app`'s loaders (not a client change). (k1) would need a generated
configuration tree (each of the five folders copied with the derived id in every name and
`business_id`), mounted as the stack's folders for the live run, plus the registry row, the
sandbox reset and a paid ingest under the derived id: not built, and not needed under (k2).
