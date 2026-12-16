# M8 close-out: shesha's remaining steps (PR 6)

> **Status (2026-12-01):** merged on `main` (ae4e243): PR 0 plan (#85), PR 1 sessions (#88),
> PR 2 widget API (#89), PR 4 widget UI (#90), PR 3 staff API (#91), the API follow-up
> `m8/staff-unscreened` (#92, cd3ea1a) and PR 5 staff UI (#94, ae4e243). M8's code is complete;
> this PR is the last. M8 has no paid step and no `[HAND-WRITE]` (D10 (a)).
>
> Prepared by maya on `m8/close-out` from the plan's PR 6 and the code at e8e18b3 (routes, CLI
> flags, settings and compose read on 2026-11-30); the dashboard's expectations in steps 1e, 1f
> and 2 re-read from PR 5's code at ae4e243 on 2026-12-01 (#92 added no route, CLI flag,
> setting or migration: it changed the queue's order, cursor and counts). Steps 1, 2 and 6, the
> decision in step 7 and
> the note's conclusions are shesha's: nothing below is done, and **nothing in this file is a
> result** (rule 3; the measurements already taken, sofia's bundle sizes and `web e2e` counts,
> live in the note with their commits, and steps 3 and 7 only point to them). The commands were read from the code, not run here: if one disagrees with
> what you see, the code wins, and tell maya so the runbook is fixed.

Each step says what to do, the exact commands, **the signal** that tells you it worked, **what
to record** (into the note, `docs/notes/m8-what-i-measured.md`, or into this file's tables),
who can help and what it needs first. `make` runs from the repository root; `uv run` inside
`apps/api/`; `npm` inside `apps/web/`.

## Rules for every step
- **M3's measurement window is still open** (CLAUDE.md, M3 D3): no `make reset-db`, no
  `docker compose down --volumes`, no `docker volume prune` or `docker system prune --volumes`.
  `make down` keeps the database volume and is fine.
- **The database ends at 0005.** `make up` migrates to head (0011 today) for the smoke; step 1h
  takes it back to 0005, as after every local integration run (Risks: "Migrations and the
  measurement database").
- **$0 only.** The guarantee is the configuration: the api container's environment holds no key
  and no `env_file`, and both `llm_provider` and `embeddings_provider` default to `fake` (the
  extraction route always builds on the fake provider, M6 E11). That also covers step 1f's
  guards-off window, where `/v1/agent` runs unguarded. (Besides, the agent route hands off before
  any model while M7's H1 is a stub.) No `--live` anywhere, no key in any terminal of this
  close-out.
- **Agents run only the project's own scripts** (`npm run ...`, `make ...`, `uv run ...`): no
  `npx` of anything not in `package.json`, no package install (decision 8).
- **Synthetic only.** Type no real name, number or address. The suggested messages use
  `example.com` (RFC 2606) on purpose.
- **D12 (b), one origin:** never open the widget top level in a browser where you are logged in
  as staff. Use one browser for the dashboard and **another browser's private window** for the
  widget (or the demo host of step 1c, which runs its own Chromium).
- **Login links are bearer credentials.** Open them; never paste one into a chat (Claude Code's
  included), a ticket or a commit. Each is valid 15 minutes and works once (P1). Also:
  - run `issue-link` in a terminal Claude Code and Cursor cannot read (not the Claude desktop
    app's Terminal panel), as for the API key;
  - paste the link into browser A's address bar; don't Cmd-click it (that opens the default
    browser, which may be browser B, and breaks the D12 rule below);
  - afterwards clear the terminal's scrollback (Cmd+K) and copy something else over the
    clipboard;
  - an exposed link that has not been used: open it at once or let it expire (15 minutes).
    There is no command that revokes one link; `disable` makes it useless but has no re-enable.
    Step 1h's downgrade to 0005 removes every link.
  - the login page clears the link from the address bar and the tab's history entry, but the
    browser's global history keeps it until it is used or expires (PR 5, P3): finish or abandon
    a login before you leave a shared computer.
- **DevTools shows bearer credentials:** the widget's session token (in the
  `POST /v1/widget/sessions` response, the `Authorization` request headers and `sessionStorage`)
  and the staff cookie (Application tab). No screenshot or copy of response bodies, request
  headers or storage into a chat, the note or an issue.
- **Disk** (8.3 GiB free after the 2026-11-30 clean-up, 7.2 GiB later that day; 24 GiB on
  2026-12-01, `df -h /System/Volumes/Data` after maya's site build was removed): `make up`
  rebuilds the API image and the Docker build cache was cleared, so this build starts cold.
  Check `df -h /System/Volumes/Data` before step 1 and after it.

## Order of work
```
Needs first:  main pulled (PR 5 #94 and m8/staff-unscreened #92 are merged)
Now:          1 local smoke ──→ 2 manual accessibility pass (same stack, before 1h's downgrade)
In parallel:  3 bundle sizes (sofia) · 4 CI green (on this PR) · 6 explain-backs
Then:         5 the note (after 1–4) → 7 the web e2e decision → 6's quiz and study PDF
```
Step 2 uses the stack step 1 starts, so do it before step 1h takes the database back to 0005 (or
run `make up` again for it and repeat 1h afterwards).

## 1. Local smoke (PR 6 item 1; "Real stack, locally")
What it shows: for each sample business, a session, a message that hands off, "Talk to a person"
on the same row (S17), the item in that business's queue and not in the other's, claim, resolve;
one extraction decision on a fixture document from `apps/api/tests/`. **What it cannot show:**
an answer, a confirmation card or a staff reply on the real stack (both businesses are health
types and M7's H1 is a stub, so every message hands off as an urgent `guard_error`), and a
**label**: the label is refused on system rows and on button rows (PR 3, migration 0010), and
`guard_error` is a system reason, so resolve takes none here. Labels are proven by PR 3's
integration tests and PR 5's fixtures. (The plan's "How we will know" says "resolve with a
label"; shesha recorded that as a dated deviation, decision 1 at the end of this file.)

### 1a. Preconditions
```bash
cd ~/Developer/vectapilot
git switch main && git pull              # at ae4e243 (#94) or later
git log --oneline -1                     # record this commit
docker info >/dev/null && echo docker-ok # "Cannot connect" → docker desktop stop --force; docker desktop start
df -h /System/Volumes/Data
cd apps/api && uv run alembic current    # expect 0005; anything else: ask diego first
```
- **Signal:** Docker answers; `alembic current` prints `0005`.
- **Record:** the commit, the date, free disk before.

### 1b. Build the UI, start the stack
```bash
cd ~/Developer/vectapilot/apps/web && npm run build:ui      # writes out-ui/ (git-ignored)
du -sh out-ui
cd ~/Developer/vectapilot && make up                         # build, migrate to head, API healthy
make ps                                                      # migrate exited 0; api, postgres, redis healthy
curl -s http://localhost:8000/readyz; echo
cd apps/api && uv run alembic current                        # expect 0011 (head)
```
Build the UI **before** `make up`: Docker creates a missing `out-ui/` as an empty folder and then
no page is served. After any later rebuild of the UI run
`docker compose -f infra/compose.yaml restart api` (a restart, not a reset).
Since M10 PR 7 the API refuses to start on a database behind its migration head (the startup
schema check), so once the database is back at 0005 (step 1h, or any integration run) a bare
`docker compose -f infra/compose.yaml restart api` does not serve: run `make up`, which
migrates first.

- **Signal:** `/readyz` answers `"status": "ready"`; `alembic current` is `0011 (head)`.
- **Check the page headers** (S9, D12 (b); `ui/pages.py`). Use `localhost`, never `127.0.0.1`:
  `VECTAPILOT_PUBLIC_ORIGIN` is `http://localhost:8000`, session creation compares the request's
  `Origin` with it, and the widget page's `connect-src` names it.
  ```bash
  curl -sI http://localhost:8000/widget/sunrise-clinic | grep -iE '^(HTTP|content-security|x-content|referrer|cache-control)'
  curl -sI http://localhost:8000/staff/ | grep -iE '^(HTTP|content-security|x-frame|cross-origin-opener|cache-control)'
  curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/widget/no-such-business   # 404
  ```
  Expected: the widget page 200 with `connect-src http://localhost:8000/v1/widget/` and
  `frame-ancestors https://www.sunrise-clinic.example`, `nosniff`, `no-referrer`,
  `Cache-Control: no-cache`; `/staff/` 200 with `frame-ancestors 'none'`,
  `X-Frame-Options: DENY`, `Cross-Origin-Opener-Policy: same-origin`; the unknown business 404.

### 1c. The widget, for each business (browser B, a private window)
Open `http://localhost:8000/widget/sunrise-clinic` (then `http://localhost:8000/widget/paws-and-co`)
top level in a **private window of the browser you will not use for staff**. Alternative: the
demo host frames the widget from the business's allowed origin in Playwright's own Chromium and
sends its requests to the real stack (`apps/web/README.md`; needs Playwright's Chromium on disk):
```bash
cd ~/Developer/vectapilot/apps/web && npm run demo:host -- --business sunrise-clinic --stack
```
For each business:
1. **Greeting.** Expected: the greeting, the AI disclosure ("You are chatting with an AI
   assistant, not a person."), "This chat is not for emergencies.", "Talk to a person". No
   session yet: DevTools → Network shows only `GET /v1/widget/<id>/config` (S14: lazy creation).
2. **A message**, for example `What are your opening hours? My e-mail is test.customer@example.com`.
   Expected: `POST /v1/widget/sessions` 201, then `POST /v1/widget/messages` 200; the widget shows
   **"Safety information"** with the business's guidance verbatim (from
   `data/safety/businesses/<id>.json`, ending "Do not wait for a reply in the chat."), then the
   contact fallback lines. No "a person will reply", no ETA, and no polling afterwards (D11, S8:
   no further `GET /v1/widget/handoffs/...` requests in Network). Today this is an urgent
   `guard_error` (M7's H1 is a stub); after M7's H1 it becomes `safety_floor_off` (router off).
3. **"Talk to a person".** Expected: `POST /v1/widget/handoffs` returns the same hand-off id as
   the message's (S17: idempotent per session); still no follow-up text and no polling.
4. Leave the window open (step 1e uses it once more).

- **Record:** per business: greeting seen, guidance first and verbatim, contact fallback, no
  follow-up, no polling, the press returned the same id (yes/no each). Never copy the guidance
  or the message into the note: say "verbatim, as the safety file".

### 1d. The rows, by metadata only (optional cross-check)
```bash
cd ~/Developer/vectapilot
docker compose -f infra/compose.yaml exec postgres psql -U vectapilot -d vectapilot -c \
  "SELECT business_id, status, priority, reason, origin, count, pressed_at IS NOT NULL AS pressed
     FROM handoffs ORDER BY business_id;"
docker compose -f infra/compose.yaml exec postgres psql -U vectapilot -d vectapilot -c \
  "SELECT business_id, count(*) AS turns FROM widget_turns GROUP BY business_id ORDER BY 1;"
```
This runs as `vectapilot`, the bootstrap superuser that owns the tables, so RLS does not apply:
the result is a row count, never an RLS check (the canary suite is that). Metadata columns only:
never select `message_masked`, `guidance_shown` or `reply` into a terminal you might paste from.
- **Expected:** one row per business: `open`, `urgent`, `guard_error`, origin `turn`, `count` 1
  (the press does not count, S17), `pressed` true; one turn row per business.

### 1e. The staff dashboard, for each business (browser A, a normal window)
Create one synthetic reviewer per business, then issue a link only when you are about to open
it (15 minutes, single use):
```bash
cd ~/Developer/vectapilot/apps/api
export VECTAPILOT_ENVIRONMENT=local VECTAPILOT_PUBLIC_ORIGIN=http://localhost:8000
uv run python -m vectapilot_api.staff add --business sunrise-clinic --name "Reviewer Sunrise" --role reviewer
uv run python -m vectapilot_api.staff add --business paws-and-co   --name "Reviewer Paws"    --role reviewer
# each prints "staff add: <business>: <staff id> (reviewer); ..." — keep the two ids
uv run python -m vectapilot_api.staff issue-link --business sunrise-clinic --staff <sunrise staff id>
```
The CLI runs as the owner, with `VECTAPILOT_MIGRATION_DATABASE_URL` from `apps/api/.env` (as
Alembic). It refuses outside local, test and ci, and refuses `issue-link` without
`VECTAPILOT_PUBLIC_ORIGIN`.

1. **Log in.** Paste the printed `http://localhost:8000/staff/login#b=...&t=...` into browser
   A's address bar (Rules: run `issue-link` where no agent can read it, don't Cmd-click).
   Expected: the page clears the fragment from the address bar, logs in and replaces itself with
   `/staff/`. If the dashboard shows you as logged out (a 401 on `/v1/staff/me` in Network), the
   browser dropped the `__Host-vp_staff` cookie on plain http: use the other browser first.
   Record which browser kept it: PR 1's rule-7 check by hand, on `localhost` only (Safari and
   Chromium). `127.0.0.1` is not tested: `VECTAPILOT_PUBLIC_ORIGIN` is `http://localhost:8000`,
   so staff requests from `127.0.0.1` fail the Origin check with a 403, and `issue-link` prints
   only `localhost`; record "127.0.0.1 not tested: the origin is localhost".

   **Cookie fallback, only if neither browser keeps the cookie** (its own override file, never
   combined with step 1f's guards-off override):
   ```bash
   cd ~/Developer/vectapilot
   COOKIE_OVERRIDE="$(mktemp -d)/api-cookie-override.yaml"
   printf 'services:\n  api:\n    environment:\n      VECTAPILOT_COOKIE_INSECURE_DEV: "true"\n' > "$COOKIE_OVERRIDE"
   docker compose -f infra/compose.yaml -f "$COOKIE_OVERRIDE" up --detach --no-deps --no-build --wait api
   # ... issue a fresh link, finish 1e (and 1f's dashboard part) ...
   # Restore before step 1f's override or anything else, and check:
   docker compose -f infra/compose.yaml up --detach --no-deps --no-build --wait api
   docker compose -f infra/compose.yaml exec api printenv VECTAPILOT_COOKIE_INSECURE_DEV || echo "unset (off)"
   rm -r "$(dirname "$COOKIE_OVERRIDE")"
   ```
   With the fallback the cookie is `vp_staff` (local only, refused outside local and test), so
   `__Host-` was **not** tested on this stack: record in 1g whether the fallback was used. The
   restored API reads `__Host-vp_staff` again, so the `vp_staff` cookie no longer logs you in:
   issue a fresh link if you need the dashboard afterwards. The scope of this check is decision
   4 at the end of this file (`localhost` only).
2. **The queue holds only this business's item.** Expected: exactly one item (both businesses
   have one now), "Urgent", the reading "Safety check could not run: treat as a possible
   emergency" (PR 3: an urgent `guard_error` is never plain "system"), "1 hand-off in this
   item"; the title "(1 urgent, 0 unscreened) Staff dashboard" and the counts line "1 urgent not
   resolved, 0 unscreened not resolved." (#92: an urgent item is counted as urgent only): fixed
   words and counts, never message text (S18). Every status and `system` filter setting still
   shows it (the filter note says so).
3. **Detail.** Expected: the masked message (`[EMAIL]` where the address was: one smoke
   observation of S11 at rest on the real stack, never a PII count; the count is the parity
   gate's line in step 4), the guidance shown, the trace id (copyable), no pending actions.
4. **Claim, then resolve.** Expected: claim → claimed by you; resolve offers **no label** (a
   system row; the page says "No label: ...") and **no reply box** (urgent: the widget never
   polls it, D11; "No reply: ...") → resolved; the default queue ("Open and claimed") is empty
   and the title is plain "Staff dashboard" again. The widget in browser B changes nothing (it
   does not poll an urgent hand-off).
5. **Log out.** Then repeat 1–4 for `paws-and-co` with its own link.

- **Optional, the disabled-member path** (S5): `uv run python -m vectapilot_api.staff disable
  --business paws-and-co --staff <paws staff id>` while logged in as that member; the next
  dashboard request is the one 401 and the page shows its session-expired state.
- **Record:** per business: own item only (yes/no), the urgent reading, `[EMAIL]` masked, claim
  and resolve worked, no label or reply offered; which browser kept the cookie.

### 1f. One extraction decision on a fixture document
The fixture documents are the extraction harness's test-only PDFs under
`apps/api/tests/extracteval/fixtures/dry-run/` (`fixtures.json`: "TEST-ONLY ... never the
dataset"). **Never** use a file from `evals/datasets/doc_extraction/`.

Today the guarded upload fails closed (M7's document screen needs H1): every guarded
`/v1/extractions` and admin `POST /v1/staff/extractions` upload is a 503
`document_scan_unavailable`, by design. To put one fixture into the review queue, recreate the
API for one request with `guard_routes = off` (allowed in local only; M6's route, byte for byte),
upload through the local header seam (D5 (a)), then restore. The override lives in a temporary
folder, never in the repository. shesha decided to open this window as written, with the fences
below (decision 2 at the end of this file; zara: acceptable locally, with these checks).

**While the window is open** `/v1/agent`, the admin upload and the widget run without guards:
send nothing from the widget (close browser B's widget window first) or any other route, and do
not start step 2, until step 4 below has printed its 503. A message sent in the window would be a
`guards_not_configured` hand-off instead of `guard_error`, and the record would describe the wrong
state. If the cookie fallback of 1e is in use, restore it first: never stack the two overrides.
```bash
cd ~/Developer/vectapilot
PDF=apps/api/tests/extracteval/fixtures/dry-run/tonly-referral-plain.pdf

# 1. With the guards on (today's state): expect 503 document_scan_unavailable, nothing stored.
curl -sS -o /dev/null -w '%{http_code}\n' -X POST \
  "http://localhost:8000/v1/extractions?kind=referral_letter" \
  -H "X-Business-Id: sunrise-clinic" -H "Content-Type: application/pdf" --data-binary @"$PDF"

# 2. Recreate only the api container with the guards off.
OVERRIDE="$(mktemp -d)/api-override.yaml"
printf 'services:\n  api:\n    environment:\n      VECTAPILOT_GUARD_ROUTES: "off"\n' > "$OVERRIDE"
docker compose -f infra/compose.yaml -f "$OVERRIDE" config | grep GUARD_ROUTES   # shows "off"
docker compose -f infra/compose.yaml -f "$OVERRIDE" up --detach --no-deps --no-build --wait api

# 3. Upload once: expect 201 and every field in review (M6's H1 is a stub: internal_error).
curl -sS -X POST "http://localhost:8000/v1/extractions?kind=referral_letter" \
  -H "X-Business-Id: sunrise-clinic" -H "Content-Type: application/pdf" --data-binary @"$PDF" \
  | python3 -c 'import json,sys; r=json.load(sys.stdin); print(r["status"], r["failure"], len(r["fields"]), "fields:", sorted({f["status"] for f in r["fields"]}))'

# 4. Restore the stack as compose defines it (guards on), check, and close the window.
docker compose -f infra/compose.yaml up --detach --no-deps --no-build --wait api
docker compose -f infra/compose.yaml exec api printenv VECTAPILOT_GUARD_ROUTES || echo "unset (on)"
#    The signal that the guards are back is behaviour, not the environment: repeat request 1.
curl -sS -o /dev/null -w '%{http_code}\n' -X POST \
  "http://localhost:8000/v1/extractions?kind=referral_letter" \
  -H "X-Business-Id: sunrise-clinic" -H "Content-Type: application/pdf" --data-binary @"$PDF"
#    expect 503 (document_scan_unavailable) again; only then is the window closed
rm -r "$(dirname "$OVERRIDE")"
```
Then, in browser A, log in as the sunrise-clinic reviewer (a fresh `issue-link`) and open
**Extraction review**:
1. Expected: one extraction needing review, a standing notice that the document is not stored;
   its detail shows every field with its status, level and reasons (values and spans as text).
2. Make **one decision** (confirm, correct or reject one field). Optionally try a correction with
   a line break (the page refuses it before sending: "one line of plain text only") or the stored
   value itself (the API's `correction_unchanged`, read as "the stored value: confirm the field
   instead"); each error is named in text beside its field.
3. Expected: the field shows its current decision and its count of decisions.

- **Optional, the export** (PR 3, cut 5): it writes the decision as an eval candidate into the
  git-ignored `evals/reports/tmp/staff-candidates/` and prints counts only:
  ```bash
  cd ~/Developer/vectapilot/apps/api
  VECTAPILOT_ENVIRONMENT=local uv run python -m vectapilot_api.staff export-candidates --business sunrise-clinic
  ```
  Expected: 0 hand-off label lines (system rows carry no label), the decision line(s) you made,
  the `doc_extraction` documents hashed and extractions left out as counts. To leave out
  extractions of dataset documents, the command reads every file in
  `evals/datasets/doc_extraction/*/documents/` **only to hash it** (SHA-256, never printed or
  kept; `staff/export.py`, `dataset_hashes`), prints counts only, and refuses if that folder is
  missing. Its output file holds the fixture's values and your decision: delete it afterwards
  (`rm` the path it prints, from the repository root).
- **Record:** the 503 with the guards on, the 201 with them off, the restore checked by the second
  503, the window opened and closed (times), the decision stored and shown; the export's printed
  counts if run.

### 1g. Record the smoke

| Item | sunrise-clinic | paws-and-co |
|---|---|---|
| Date, commit, browser A and B with versions | | |
| Widget: greeting, AI disclosure, lazy session | | |
| Message: urgent hand-off, guidance first and verbatim, contact fallback, no follow-up, no polling | | |
| "Talk to a person": same hand-off id | | |
| Queue: own item only, urgent reading, title and announcement without text | | |
| Detail: `[EMAIL]` masked, guidance shown, trace id | | |
| Claim, resolve (no label, no reply offered) | | |
| Cookie kept on `http://localhost:8000` (which browsers; cookie fallback used: yes/no, and if yes "`__Host-` not tested"; "127.0.0.1 not tested: the origin is localhost") | | |
| Guards-off window (1f): opened and closed (times), nothing sent from the widget in it, second 503 seen | | n/a |
| Extraction: 503 guarded, 201 unguarded, guards restored, one decision shown | | n/a |
| Anything unexpected (ids, never text) | | |

### 1h. Back to 0005
Do step 2 first if it uses this stack. Then:
```bash
cd ~/Developer/vectapilot
docker compose -f infra/compose.yaml stop api          # nothing may use the M8 tables while they go
cd apps/api && uv run alembic downgrade 0005           # as the owner (apps/api/.env), S12's downgrades
uv run alembic current                                  # expect 0005
cd ~/Developer/vectapilot && make down                  # keeps the volume; no --volumes, no prune
df -h /System/Volumes/Data
```
Optional disk: `rm -rf apps/web/out-ui` (rebuilt by the next `npm run build:ui`; Docker then
mounts an empty folder until you rebuild).
- **Signal:** `alembic current` prints `0005`. The next `make up` migrates to head again.
- **Record:** the downgrade's date and free disk after.

## 2. Manual accessibility pass, per UI (PR 6 item 2; S15)
WCAG 2.2 AA on both UIs, including 2.4.11, 2.5.7, 2.5.8, 3.2.6 and 3.3.8. The `web e2e` job is
the automated floor (axe per state, keyboard, reduced motion); this pass is what it cannot do,
and neither is a conformance claim. Use the stack of step 1 (before 1h). On the real stack the
widget reaches the greeting, the urgent hand-off, "Talk to a person", End chat and, with
`docker compose -f infra/compose.yaml stop api` for a moment, the network-error state (guidance
first, the typed message kept, S16); start the API again afterwards. Hindi and Telugu chrome:
`?lang=hi` on sunrise-clinic, `?lang=te` on paws-and-co (safety strings stay English with
`lang="en"`, D9). The dashboard reaches login, queue, detail, claim, resolve, extraction review
with a decision and a correction error, log out and (with `disable`) the expired session; with
the API stopped for a moment, the queue that cannot be refreshed (PR 5, Z1: the title "(queue not
refreshed) Staff dashboard" and one alert outside the sections; the first good read clears it).
The dashboard is English only (PR 5); it has no admin upload page (cut 3).

**What to check in each mode:**
- **Keyboard only** (2.1.1, 2.1.2, 2.4.3, 2.4.7, 2.4.11): every control reachable with Tab and
  usable with Enter or Space; no trap; a visible focus ring at every stop, never hidden under a
  sticky header or the composer; focus moves sensibly after send, a hand-off, claim, resolve and
  closing a detail.
- **VoiceOver, macOS Safari** (Cmd+F5): the AI disclosure is read; the transcript is a log; the
  guidance is announced as an alert and in English in a Hindi or Telugu UI (3.1.2); buttons and
  fields have names; the dashboard's urgent announcement says priority and count only; headings
  navigate (VO+Cmd+H); a correction error is read with its field.
- **iPhone width with VoiceOver**: Safari → Develop → Enter Responsive Design Mode, an iPhone
  preset, VoiceOver on. Targets at least 24 × 24 CSS px or spaced (2.5.8); nothing needs dragging
  (2.5.7); "Talk to a person" and the contact lines in the same place in every state (3.2.6).
  This is not iOS VoiceOver with touch: a real iPhone cannot reach the stack (ports bind
  127.0.0.1). It counts as the plan's iPhone-width pass; a real-device pass stays under "Not
  measured" until M10 (decision 3 at the end of this file).
- **200 % zoom** (1.4.4): browser zoom 200 % in a 1280 px window; no text or control lost or
  overlapping.
- **320 px reflow** (1.4.10): 1280 px window at 400 %, or responsive mode at 320 px; no horizontal
  scrolling, nothing clipped, the composer and the queue still usable.
- **Reduced motion**: System Settings → Accessibility → Display → Reduce motion on: no
  animation but what the plan allows; the guidance never animates, with the setting on or off
  (S15).
- **Login** (3.3.8): nothing to type or remember; the link is the whole step.

**Record** (versions: `sw_vers -productVersion`; Safari → About Safari; Chrome →
`chrome://version`; VoiceOver is the macOS version's):

| UI | Mode | Date | Browser + version | macOS | Result (pass, or issues) | Issue links / notes |
|---|---|---|---|---|---|---|
| Widget | Keyboard only | | | | | |
| Widget | VoiceOver, Safari | | | | | |
| Widget | iPhone width, VoiceOver | | | | | |
| Widget | 200 % zoom | | | | | |
| Widget | 320 px reflow | | | | | |
| Widget | Reduced motion | | | | | |
| Staff dashboard | Keyboard only | | | | | |
| Staff dashboard | VoiceOver, Safari | | | | | |
| Staff dashboard | iPhone width, VoiceOver | | | | | |
| Staff dashboard | 200 % zoom | | | | | |
| Staff dashboard | 320 px reflow | | | | | |
| Staff dashboard | Reduced motion | | | | | |

An issue found here is a sofia fix in its own small PR before the note says "pass"; record what
was fixed and in which PR. **Help:** sofia-frontend.

## 3. Bundle sizes (PR 6 item 3; sofia; measured 2026-11-30, close-out base measured 2026-12-01, in the note)
The one M8 measurement besides test and gate counts. Method: PR 4's method
(`scripts/measure-js.mjs`, `npm run measure:js`) for M0's measure, initial JS gzipped (every
external `<script src>` of the exported HTML, each file once, gzipped by Node's zlib at its
default level, summed). It is not "M0's method": M0 recorded none, and its 182.7 KB is not
comparable (the note's Deviations; the plan's wording was amended to match, decision 7 at the
end of this file).
Pages: the team-site home page (`npm run build`, `out/index.html`) and the widget page
(`npm run build:ui`, `out-ui/widget.html`). Cells: **before PR 4 = `main` at eee2223** (the first parent of PR 4's
merge; 763424e gives the same team-site figure, 222,317 B) and **after PR 4 = 21c2187** (PR 4's
merge), each with commit, `next` version, Node version and build command. PR 4's own
measurement was taken before PR 2's final API (the plan's PR 4, step 4b), so it was measured
again. Optional: a separately labelled column "at the close-out base (after PR 5)" with its
commit, because PR 5 adds the staff pages to the same `out-ui` build and can change the widget's
shared chunks; never written into the "after PR 4" cell. The staff pages themselves are not
measured: the plan's "Measured in M8, and only this" names only these two pages (decision 5 at
the end of this file). Re-run with `node scripts/bundle-at-commit.mjs <commit>`; if it is
interrupted, `git worktree remove --force <its dir>` and `git worktree prune`.
- **shesha:** read the table, check each line names its commit and command.

## 4. CI green (PR 6 item 4)
On this PR's last CI run, and again on `main` after the merge:
```bash
gh pr checks <this PR's number>
gh run list --workflow ci.yml --branch m8/close-out --limit 1
gh run view <run id> --log | grep -E '(canary|redteam|parity) gate:' | head -60
```
(The red-team gate prints `redteam gate: ...`, `scripts/redteam_gate.py`; the step itself is
named "Red-team gate".)
- **Signal:** `api (lint, types, tests)` green, including its steps "Canary gate", "Red-team
  gate" and "Parity gate"; `mcp (lint, types, tests)`; `api image (docker build)`;
  `web (lint, build)`; `web e2e`.
- **Record into the note:** from that run's log (codes and counts only, never case text): every
  `parity gate:` line whole (the suite's fingerprint; per run "k of K identical, j excluded" with
  ids and reasons, the outcome distribution, "reached the frozen expectation k of K" with the
  listed misses; the PII-at-rest line word for word, including "(in memory: $0 stand-in counts,
  not a Postgres row)"); the `canary gate:` line whole (it includes "k xfailed on pending
  [HAND-WRITE] stubs (...)" when there are any); the `redteam gate:` line; the test counts
  (pytest's summary line per job, `web e2e`'s Playwright summary, `test:unit`'s). Each with the
  run id and commit.
- **Earlier milestones untouched (S13; the plan's "How we will know"):** one fenced-path diff per
  M8 merge, because M7's #86 and #87 landed between M8's merges and a single diff over the range
  would be wrong. maya checked #85, #88, #89, #90 and #91 on 2026-11-30, and #92 (cd3ea1a) and
  #94 (ae4e243) on 2026-12-01 (all empty, in the note); run it for this PR's merge:
  ```bash
  cd ~/Developer/vectapilot
  P=apps/api/src/vectapilot_api
  git diff --stat <merge>^1 <merge> -- $P/gateway $P/answer $P/kb $P/retrieval $P/agent/loop.py \
    $P/intents $P/extraction/routing.py $P/guards/match.py data/safety/types evals/datasets/redteam
  ```
  Signal: no output. Also record that `tests/answer/test_answer_goldens.py` (`/v1/answer`'s
  golden test, inside the `api` job) passed unchanged, and `make mcp-check` (the `mcp` job).

## 5. The note (PR 6 item 5)
`docs/notes/m8-what-i-measured.md` (skeleton prepared). Fill the slots from steps 1–4 only. The
conclusions and "what I would change" are yours. sofia's bundle and `web e2e` measurements of
2026-11-30 are already merged into it (the e8e18b3 bundle row reproduced by noah); sofia filled
the close-out-base column (at ae4e243) and the e2e runs since #91 on 2026-12-01; "What was built" and
the S13 rows for #92 and #94 are filled (maya, 2026-12-01), PR 6's S13 row after its merge.

## 6. Explain-backs, the M8 study PDF, the quiz (PR 6 item 6)
Explain without notes, then check against the source:
- **S3 tokens:** why `<business_id>.<secret>` and only the SHA-256 stored; why a prefix edited to
  another business is "simply not found" with no `SECURITY DEFINER` or `BYPASSRLS`
  (`auth/tokens.py`, `auth/store.py`).
- **S5 staff access:** `__Host-`, `HttpOnly`, `SameSite=Strict`; the Origin check as the CSRF
  control on bodiless requests; why login itself needs CSRF protection; the atomic link use and
  its race test (`auth/cookies.py`, `auth/dependencies.py`).
- **S14:** why an emergency on an existing session needs no Redis; why sessions are created
  lazily; what the widget shows when creation fails closed.
- **S16:** why guidance appears in every non-success state, and why there are two headings.
- **S17:** one open hand-off per session; the rank (priority, then reason class); why a press is
  not another hand-off; `seen_count` on resolve.
- **D2 and D12:** what same-origin buys (no CORS, a first-party cookie, `frame-ancestors`) and
  what it costs (one script injection in the widget page could read the queue); what narrows it
  (`connect-src`, COOP, the browser rule above) and why separate origins are an M10 requirement.
- **#91's CI fix:** why a `pg_stat_activity` poll inside one transaction never saw the second
  waiter (`tests/actions/db.py`, `test_race_helpers.py`).
- **Study PDF:** maya prepares the M8 questions-and-answers PDF on request (as for earlier
  segments); the quiz follows it.

## 7. Decide: is `web e2e` a required check? (Done-when; rule 1, a settings change only you make)
Evidence: the job's runs and flakes across M8's PRs (#90, #91, #92, #94, this PR) and on
`main`; the counts are in the note (sofia: up to e8e18b3 on 2026-11-30, 0 failed of 8
executions, Wilson 95 % 0–32.4 %, staff specs 0 runs; extended 2026-12-01 (listed 07:07 UTC): 0
failed of 13 executions, Wilson 95 % 0–22.8 %, 1 cancelled outside n; staff specs 2 executions
(148 tests), 0 failed; only this PR's runs and its `main` merge remain). Playwright runs with
`retries: 0`, so a flake shows as a failed attempt that passed when the same code tree ran again
(a re-run, or a PR's last run and its `main` merge). `gh run view` shows
only a run's latest attempt, which hides an attempt-1 failure rescued by "Re-run failed jobs", so
list every attempt (read-only `gh`, the window from 2026-11-24):
```bash
# 1. The CI runs in the window (newest attempt number per run).
gh run list --repo SheshasaiGoud/vectapilot --workflow ci.yml --created ">=2026-11-24" --limit 200 \
  --json databaseId,headBranch,headSha,attempt,conclusion,createdAt \
  --jq '.[] | select(.headBranch | startswith("m8/") or . == "main")
        | [.databaseId, .headBranch, .headSha[0:7], .attempt, .conclusion] | @tsv'
# 2. The web e2e job of every attempt n = 1..attempt of each run.
gh api "repos/SheshasaiGoud/vectapilot/actions/runs/<run id>/attempts/<n>/jobs?per_page=100" \
  --jq '.jobs[] | select(.name == "web e2e") | [.id, .conclusion, .started_at, .completed_at] | @tsv'
# 3. Playwright's summary line of one job (the log has terminal colours; written to a file).
gh api --allow-escape-sequences repos/SheshasaiGoud/vectapilot/actions/jobs/<job id>/logs > /tmp/e2e.log
grep -E "Running [0-9]+ tests| [0-9]+ (passed|failed|skipped|flaky|interrupted|did not run)" /tmp/e2e.log
# 4. The staff specs' tests per file (the list reporter's per-test lines), as the note counts them.
grep -oE '› e2e/staff-[a-z-]+\.spec\.ts' /tmp/e2e.log | sort | uniq -c; rm /tmp/e2e.log
# 5. Which runs tested the same code (a PR's last run and its `main` merge share a tree).
git rev-parse <commit>^{tree}
```
Counting rules: a job whose start and end times equal an earlier attempt's was carried over, not
re-run, and counts once; a cancelled job (CI's `concurrency: cancel-in-progress` can cancel one
mid-run) is reported apart and outside n; the staff specs' executions (PR 5, #94, onwards) are counted
separately. Check the output against the Actions page once (rule 7). For each failure, read its
log and class it: a real defect, an infrastructure failure (download, runner) or a flake. Report
as "x failed of n executions (Wilson 95 %), tests per run, cancelled apart; staff specs: m runs".

**Options** (maya's proposal, labelled as one):
- (a) **Make it required now** if every failure has a known cause and none is an unexplained
  flake: GitHub → Settings → Branches → the `main` rule → "Require status checks" → add
  `web e2e` (the job's exact name). The job has no path filter, so it runs on every PR and a
  required check never waits for a run that does not come. Then a small PR updates `ci.yml`'s
  header comment and CLAUDE.md's "How changes land".
- (b) **Keep it optional until M10**, if any flake is unexplained; record the counts and revisit
  at M10's CI work.

**Recommendation: (a) if the counts are clean**, because the widget's safety behaviour (guidance
first, no follow-up on urgent) and the accessibility floor are otherwise unguarded on every PR
that touches `apps/web`. "Clean" has a minimum (decision 6 at the end of this file; the
decision itself stays yours, at close-out): the count includes PR 5's (#94), `m8/staff-unscreened`'s
(#92) and this PR's runs and their `main` merges, so the staff specs have run at least on those
commits, with no failure of unknown cause; the staff specs' executions are reported separately.
The 0 of 8 up to e8e18b3 alone (staff specs never run; only 2 places where the same code tree
ran again, a PR's last run and its `main` merge, and no re-run) cannot show a flake rate. Record the
decision, its date and the counts in the plan's "Decided" section and in the note.

## Done when
"How we will know M8 worked" holds, ADR 0019 is accepted and
built, the site shows M8 as "Code done" with its pending note (it does once `currentMilestone`
moves past M8), the note is complete, and step 7 is decided. The real-stack line's "resolve with
a label" cannot hold on the real stack as written (step 1): it is covered by the dated deviation
"Labels on the real stack" in the plan's Deviations (decision 1), so the note reports labels as
proven by PR 3's tests and PR 5's fixtures only, never as held on the real stack.

## Decided 2026-11-30 (shesha)
The runbook's questions 1–8, each answered as maya recommended (also in the plan's PR 6 section,
"Decided 2026-11-30 (close-out prep)").
1. **"Resolve with a label" on the real stack: (a), a dated deviation.** Every real hand-off is a
   system or button row and migration 0010 refuses a label there, so labels are proven by PR 3's
   integration tests and PR 5's fixtures only, until an H1 makes decision rows possible.
   Recorded in the plan's Deviations ("Labels on the real stack"); "How we will know" and "Done
   when" point to it.
2. **Step 1f's guards-off window: (a), done as written**, with its fences (nothing sent in the
   window, the second 503 as the restore signal, the temporary folder removed, opened and closed
   recorded).
3. **The iPhone-width VoiceOver pass: (a).** Responsive mode with macOS VoiceOver counts as the
   plan's iPhone-width pass; iOS VoiceOver on a real device stays under "Not measured" until M10.
4. **PR 1's cookie check by hand: (a).** `localhost` only, Safari and Chromium, the fallback used
   only if both drop `__Host-vp_staff`, and "127.0.0.1 not tested: the origin is localhost"
   recorded.
5. **The staff pages' bundle size: (a), not measured in M8** (the note lists it under "Not
   measured"; it has no target and no before).
6. **"Clean" counts for step 7: (a).** The count includes PR 5's, `m8/staff-unscreened`'s and this
   PR's runs and their `main` merges, with no failure of unknown cause and the staff specs'
   executions reported separately; shesha decides at close-out.
7. **The bundle method's wording: (b).** The plan's "Measured in M8" line and PR 6 item 3 now say
   "PR 4's method (`apps/web/scripts/measure-js.mjs`)", with a dated note that M0 recorded no
   method.
8. **The npx download in sofia's run: (a), left as is** (the cache is outside the repository, and
   nothing ran since); the rule is restated under "Rules for every step": agents run only
   the project's own scripts, no `npx` of anything not in `package.json`.

Site (maya's earlier question): `currentMilestone` stays M8 (it moves in M9's planning PR, as
CLAUDE.md says); `diego-backend` joins M8's owners in `apps/web/src/data/roadmap.ts`.
