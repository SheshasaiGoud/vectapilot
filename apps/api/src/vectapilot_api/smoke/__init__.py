"""The deploy smoke (M10 PR 15; ADR 0021, the plan's PR 15): a $0, black-box check over HTTP of one
deployed stack's two origins, run by PR 14's `verify` job after cutover.

`python -m vectapilot_api.smoke run ...` (`cli.py`). What it checks and why: `checks.py`; what it
refuses: `target.py`. It makes no model call, opens no database or Redis connection, reads no
`.env` and no platform secret: it talks to the two origins it is given, and reads one committed
file (the platform's red-flag term, `checks.red_flag_message`).
"""
