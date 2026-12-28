"""`python -m vectapilot_api.deploy preflight [--mode deploy|rollback] [--after-migrate]` (M10
PR 7; ADR 0021 D9 (a), D10 (a)) and `python -m vectapilot_api.deploy plan --environment
staging|production` (M10 PR 14a: the repository-only dry run, `plan.py`; no settings, database,
network or credential, so it reads neither `.env` nor any URL), and `python -m
vectapilot_api.deploy spec --environment staging|production [--write]` (M10 PR 14b: renders the
platform spec from the working tree's template and facts file, `appspec.py`; prints it, or with
`--write` replaces the committed golden `deploy/spec/<environment>.spec.json`; each static check
the rendering fails is printed to stderr as `deploy spec: warning: …` (zara's N7; `deploy plan`
refuses them); exit 0 rendered · 1 an input refused, every problem printed · 2 bad arguments).

The owner's read-only check of a target database, run by the release task before it migrates
(PR 14) and in D20's restore drill (PR 16). It reads both URLs as provisioning does
(`MigrationSettings`: the owner's, and the API's, which must log in as `vectapilot_app`), the
embedding settings and the corpus folder as the API does, and prints one line per finding and a
status line. What it checks, and why: `preflight.py` and `checks.py`.

- `--mode deploy` (the default): an upgrade runs next, so a database behind this image's head
  passes and one at a revision this image does not know fails. `--mode rollback` (R4): no
  upgrade runs, so the database must be at or ahead of this image's head.
- `--after-migrate`: the release task's second run, after `alembic upgrade head` and
  `vectapilot-db-provision`. A first deploy's pending checks are misses then, and the database
  must be at this image's head (deploy mode) and carry its marker.

**Refused** (exit 1, before any connection): no `VECTAPILOT_ENVIRONMENT` (no default: the owner's
credential is in reach), no owner URL, no API URL or one for another role or database, an
embedding model the catalog does not allow, an unreadable corpus manifest. A database error
prints its type and SQLSTATE only. Exit codes: 0 no miss · 1 a miss, refused or failed · 2
invalid arguments. Every line names checks, roles, tables, configs and revisions, never a URL.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final, NoReturn, TextIO, cast

from pydantic import Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from vectapilot_api.config import Environment, MigrationSettings, VectaPilotSettings
from vectapilot_api.db import InvalidBusinessId
from vectapilot_api.db_provision import ProvisionError, app_password, require_transport
from vectapilot_api.deploy import appspec
from vectapilot_api.deploy.checks import Finding, Mode, Status
from vectapilot_api.deploy.envtemplate import TemplateError, parse_template, template_path
from vectapilot_api.deploy.facts import FactsError, facts_path, parse_facts
from vectapilot_api.deploy.plan import cannot_run, environment_problem, key_refusal, make_plan
from vectapilot_api.deploy.preflight import PreflightError, Target, gather_findings
from vectapilot_api.deploy.settingsprobe import ProbeError, Runner, run_probe
from vectapilot_api.embeddings.catalog import (
    EmbeddingCatalogError,
    EmbeddingsProvider,
    load_embedding_catalog,
)
from vectapilot_api.evalgate.release import provider_keys_present
from vectapilot_api.evalgate.repo import DEFAULT_REPO, Unreadable
from vectapilot_api.evalset.corpus import CorpusError
from vectapilot_api.gateway.types import OpaqueId


class PreflightSettings(VectaPilotSettings):
    """What the preflight reads besides the two URLs: the target environment (required), the
    embedding settings the API resolves its model from, and the corpus folder."""

    environment: Environment
    embeddings_provider: EmbeddingsProvider = "fake"
    embeddings_model: OpaqueId | None = None
    embeddings_dimension: int = Field(default=1024, gt=0)
    corpus_dir: Path | None = None


Urls = tuple[str, str]
"""(the owner's URL, the API's URL)."""


def database_urls() -> Urls | None:
    try:
        settings = MigrationSettings()
    except ValidationError:
        return None
    if settings.database_url is None:
        return None
    return (
        str(settings.migration_database_url.get_secret_value()),
        str(settings.database_url.get_secret_value()),
    )


Run = Callable[[str, str, Target], list[Finding]]


def run_preflight(owner_url: str, app_url: str, target: Target) -> list[Finding]:
    return asyncio.run(gather_findings(owner_url, app_url, target))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vectapilot_api.deploy", description="Deploy-time checks (M10)."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    preflight = commands.add_parser(
        "preflight", help="check a target database before a release (owner, read-only)"
    )
    preflight.add_argument("--mode", choices=("deploy", "rollback"), default="deploy")
    preflight.add_argument(
        "--after-migrate",
        action="store_true",
        help="the second run, after the upgrade and provisioning: nothing may be pending",
    )
    plan = commands.add_parser(
        "plan", help="the deploy's repository-only dry run (no network, credentials or database)"
    )
    plan_arguments(plan)
    spec = commands.add_parser(
        "spec", help="render the platform spec from the working tree's template and facts file"
    )
    spec.add_argument("--environment", required=True, help="staging or production")
    spec.add_argument(
        "--write", action="store_true", help="replace deploy/spec/<environment>.spec.json"
    )
    spec.add_argument("--repo", type=Path, default=DEFAULT_REPO, help=argparse.SUPPRESS)
    return parser


def spec_main(environment: str, repo: Path, write: bool, out: TextIO, err: TextIO) -> int:
    """`deploy spec` (module docstring). Reads the working tree on purpose: it is how the golden
    is regenerated after an edit; `deploy plan` judges HEAD's files."""
    if problem := environment_problem(environment):
        print(f"deploy spec: refused: {problem}", file=err)
        return 1
    try:
        template = parse_template(
            (repo / template_path(environment)).read_bytes(), environment=environment
        )
        facts = parse_facts((repo / facts_path(environment)).read_bytes(), environment=environment)
        document = appspec.render_document(template, facts)
        text = appspec.golden_text(document)
    except FactsError as error:
        for problem in error.problems:
            print(f"deploy spec: refused: {problem}", file=err)
        return 1
    except (TemplateError, appspec.RenderError) as error:
        print(f"deploy spec: refused: {error}", file=err)
        return 1
    except OSError as error:
        print(f"deploy spec: refused: an input is unreadable ({type(error).__name__})", file=err)
        return 1
    for problem in appspec.spec_problems(document, template, facts):
        print(f"deploy spec: warning: {problem}", file=err)
    if not write:
        out.write(text)
        return 0
    target = repo / appspec.spec_path(environment)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, "utf-8")
    print(f"deploy spec: wrote {appspec.spec_path(environment)}", file=out)
    return 0


