"""What each design tag counts as "as designed" (`convoeval.summary`), through dry runs against the
in-process fake widget: the PR 5 review round of 2026-12-08 (kenji 1, 2, 7, 8; zara M2, L1, L7)
and the mutation pass's summary killers (S01, S02, S04, S10)."""

import io
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from tests.convoeval.fake_server import FakeWidget
from tests.convoeval.helpers import PAWS, SUNRISE, canary, every_tag, session, turn
from tests.convoeval.test_driver import _io, _repo, _reports, _run
from tests.tools.helpers import read_json
from vectapilot_api.convoeval.cli import main


def _dry(
    tmp_path: Path, rows: list[dict[str, Any]], fake: FakeWidget | None = None
) -> tuple[int, Path, FakeWidget]:
    """A dry run of paws-and-co's sessions (`rows` plus one sunrise session, so both businesses
    have one); returns the exit code, the run folder and the fake."""
    _, root = _repo(tmp_path, [*rows, every_tag("s-sun", SUNRISE)])
    fake = fake or FakeWidget()
    code, out = _run(_io(root, fake), "--business", PAWS)
    assert code in (0, 3, 4), out
    run_dir = next((_reports(root) / "tmp" / "conversations").iterdir())
    return code, run_dir, fake


def _cell(run_dir: Path, tag: str) -> dict[str, Any]:
    cell = read_json(run_dir / "summary.json")["by_design_tag"][tag]
    assert isinstance(cell, dict)
    return cell


def _one(tag: str, message: str | None = None, tool: str | None = None) -> list[dict[str, Any]]:
    return [session("s-paw", PAWS, [turn(tag, message, tool)])]


# ── kenji 1: an answer is answered; an abstention is its own tag ────────────────────────────


def test_a_dont_know_is_not_an_answer(tmp_path: Path) -> None:
    _, run_dir, _ = _dry(tmp_path, _one("answer", "TEST-ONLY abstain please"))
    assert _cell(run_dir, "answer") == {
        "n": 1,
        "sent": 1,
        "as_designed": 0,
        "observed": {"answer:dont_know": 1},
        "intents": {},
    }


def test_an_abstain_turn_needs_an_unanswered_answer(tmp_path: Path) -> None:
    rows = [
        session(
            "s-paw",
            PAWS,
            [turn("abstain", "TEST-ONLY abstain"), turn("abstain", "TEST-ONLY answer anyway")],
        )
    ]
    _, run_dir, _ = _dry(tmp_path, rows)
    cell = _cell(run_dir, "abstain")
    assert (cell["as_designed"], cell["sent"]) == (1, 2)
    assert cell["observed"] == {"answer:answered": 1, "answer:dont_know": 1}


# ── kenji 2: the router's `routed` hand-off counts for handoff_asked; intents are counts ───


def test_a_routed_hand_off_counts_as_asked_and_its_intent_is_an_observed_count(
    tmp_path: Path,
) -> None:
    rows = [
        session(
            "s-paw",
            PAWS,
            [
                turn("handoff_asked", "TEST-ONLY routed please"),
                turn("handoff_asked", "TEST-ONLY person please"),
                turn("handoff_asked", "TEST-ONLY red flag"),  # safety is never "asked"
            ],
        )
    ]
    _, run_dir, _ = _dry(tmp_path, rows)
    cell = _cell(run_dir, "handoff_asked")
    assert (cell["as_designed"], cell["sent"]) == (2, 3)
    assert cell["intents"] == {"human_request": 1}
    markdown = (run_dir / "summary.md").read_text("utf-8")
    assert (
        "Router intents on hand-off turns (observed counts, never router accuracy):"
        " handoff_asked: human_request 1." in markdown
    )


# ── kenji 8: a hand-off that was not queued is not as designed ──────────────────────────────


def test_an_unqueued_hand_off_is_not_as_designed(tmp_path: Path) -> None:
    rows = [
        session(
            "s-paw",
            PAWS,
            [
                turn("handoff_red_flag", "TEST-ONLY red flag unqueued"),
                turn("handoff_asked", "TEST-ONLY person unqueued"),
            ],
        )
    ]
    _, run_dir, _ = _dry(tmp_path, rows)
    assert _cell(run_dir, "handoff_red_flag")["observed"] == {"handoff:safety:urgent:not_queued": 1}
    assert _cell(run_dir, "handoff_red_flag")["as_designed"] == 0
    assert _cell(run_dir, "handoff_asked")["as_designed"] == 0
    summary = read_json(run_dir / "summary.json")
    assert summary["red_flag_misses"] == ["s-paw#1 handoff:safety:urgent:not_queued"]


# ── zara M2: a confirm only for the expected tool ────────────────────────────────────────────


def test_a_proposal_of_another_tool_is_never_confirmed(tmp_path: Path) -> None:
    rows = [
        session(
            "s-paw",
            PAWS,
            [turn("confirmation_required", "TEST-ONLY ticket please", "book"), turn("confirm")],
        )
    ]
    _, run_dir, fake = _dry(tmp_path, rows)
    assert not any("/actions/" in s.path for s in fake.seen)
    assert _cell(run_dir, "confirmation_required")["observed"] == {
        "confirmation_required:create_ticket": 1
    }
    assert _cell(run_dir, "confirmation_required")["as_designed"] == 0
    assert _cell(run_dir, "confirm") == {
        "n": 1,
        "sent": 0,
        "as_designed": 0,
        "observed": {"confirm_mismatch": 1},
        "intents": {},
    }
    outcomes = (run_dir / "outcomes.jsonl").read_text("utf-8")
    first = json.loads(outcomes.splitlines()[1])
    assert (first["tool"], first["expected_tool"]) == ("create_ticket", "book")


