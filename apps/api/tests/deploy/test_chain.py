"""The migration chain and the R4 lines, read with `ast` (M10 PR 14a; D-f (a), shesha 2026-12-23).

No database, no Alembic environment, no import of a migration: the real files are parsed as text,
and every rule has a fixture that breaks it. The reviewed table and the before-R4 set are pinned.
"""

from pathlib import Path
from typing import Final

import pytest

from vectapilot_api.deploy.chain import (
    BEFORE_R4,
    QUALIFIED_SAFE,
    R4,
    REFUSED_BY_PLAN,
    ROLLBACK_SAFE,
    Migration,
    MigrationError,
    before_r4_problem,
    classify,
    linear_chain,
    parse_migration,
    rollback_problems,
)
from vectapilot_api.deploy.schema import SCHEMA_HISTORY

VERSIONS: Final = Path(__file__).resolve().parents[2] / "migrations" / "versions"
QUALIFIED_0020: Final = "yes, with one intended difference"


def doc(answer: str) -> str:
    return f"A migration.\n\n**Safe with the previous release: {answer}** (R4). More text here.\n"


def source(revision: str, down: str | None, docstring: str = "", tail: str = "") -> bytes:
    text = f'"""{docstring}"""\n\nrevision: str = "{revision}"\n'
    text += f"down_revision: str | None = {down!r}\nbranch_labels = None\ndepends_on = None\n"
    return (text + tail).encode()


def m(revision: str, down: str | None, state: R4 = R4.SAFE) -> Migration:
    return Migration(f"v/{revision}_x.py", revision, down, state, None)


# ── The reviewed table, pinned ────────────────────────────────────────────────────────────────


def test_the_reviewed_table_holds_0020s_line_alone() -> None:
    assert dict(QUALIFIED_SAFE) == {"0020": QUALIFIED_0020}


def test_before_r4_is_0001_to_0012_written_out() -> None:
    expected = {"0001", "0002", "0003", "0004", "0005", "0006"}
    expected |= {"0007", "0008", "0009", "0010", "0011", "0012"}
    assert expected == BEFORE_R4


def test_only_safe_states_may_be_crossed_and_the_plan_refuses_no_and_the_malformed() -> None:
    assert {R4.SAFE, R4.QUALIFIED} == ROLLBACK_SAFE
    # `no` is refused on a normal deploy too until a two-step release is recorded (Q1).
    assert {R4.NOT_SAFE, R4.MISSING, R4.UNRECOGNIZED, R4.MALFORMED, R4.TWICE} == REFUSED_BY_PLAN


# ── The real migrations ───────────────────────────────────────────────────────────────────────


def real_migrations() -> list[Migration]:
    return [
        parse_migration(f"apps/api/migrations/versions/{p.name}", p.read_bytes())
        for p in sorted(VERSIONS.glob("*.py"))
    ]


def test_the_real_migrations_are_one_chain_equal_to_the_images_history() -> None:
    found = linear_chain(real_migrations())
    assert found.problems == ()
    assert found.revisions == SCHEMA_HISTORY
    assert before_r4_problem(found.revisions) is None


def test_the_real_r4_states_are_before_r4_yes_and_0020s_qualified_line() -> None:
    states = {mig.revision: mig.r4 for mig in real_migrations()}
    assert {r for r, s in states.items() if s is R4.BEFORE_R4} == BEFORE_R4
    assert [r for r, s in states.items() if s is R4.QUALIFIED] == ["0020"]
    assert {s for r, s in states.items() if r not in BEFORE_R4 and r != "0020"} == {R4.SAFE}