def plan_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument("--environment", required=True, help="staging or production")
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO, help=argparse.SUPPRESS)
    return parser


class PlanArgumentError(Exception):
    """argparse's complaint about `plan`'s arguments, raised instead of its exit (zara's N1)."""


class PlanParser(argparse.ArgumentParser):
    """`plan`'s own parser: a bad argument becomes `deploy plan: cannot run: …` on stdout with
    exit 2, so the one-line contract holds for it too (argparse would print usage to stderr).
    `--help` still prints help and exits 0: it runs no check."""

    def error(self, message: str) -> NoReturn:
        raise PlanArgumentError(message)


MAX_ARGUMENT_TEXT: Final = 200


def plan_main(environment: str, repo: Path, probe: Runner, out: TextIO) -> int:
    """`deploy plan` (`plan.py`'s docstring): exit 0 passed, 1 refused, 2 cannot run."""
    if problem := environment_problem(environment):
        print(cannot_run(problem), file=out)
        return 2
    if keys := provider_keys_present():
        print(key_refusal(keys), file=out)
        return 2
    try:
        plan = make_plan(repo, environment, probe)
    except (Unreadable, ProbeError, OSError) as error:
        print(
            cannot_run(str(error) if not isinstance(error, OSError) else type(error).__name__),
            file=out,
        )
        return 2
    except Exception as error:  # never "refused" for a crash; its type only, never its text
        print(cannot_run(f"unexpected {type(error).__name__}"), file=out)
        return 2
    for line in plan.output():  # only now: every step has finished
        print(line, file=out)
    return 1 if plan.reasons else 0


