"""Staff access (M8; ADR 0019 decision 3, D4 (a)).

- `router`: `POST /v1/staff/login`, `POST /v1/staff/logout` and `GET /v1/staff/me` (PR 1), and
  `ROUTE_ROLES`, every staff route's role.
- `queue`: the hand-off queue's routes (PR 3a): list, detail, claim, resolve.
- `handoffs`: their statements on migration 0009's `handoffs` (the one system set, the urgent
  readings, the label and reply rules, keyset paging).
- `actions`: the read-only actions view of a hand-off's session (no token hash, no arguments).
- `models`: the queue's request and response bodies.
- `review`: extraction review's routes (PR 3b): list, detail, per-field decisions, and the admin
  upload; `extractions`: their statements on migration 0011's `extraction_reviews`.
- `export`: the eval-candidate export (labels and review decisions, synthetic businesses only);
  `purge`: the owner's purge of expired hand-offs' text (S11).
- `owner`: the owner role's statements on `staff_users` and `staff_login_links` (migration 0008).
- `cli`: `python -m vectapilot_api.staff add|issue-link|disable|export-candidates|purge-handoffs`
  (owner role; local, test and ci).
"""