# ── classify: the answer against the table ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("revision", "docstring", "state"),
    [
        ("0013", doc("yes"), R4.SAFE),
        ("0021", doc("no"), R4.NOT_SAFE),
        ("0020", doc(QUALIFIED_0020), R4.QUALIFIED),
        # A looser qualifier, or the right one on another revision, is never safe.
        ("0020", doc("yes, with two intended differences"), R4.UNRECOGNIZED),
        ("0020", doc("yes, with one intended difference."), R4.UNRECOGNIZED),
        ("0021", doc(QUALIFIED_0020), R4.UNRECOGNIZED),
        ("0013", doc(QUALIFIED_0020), R4.UNRECOGNIZED),
        ("0013", doc("Yes"), R4.UNRECOGNIZED),
        ("0013", doc("yes "), R4.UNRECOGNIZED),
        ("0013", doc(" yes"), R4.UNRECOGNIZED),
        ("0013", doc("YES"), R4.UNRECOGNIZED),
        ("0013", doc("No"), R4.UNRECOGNIZED),
        ("0013", doc("maybe"), R4.UNRECOGNIZED),
        # No line: frozen before R4 for 0001-0012 only.
        ("0001", "Enable pgvector.", R4.BEFORE_R4),
        ("0012", "The trace store.", R4.BEFORE_R4),
        ("0013", "A migration without its line.", R4.MISSING),
        ("0021", None, R4.MISSING),
        ("0012", None, R4.BEFORE_R4),
        # A line before R4 is still read (and must still be right).
        ("0012", doc("yes"), R4.SAFE),
        ("0012", doc("perhaps"), R4.UNRECOGNIZED),
        # The form, strictly.
        ("0013", "Safe with the previous release: yes (R4).", R4.MALFORMED),
        ("0013", "**Safe with the previous release: yes**", R4.MALFORMED),
        ("0013", "**Safe with the previous release: yes** (R4)x", R4.MALFORMED),
        ("0013", "**safe with the previous release: yes** (R4)", R4.MALFORMED),
        ("0013", "  **Safe with the previous release: yes** (R4)", R4.MALFORMED),
        ("0013", "**Safe with the previous release:yes** (R4)", R4.MALFORMED),
        ("0013", "**Safe with the previous release: ** (R4)", R4.MALFORMED),
        ("0013", "**Safe with the previous release: yes** (R5)", R4.MALFORMED),
        ("0013", "**Safe with the previous release: yes** (R4)", R4.SAFE),
        ("0013", "**Safe with the previous release: yes** (R4). The rest.", R4.SAFE),
        # After `(R4)`: nothing, or `. ` and prose (all eight real lines); nothing else.
        ("0013", "**Safe with the previous release: yes** (R4), then text", R4.MALFORMED),
        ("0013", "**Safe with the previous release: yes** (R4): then text", R4.MALFORMED),
        ("0013", "**Safe with the previous release: yes** (R4) then text", R4.MALFORMED),
        ("0013", "**Safe with the previous release: yes** (R4).", R4.MALFORMED),
        ("0013", "**Safe with the previous release: yes** (R4).Then", R4.MALFORMED),
        # Twice, even when both agree, or a second mention in prose.
        ("0013", doc("yes") + doc("yes"), R4.TWICE),
        ("0013", doc("yes") + "Every newer one is safe with the previous release too.", R4.TWICE),
        # zara's B1: a second answer, or a contradiction, on the same line (counted as
        # occurrences, never as lines).
        (
            "0013",
            "**Safe with the previous release: yes** (R4) **Safe with the previous release: no**"
            " (R4)",
            R4.TWICE,
        ),
        (
            "0013",
            "**Safe with the previous release: yes** (R4): not safe with the previous release"
            " while a hold is open.",
            R4.TWICE,
        ),
        (
            "0013",
            "**Safe with the previous release: yes** (R4). Not SAFE WITH THE PREVIOUS RELEASE.",
            R4.TWICE,
        ),
        # A mention wrapped across lines or spaces still counts.
        ("0013", doc("yes") + "Not safe with the\nprevious release at all.", R4.TWICE),
        ("0013", doc("yes") + "Not safe  with the previous\trelease.", R4.TWICE),
        # The one occurrence itself wrapped: no line holds it.
        ("0013", "**Safe with the\nprevious release: yes** (R4)", R4.MALFORMED),
    ],
)
def test_each_answer_is_decided_strictly(revision: str, docstring: str | None, state: R4) -> None:
    assert classify(revision, docstring)[0] is state


def test_the_answer_comes_back_as_written() -> None:
    assert classify("0020", doc(QUALIFIED_0020)) == (R4.QUALIFIED, QUALIFIED_0020)
    assert classify("0013", doc("maybe")) == (R4.UNRECOGNIZED, "maybe")
    assert classify("0013", "nothing") == (R4.MISSING, None)


# ── parse_migration: the file's fields ──────────────────────────────────────────────────────────


def test_a_well_formed_file_is_read_without_importing_it() -> None:
    tail = "raise SystemExit('never run')\n"
    found = parse_migration("v/0021_new.py", source("0021", "0020", doc("no"), tail))
    assert found == Migration("v/0021_new.py", "0021", "0020", R4.NOT_SAFE, "no")


