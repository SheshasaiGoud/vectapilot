"""`python -m vectapilot_api.smoke run` (M10 PR 15): the deploy smoke, which PR 14's `verify` job
runs after cutover.

    uv run python -m vectapilot_api.smoke run --environment staging \\
        --widget-origin https://<widget app host> --staff-origin https://<staff app host> \\
        --business <id> --business <id> [--summary "$GITHUB_STEP_SUMMARY"]

Run inside `apps/api/`, from a checkout of the deployed commit. It reads committed files from HEAD
only: the platform's red-flag term and, on a deployed environment, `deploy/env/<environment>.env`,
whose `VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE` and `..._BUSINESS_PER_MINUTE` are the client
window it probes (zara S2: the file PR 14 renders the spec from). `--session-client-limit N` and
`--session-business-limit M` are then an assertion (a mismatch is refused); on local, test and ci
they are required. What it checks: `checks.py`; what it refuses: `target.py`.

**Exit codes** (as PR 4's release check): 0 passed · 1 failed (every check printed, PR 14 rolls
back) · 2 refused or cannot run (bad arguments, a refused target, a live or paid flag, a provider
key in the environment, on a deployed environment a template without the database CA pin (ledger
N11) or a TLS variable that could fake a green smoke (`SSL_CERT_FILE`, `SSL_CERT_DIR`,
`OPENSSL_CONF`; ledger N12, `target.tls_env_problem`), the term file unreadable, the
`--summary` file, any unexpected error: its type name only). Nothing is printed before every
check and the `--summary` write have finished, so a printed verdict is a finished one; the last
line of stdout is the verdict:
`deploy smoke: passed (<environment>)` or `deploy smoke: FAILED (<n> checks)`, or a
`deploy smoke: refused: ...` / `deploy smoke: cannot run: ...` line for exit 2. Output: check
names, route templates, statuses, closed codes and business ids, never a token, a body, a header
value or the message.
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import httpx2

from vectapilot_api.deploy.envtemplate import committed_template
from vectapilot_api.llm_cli import GitError, read_git, read_head_file
from vectapilot_api.smoke.checks import (
    PLATFORM_TERMS,
    REQUEST_TIMEOUT_S,
    Smoke,
    Unreadable,
    red_flag_message,
    screen_pending,
)
from vectapilot_api.smoke.target import (
    ENVIRONMENTS,
    PAID_FLAGS,
    Refused,
    Templates,
    paid_flags,
    provider_keys,
    target,
    tls_env_problem,
)

PREFIX = "deploy smoke"


def head_terms() -> bytes | None:
    """`data/safety/platform.json` as committed in HEAD (`llm_cli.read_head_file`)."""
    try:
        root = read_git().root
    except (GitError, OSError):
        return None
    return read_head_file(root, PLATFORM_TERMS)


def smoke_client(transport: httpx2.BaseTransport | None) -> httpx2.Client:
    """The smoke's one HTTP client: no redirect followed, no proxy or CA variable read by httpx2
    itself (`trust_env=False`; on Linux truststore still reads OpenSSL's, hence ledger N12's
    refusal, `target.tls_env_problem`), and a timeout on every request. `transport` is the
    tests' seam (None: the network)."""
    return httpx2.Client(
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=REQUEST_TIMEOUT_S,
    )


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="python -m vectapilot_api.smoke", allow_abbrev=False)
    commands = top.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run", help="the deploy smoke against one stack's two origins", allow_abbrev=False
    )
    run.add_argument("--environment", choices=ENVIRONMENTS, required=True)
    run.add_argument("--widget-origin", required=True, help="https://<the widget app's host>")
    run.add_argument("--staff-origin", required=True, help="https://<the staff app's host>")
    run.add_argument(
        "--business",
        action="append",
        dest="businesses",
        required=True,
        help="a business the stack serves (at least two, each once)",
    )
    run.add_argument(
        "--session-client-limit",
        type=int,
        help="N: required on local, test and ci; elsewhere asserted against the template",
    )
    run.add_argument(
        "--session-business-limit",
        type=int,
        help="M (larger than N): required on local, test and ci; elsewhere asserted",
    )
    run.add_argument("--summary", type=Path, help="append the lines here ($GITHUB_STEP_SUMMARY)")
    return top


def main(
    argv: Sequence[str] | None = None,
    *,
    transport: httpx2.BaseTransport | None = None,
    environ: Mapping[str, str] | None = None,
    terms: Callable[[], bytes | None] = head_terms,
    templates: Templates = committed_template,
) -> int:
    """The command (module docstring). `transport`, `environ`, `terms` and `templates` are test
    seams: the in-process apps, the process environment, the term file's and the env template's
    bytes."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    flags = paid_flags(arguments)
    if flags:
        print(
            f"{PREFIX}: refused: {', '.join(flags)}: the smoke is $0 and takes no live or paid"
            f" flag ({', '.join(PAID_FLAGS)})"
        )
        return 2
    process = dict(os.environ if environ is None else environ)
    keys = provider_keys(process)
    if keys:
        print(
            f"{PREFIX}: refused: a provider key is in this process's environment"
            f" ({', '.join(keys)}): the smoke never needs one (unset it; names only, never a value)"
        )
        return 2
    try:
        args = parser().parse_args(arguments)
    except SystemExit as stop:  # argparse's own exit (2 for bad arguments, 0 for --help)
        return int(stop.code or 0)
    try:
        checked = target(
            environment=args.environment,
            widget_origin=args.widget_origin,
            staff_origin=args.staff_origin,
            businesses=args.businesses,
            client_limit=args.session_client_limit,
            business_limit=args.session_business_limit,
            templates=templates,
        )
        if problem := tls_env_problem(checked.environment, process):  # ledger N12
            raise Refused(problem)
        message = red_flag_message(terms)
    except Refused as refused:
        print(f"{PREFIX}: refused: {refused}")
        return 2
    except Unreadable as unreadable:
        print(f"{PREFIX}: cannot run: {unreadable}")
        return 2
    try:
        with smoke_client(transport) as client:
            report = Smoke(checked, client, message, pending=screen_pending(message)).run()
        lines = report.lines()
    except Exception as error:  # never exit 1 ("failed") for a crash; type only, never text
        print(f"{PREFIX}: cannot run: unexpected {type(error).__name__}")
        return 2
    if args.summary is not None:
        try:
            with args.summary.open("a", encoding="utf-8") as out:
                out.write("\n### Deploy smoke\n\n```\n" + "\n".join(lines) + "\n```\n")
        except OSError:
            print(f"{PREFIX}: cannot run: the --summary file could not be written")
            return 2
    for line in lines:  # only now: the verdict line follows every step that could fail
        print(line)
    return 1 if report.failed else 0
