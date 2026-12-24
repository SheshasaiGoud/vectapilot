"""Deploy-time checks (M10 PR 7; ADR 0021 D9 (a), D10 (a)).

- `schema`: the image's migration history and the API's startup schema check (the app role reads
  `alembic_version`, migration 0014).
- `textprobe`: the behavioural text-search probe's fixed strings and expected outputs, shared by
  the preflight and tests/kb/test_postgres_full_text.py.
- `catalog`: the business-table catalog query, shared by the preflight and the canary suite.
- `checks`: the preflight's decisions, on plain facts (no database).
- `preflight`, `cli`: `python -m vectapilot_api.deploy preflight`, the owner's read-only check of
  a target database before a release migrates it.
- `chain`, `settingsprobe`, `plan` (M10 PR 14a): `python -m vectapilot_api.deploy plan`
  (`make plan-deploy`), the deploy's repository-only dry run: HEAD's migration chain and R4
  lines read with `ast`, the env template, the API's startup rules in a clean child process, and
  the refusal table on fixtures. No network, credential or database.
- `facts`, `appspec` (M10 PR 14b): the platform facts file and the DigitalOcean app spec renderer
  (`python -m vectapilot_api.deploy spec`), whose committed golden `deploy plan` checks, with the
  spec's static checks; the settings probe then runs on the rendered service environments.
"""