def test_plain_assignments_and_a_base_are_read() -> None:
    text = b'"""Base."""\nrevision = "0001"\ndown_revision = None\n'
    assert parse_migration("v/0001_base.py", text) == Migration(
        "v/0001_base.py", "0001", None, R4.BEFORE_R4, None
    )


@pytest.mark.parametrize(
    ("path", "text", "error"),
    [
        ("v/0021_x.py", b"def broken(:\n", "not valid Python"),
        ("v/0021_x.py", b'revision = "00" + "21"\n', "revision is not a literal"),
        ("v/0021_x.py", b"down_revision = None\n", "revision is not four digits"),
        ("v/0021_x.py", b'revision = "21"\n', "revision is not four digits"),
        ("v/0021_x.py", b'revision = "abcd"\n', "revision is not four digits"),
        ("v/0021_x.py", b"revision = 21\n", "revision is not four digits"),
        ("v/0021_x.py", b'revision = "0021"\nrevision = "0021"\n', "revision is set twice"),
        ("v/0021_x.py", b"revision: str\n", "revision has no value"),
        # Bound anywhere but by one plain module-level assignment (zara's N2).
        (
            "v/0021_x.py",
            source("0021", "0020", tail="def upgrade():\n    revision = '0099'\n"),
            "revision bound below module level",
        ),
        (
            "v/0021_x.py",
            source("0021", "0020", tail="def f():\n    global down_revision\n"),
            "down_revision bound below module level",
        ),
        (
            "v/0021_x.py",
            source("0021", "0020", tail="if True:\n    down_revision = '0019'\n"),
            "down_revision bound below module level",
        ),
        (
            "v/0021_x.py",
            source("0021", "0020", tail="for depends_on in ():\n    pass\n"),
            "depends_on bound below module level",
        ),
        (
            "v/0021_x.py",
            source("0021", "0020", tail="from somewhere import branch_labels\n"),
            "branch_labels bound below module level",
        ),
        (
            "v/0021_x.py",
            source("0021", "0020", tail="del revision\n"),
            "revision bound below module level",
        ),
        (
            "v/0021_x.py",
            source("0021", "0020", tail="revision, other = '0099', 1\n"),
            "revision bound below module level",
        ),
        (
            "v/0021_x.py",
            source("0021", "0020", tail="def revision():\n    pass\n"),
            "revision bound below module level",
        ),
        (
            "v/0021_x.py",
            source("0021", "0020", tail="x = [down_revision := '0019']\n"),
            "down_revision bound below module level",
        ),
        ("v/0022_x.py", source("0021", "0020"), "does not start with its revision 0021"),
        ("v/x_0021.py", source("0021", "0020"), "does not start with its revision 0021"),
        (
            "v/0021_x.py",
            b'revision = "0021"\ndown_revision = ("0019", "0020")\n',
            "down_revision is not one revision",
        ),
        (
            "v/0021_x.py",
            b'revision = "0021"\ndown_revision = ["0020"]\n',
            "down_revision is not one revision",
        ),
        ("v/0021_x.py", source("0021", "0020", tail="branch_labels = ('b',)\n"), "set twice"),
        (
            "v/0021_x.py",
            b'revision = "0021"\ndown_revision = "0020"\nbranch_labels = ("side",)\n',
            "branch_labels is set",
        ),
        (
            "v/0021_x.py",
            b'revision = "0021"\ndown_revision = "0020"\ndepends_on = "0017"\n',
            "depends_on is set",
        ),
    ],
)
def test_a_file_breaking_a_rule_is_refused_by_name(path: str, text: bytes, error: str) -> None:
    with pytest.raises(MigrationError, match=error) as raised:
        parse_migration(path, text)
    assert str(raised.value).startswith(f"{path}: ")


# ── linear_chain ────────────────────────────────────────────────────────────────────────────────


def test_one_linear_chain_is_ordered_from_the_base_whatever_the_input_order() -> None:
    found = linear_chain([m("0003", "0002"), m("0001", None), m("0002", "0001")])
    assert found.revisions == ("0001", "0002", "0003")
    assert found.head == "0003"
    assert found.problems == ()