def report(findings: Sequence[Finding], environment: str, mode: str, after: bool) -> str:
    """One line per finding, then the status line (which, not the exit code alone, decides)."""
    stage = ", after migrate" if after else ""
    lines = [f"preflight: {environment}, mode {mode}{stage}"]
    lines += [f"{f.status.value:<8}{f.check}: {f.detail}" for f in findings]
    misses = sum(f.status is Status.MISS for f in findings)
    warnings = sum(f.status is Status.WARN for f in findings)
    pending = sum(f.status is Status.PENDING for f in findings)
    verdict = "refused" if misses else "passed"
    lines.append(
        f"preflight {verdict}: {misses} miss(es), {warnings} warning(s), {pending} pending"
        + ("; run again with --after-migrate after the upgrade" if pending else "")
    )
    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], PreflightSettings] = PreflightSettings,
    urls: Callable[[], Urls | None] = database_urls,
    run: Run = run_preflight,
    probe: Runner = run_probe,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    given_argv = list(sys.argv[1:] if argv is None else argv)
    if given_argv[:1] == ["plan"]:
        parser = plan_arguments(PlanParser(prog="python -m vectapilot_api.deploy plan"))
        try:
            parsed = parser.parse_args(given_argv[1:])
        except PlanArgumentError as error:
            why = " ".join(str(error).split())[:MAX_ARGUMENT_TEXT]
            print(cannot_run(f"bad arguments: {why}"), file=stdout)
            return 2
        return plan_main(parsed.environment, parsed.repo, probe, stdout)
    arguments = build_parser().parse_args(given_argv)
    if arguments.command == "spec":
        return spec_main(arguments.environment, arguments.repo, arguments.write, stdout, stderr)

    def refuse(message: str) -> int:
        print(f"preflight refused: {message}", file=stderr)
        return 1

    try:
        cli_settings = settings()
    except ValidationError:
        return refuse("set VECTAPILOT_ENVIRONMENT, and valid embedding settings")
    given = urls()
    if given is None:
        return refuse(
            "VECTAPILOT_MIGRATION_DATABASE_URL (the owner's) and VECTAPILOT_DATABASE_URL (the"
            " API's) are both required"
        )
    owner_url, app_url = given
    try:
        app_password(owner_url, app_url)  # the API's URL is the app role's, on the same database
        # M10 PR 6 (D15 (a')): both URLs pass the transport rule before any connection, as for
        # provisioning: verify-full outside local, test and ci; a local host inside them.
        require_transport(owner_url, app_url, cli_settings.environment)
    except ProvisionError as error:
        return refuse(str(error))
    try:
        spec = load_embedding_catalog().resolve(
            cli_settings.embeddings_provider,
            cli_settings.embeddings_model,
            cli_settings.embeddings_dimension,
        )
    except EmbeddingCatalogError as error:
        return refuse(str(error))
    target = Target(
        environment=cli_settings.environment,
        mode=cast(Mode, arguments.mode),
        after_migrate=arguments.after_migrate,
        model=spec.model,
        corpus_dir=cli_settings.corpus_dir,
    )
    try:
        findings = run(owner_url, app_url, target)
    except (CorpusError, InvalidBusinessId, PreflightError) as error:
        return refuse(str(error))
    except (SQLAlchemyError, OSError, TimeoutError) as failure:
        state = getattr(getattr(failure, "orig", None), "sqlstate", None)
        detail = type(failure).__name__ + (f" (SQLSTATE {state})" if state else "")
        print(f"preflight failed, nothing changed: {detail}", file=stderr)
        return 1
    print(report(findings, target.environment, target.mode, target.after_migrate), file=stdout)
    return 1 if any(f.status is Status.MISS for f in findings) else 0