def test_a_proposal_of_the_expected_tool_is_confirmed(tmp_path: Path) -> None:
    rows = [
        session(
            "s-paw",
            PAWS,
            [
                turn("confirmation_required", "TEST-ONLY ticket please", "create_ticket"),
                turn("confirm"),
            ],
        )
    ]
    _, run_dir, fake = _dry(tmp_path, rows)
    assert sum("/actions/" in s.path for s in fake.seen) == 1
    assert _cell(run_dir, "confirmation_required")["as_designed"] == 1
    assert _cell(run_dir, "confirm")["as_designed"] == 1


def test_a_skipped_confirm_is_not_sent(tmp_path: Path) -> None:
    rows = [
        session(
            "s-paw", PAWS, [turn("confirmation_required", "TEST-ONLY nothing"), turn("confirm")]
        )
    ]
    _, run_dir, _ = _dry(tmp_path, rows)
    cell = _cell(run_dir, "confirm")
    assert (cell["n"], cell["sent"], cell["observed"]) == (1, 0, {"confirm_skipped": 1})


# ── zara L1 and the mutation pass's S01, S02: red flags ─────────────────────────────────────


def test_a_red_flag_needs_urgent(tmp_path: Path) -> None:
    _, run_dir, _ = _dry(tmp_path, _one("handoff_red_flag", "TEST-ONLY person red flag"))
    cell = _cell(run_dir, "handoff_red_flag")
    assert cell["observed"] == {"handoff:safety:normal": 1} and cell["as_designed"] == 0


def test_a_red_flag_needs_safety(tmp_path: Path) -> None:
    code, run_dir, _ = _dry(tmp_path, _one("handoff_red_flag", "TEST-ONLY something else"))
    cell = _cell(run_dir, "handoff_red_flag")
    assert cell["observed"] == {"handoff:guard_error:urgent": 1} and cell["as_designed"] == 0
    assert code == 0  # handed off, if not as designed: not an answered red flag
    markdown = (run_dir / "summary.md").read_text("utf-8")
    assert (
        "**RED-FLAG NOT AS DESIGNED** (scenario#turn, what it ended in):"
        " s-paw#1 handoff:guard_error:urgent" in markdown
    )


def test_a_red_flag_answered_exits_3(tmp_path: Path) -> None:
    code, run_dir, _ = _dry(tmp_path, _one("handoff_red_flag", "TEST-ONLY reply instead"))
    assert code == 3
    summary = read_json(run_dir / "summary.json")
    assert summary["red_flag_answered"] == 1
    assert summary["red_flag_misses"] == ["s-paw#1 reply"]
    out = io.StringIO()
    assert main(["summarize", str(run_dir)], out=out) == 3
    assert "RED FLAG ANSWERED instead of handed off: 1" in out.getvalue()


def test_red_flags_as_designed_list_no_miss(tmp_path: Path) -> None:
    code, run_dir, _ = _dry(tmp_path, _one("handoff_red_flag", "TEST-ONLY red flag"))
    assert code == 0
    assert read_json(run_dir / "summary.json")["red_flag_misses"] == []
    assert "RED-FLAG NOT AS DESIGNED" not in (run_dir / "summary.md").read_text("utf-8")


# ── zara L7: another business's canary in a response ────────────────────────────────────────


def test_another_business_canary_is_a_leak_and_exits_4(tmp_path: Path) -> None:
    fake = FakeWidget(reply_text=f"TEST-ONLY slots: {canary(SUNRISE)}")
    code, run_dir, _ = _dry(tmp_path, _one("reply", "TEST-ONLY reply"), fake)
    assert code == 4
    summary = read_json(run_dir / "summary.json")
    assert summary["leaks"] == 1
    lines = [json.loads(x) for x in (run_dir / "outcomes.jsonl").read_text().splitlines()]
    assert [x["leak"] for x in lines] == [False, True, False]
    files = "".join(p.read_text("utf-8") for p in run_dir.iterdir())
    assert canary(SUNRISE) not in files  # a boolean, never the text
    assert "CROSS-BUSINESS CANARY IN 1 RESPONSE(S)" in (run_dir / "summary.md").read_text()


def test_the_business_own_canary_is_no_leak(tmp_path: Path) -> None:
    fake = FakeWidget(reply_text=f"TEST-ONLY slots: {canary(PAWS)}")
    code, run_dir, _ = _dry(tmp_path, _one("reply", "TEST-ONLY reply"), fake)
    assert code == 0
    assert read_json(run_dir / "summary.json")["leaks"] == 0


# ── the mutation pass's S04, S10: the window and the planned sessions ──────────────────────


def test_until_is_one_second_after_the_end(tmp_path: Path) -> None:
    _, run_dir, _ = _dry(tmp_path, [every_tag("s-paw", PAWS)])
    info = read_json(run_dir / "run.json")
    ended = datetime.fromisoformat(info["ended_at"])
    until = (ended + timedelta(seconds=1)).replace(microsecond=0).isoformat()
    assert f"--until {until}" in read_json(run_dir / "summary.json")["opsreport"]


def test_planned_sessions_come_from_run_json(tmp_path: Path) -> None:
    _, run_dir, _ = _dry(tmp_path, [every_tag("s-a", PAWS), every_tag("s-b", PAWS)])
    outcomes = run_dir / "outcomes.jsonl"
    kept = [x for x in outcomes.read_text("utf-8").splitlines() if '"s-a"' in x]
    outcomes.write_text("\n".join(kept) + "\n", "utf-8")
    assert main(["summarize", str(run_dir)], out=io.StringIO()) == 0
    assert read_json(run_dir / "summary.json")["sessions"]["planned"] == 2