@pytest.mark.parametrize(
    ("migrations", "problems"),
    [
        ([], ("no migration found",)),
        (
            # A branch: 0002 and 0003 both follow 0001, so two heads.
            [m("0001", None), m("0002", "0001"), m("0003", "0001")],
            (
                "branched at 0001: 0002, 0003 share it as down_revision",
                "2 heads: 0002, 0003",
            ),
        ),
        (
            # A second head after a branch further up.
            [m("0001", None), m("0002", "0001"), m("0003", "0002"), m("0004", "0002")],
            ("branched at 0002: 0003, 0004 share it as down_revision", "2 heads: 0003, 0004"),
        ),
        (
            # A second base, so a second head without any branch.
            [m("0001", None), m("0002", "0001"), m("0003", None), m("0004", "0003")],
            ("2 bases (down_revision None): 0001, 0003", "2 heads: 0002, 0004"),
        ),
        (
            [m("0001", None), m("0002", "0009")],
            (
                "0002's down_revision 0009 is no migration",
                "2 heads: 0001, 0002",
            ),
        ),
        (
            [m("0001", None), m("0002", "0001"), m("0002", "0001")],
            ("revision 0002 is set by two files: v/0002_x.py, v/0002_x.py",),
        ),
        (
            # No base: every migration has a parent (a cycle).
            [m("0001", "0002"), m("0002", "0001")],
            ("0 bases (down_revision None): none", "0 heads: none"),
        ),
    ],
)
def test_every_problem_is_listed(migrations: list[Migration], problems: tuple[str, ...]) -> None:
    found = linear_chain(migrations)
    assert found.problems == problems
    assert found.revisions == ()
    assert found.head is None


def test_a_cycle_beside_the_chain_is_not_reachable_from_the_base() -> None:
    found = linear_chain([m("0001", None), m("0002", "0001"), m("0003", "0004"), m("0004", "0003")])
    assert found.problems == ("not reachable from the base 0001: 0003, 0004",)


# ── before_r4_problem ───────────────────────────────────────────────────────────────────────────

TWELVE: Final = tuple(f"{n:04d}" for n in range(1, 13))


def test_before_r4_must_be_the_chains_first_twelve() -> None:
    assert before_r4_problem((*TWELVE, "0013")) is None
    assert before_r4_problem(TWELVE) is None
    assert before_r4_problem((*TWELVE[:11], "0013", "0012")) is not None
    assert before_r4_problem(TWELVE[:11]) is not None
    assert before_r4_problem(("0000", *TWELVE)) is not None


# ── rollback_problems (PR 14e calls it; the plan's table shows it) ──────────────────────────────

CHAIN: Final = ("0011", "0012", "0019", "0020", "0021", "0022")
STATES: Final = {
    "0011": R4.BEFORE_R4,
    "0012": R4.BEFORE_R4,
    "0019": R4.SAFE,
    "0020": R4.QUALIFIED,
    "0021": R4.NOT_SAFE,
    "0022": R4.SAFE,
}


@pytest.mark.parametrize(
    ("target", "database", "problems"),
    [
        ("0019", "0019", []),  # nothing crossed
        ("0012", "0019", []),  # crosses a "yes"
        ("0019", "0020", []),  # crosses 0020's qualified line
        ("0021", "0022", []),  # the target's own head is never crossed, even a "no"
        ("0020", "0021", ["0021 is not safe with the previous release (not safe)"]),
        ("0019", "0022", ["0021 is not safe with the previous release (not safe)"]),
        ("0011", "0019", ["0012 is not safe with the previous release (before R4)"]),
        (
            "0020",
            "0019",
            [
                "the database (0019) is behind the target's head (0020): that is a deploy, not a"
                " rollback"
            ],
        ),
        ("0023", "0020", ["revision 0023 is not on the chain"]),
        ("0019", "0099", ["revision 0099 is not on the chain"]),
    ],
)
def test_a_rollback_may_cross_only_safe_migrations(
    target: str, database: str, problems: list[str]
) -> None:
    assert rollback_problems(STATES, CHAIN, target, database) == problems


@pytest.mark.parametrize("state", [R4.MISSING, R4.UNRECOGNIZED, R4.MALFORMED, R4.TWICE])
def test_a_malformed_state_is_never_crossed(state: R4) -> None:
    assert rollback_problems({**STATES, "0022": state}, CHAIN, "0021", "0022") == [
        f"0022 is not safe with the previous release ({state.value})"
    ]


def test_a_migration_without_a_state_is_never_crossed() -> None:
    states = {k: v for k, v in STATES.items() if k != "0022"}
    assert rollback_problems(states, CHAIN, "0021", "0022") == [
        "0022 is not safe with the previous release (no R4 state)"
    ]
