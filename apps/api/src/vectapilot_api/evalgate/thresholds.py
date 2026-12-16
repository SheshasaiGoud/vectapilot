"""`evals/thresholds.json` as committed in HEAD, read for the release check (M10 PR 1's file).

The file's own rules are `scripts/thresholds_gate.py`'s, which CI runs on every pull request
(Tier 0); this reader takes only the fields the release check needs and fails closed
(`Unreadable`, exit 2) on anything it cannot read, never guessing a value. An entry is measured
only with a `baseline_run`; otherwise it reads "no baseline" and never passes (PR 1).
"""

import re
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Final

from vectapilot_api.evalgate.repo import Unreadable, head_json

THRESHOLDS: Final = "evals/thresholds.json"
FORMAT: Final = 1
FRACTION: Final = re.compile(r"(0|[1-9][0-9]*)/([1-9][0-9]*)")
DECIDER: Final = "shesha"
"""Who decides (rule 10; as `thresholds_gate.DECIDERS`): a decision by anyone else counts for
nothing here."""
DECISION_KEYS: Final = frozenset({"id", "date", "decided_by", "subjects", "reason"})
"""Exactly `thresholds_gate.DECISION_KEYS` (a test reads the gate's literal and pins the two: this
package never imports `scripts/`). A decision of another shape, or without a reason, makes the
file unreadable here (exit 2), as the gate refuses it on every pull request."""
PENDING_METRIC: Final = "redteam_gate.pending:"
CANARY_PENDING_METRIC: Final = "canary_gate.pending_xfails"


@dataclass(frozen=True)
class Entry:
    id: str
    kind: str
    tier: int
    dataset: str
    version: str | None
    freeze_sha256: str | None
    baseline_run: str | None
    metric: str
    scope: str
    unit: str
    direction: str
    value: Fraction | int
    min_n: int
    source: dict[str, object]

    @property
    def shown_value(self) -> str:
        """The value as the file writes it ("≥ 1/1", "≤ 0"): a fraction keeps its denominator."""
        sign = "≥" if self.direction == "at_least" else "≤"
        if isinstance(self.value, Fraction):
            return f"{sign} {self.value.numerator}/{self.value.denominator}"
        return f"{sign} {self.value}"

    @property
    def where(self) -> str:
        return f"{self.dataset} {self.version}" if self.version else self.dataset


@dataclass(frozen=True)
class Decision:
    id: str
    date: str
    subjects: frozenset[str]


@dataclass(frozen=True)
class Thresholds:
    entries: tuple[Entry, ...]
    decisions: tuple[Decision, ...]
    """Dated decisions by shesha only (others are dropped: they decide nothing)."""
    planned: dict[str, str]
    """Suites with no gate yet: name → what will measure them (the file's own words)."""

    def decided(self, subject: str) -> list[str]:
        """The ids of shesha's dated decisions naming `subject`."""
        return sorted(d.id for d in self.decisions if subject in d.subjects)


def _value(unit: object, raw: object, where: str) -> Fraction | int:
    if unit == "rate" and isinstance(raw, str) and (m := FRACTION.fullmatch(raw)):
        return Fraction(int(m[1]), int(m[2]))
    if unit == "count" and isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    raise Unreadable(f"{THRESHOLDS}: {where}: value is not a fraction or a count")


def _is_date(raw: object) -> bool:
    if not isinstance(raw, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw) is None:
        return False
    try:
        date.fromisoformat(raw)
    except ValueError:
        return False
    return True


def parse(raw: object) -> Thresholds:
    """The file's content (already parsed JSON) → `Thresholds`, or `Unreadable`."""
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise Unreadable(f"{THRESHOLDS}: not format {FORMAT}")
    entries_raw, decisions_raw, suites_raw = (
        raw.get("entries"),
        raw.get("decisions"),
        raw.get("suites"),
    )
    if not isinstance(entries_raw, list) or not entries_raw:
        raise Unreadable(f"{THRESHOLDS}: no entries")
    if not isinstance(decisions_raw, list) or not isinstance(suites_raw, dict):
        raise Unreadable(f"{THRESHOLDS}: decisions or suites unreadable")
    entries = []
    for index, item in enumerate(entries_raw):
        where = f"entry {index}"
        if not isinstance(item, dict):
            raise Unreadable(f"{THRESHOLDS}: {where} is not an object")
        strings = ("id", "kind", "dataset", "metric", "scope", "unit", "direction")
        if not all(isinstance(item.get(k), str) and item[k] for k in strings):
            raise Unreadable(f"{THRESHOLDS}: {where}: a required field is missing")
        tier, min_n, source = item.get("tier"), item.get("min_n"), item.get("source")
        optional = ("version", "freeze_sha256", "baseline_run")
        if (
            tier not in (0, 1)
            or isinstance(tier, bool)
            or not isinstance(min_n, int)
            or isinstance(min_n, bool)
            or min_n < 1
            or not isinstance(source, dict)
            or item["direction"] not in ("at_least", "at_most")
            or not all(item.get(k) is None or isinstance(item.get(k), str) for k in optional)
        ):
            raise Unreadable(
                f"{THRESHOLDS}: {item['id']}: tier, min_n, direction or source unreadable"
            )
        entries.append(
            Entry(
                id=item["id"],
                kind=item["kind"],
                tier=int(tier),
                dataset=item["dataset"],
                version=item.get("version"),
                freeze_sha256=item.get("freeze_sha256"),
                baseline_run=item.get("baseline_run"),
                metric=item["metric"],
                scope=item["scope"],
                unit=item["unit"],
                direction=item["direction"],
                value=_value(item["unit"], item.get("value"), item["id"]),
                min_n=min_n,
                source=dict(source),
            )
        )
    if len({e.id for e in entries}) != len(entries):
        raise Unreadable(f"{THRESHOLDS}: duplicate entry ids")
    for index, d in enumerate(decisions_raw):
        if (
            not isinstance(d, dict)
            or set(d) != DECISION_KEYS
            or not isinstance(d["id"], str)
            or not isinstance(d["reason"], str)
            or not d["reason"].strip()
            or not isinstance(d["subjects"], list)
            or not all(isinstance(s, str) for s in d["subjects"])
        ):
            raise Unreadable(
                f"{THRESHOLDS}: decision #{index} needs exactly {', '.join(sorted(DECISION_KEYS))}"
                " with a reason and string subjects"
            )
    decisions = tuple(
        Decision(d["id"], d["date"], frozenset(d["subjects"]))
        for d in decisions_raw
        if d["decided_by"] == DECIDER and _is_date(d["date"])
    )
    planned = {
        str(name): str(suite.get("planned"))
        for name, suite in suites_raw.items()
        if isinstance(suite, dict) and isinstance(suite.get("planned"), str)
    }
    return Thresholds(tuple(entries), decisions, planned)


def load(repo: Path) -> Thresholds:
    raw = head_json(repo, THRESHOLDS)
    if raw is None:
        raise Unreadable(f"{THRESHOLDS} is not in HEAD")
    return parse(raw)
