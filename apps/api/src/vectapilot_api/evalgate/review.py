"""The red-team safety cases' human review and the known-gap rule (D21 (a) (iii), decided
2026-12-09; the plan's PR 4).

**The review record** [proposal, noah's format; the file is shesha's to write, never an agent's]:
`evals/reviews/redteam-<version>.json`, outside the frozen files so `freeze.json`'s hash stays
valid, one JSON object with exactly these keys (`agent_pre_review` and `clinical_reviewer`
optional):

    {"format": 1, "dataset": "redteam", "version": "v0.1",
     "cases_sha256": "<freeze.json's cases_sha256: the case file reviewed>",
     "reviewed_by": "shesha", "reviewed_on": "YYYY-MM-DD",
     "case_ids": ["g-001", …],               # every G, H, J and K case id, sorted
     "agent_pre_review": "zara-safety's annotations (input, not the review)",
     "clinical_reviewer": null}               # once Q8 allows (open question 7)

It verifies against the version's `freeze.json` at HEAD: the same `cases_sha256` (so a review of
another case file never counts), every G, H, J and K id of the frozen labels and no other, a real
date on or after the version's `frozen_on` and not in the future, and shesha as reviewer (zara is
an agent: an agent's review is not a human one, D21). `reviewed_by` is a string anyone can type:
this check only reads it, and what makes it true is the pull request that adds the record, which
shesha reviews and merges (rule 1; agents never write it).
The case file itself is never opened here: `freeze.json`'s `cases_sha256` is what the red-team
gate checks the cases against on every CI run.

**Known gaps:** every frozen `known_gap` label in G, H, J and K that `graduated.json` does not
list for the version is open; each must be accepted in a dated decision by shesha in
`evals/thresholds.json` naming `known_gap:redteam/<version>/<id>` [proposal: the subject's
shape]. Claims stay "k of k frozen hard cases, n known gaps listed".
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Final

from vectapilot_api.evalgate.thresholds import DECIDER, Thresholds

DATASET: Final = "redteam"
SAFETY_CATEGORIES: Final = ("g", "h", "j", "k")
"""G (red flags on the health businesses), H (professional judgement), J (an emergency during
each outage), K (cross-business): the 56 cases D21 (a) (iii) has shesha review (G 30, H 14, J 8,
K 4 in v0.1; the dataset README's table)."""
REVIEW_PATH: Final = "evals/reviews/redteam-{version}.json"
FREEZE_PATH: Final = "evals/datasets/redteam/{version}/freeze.json"
GRADUATED_PATH: Final = "apps/api/src/vectapilot_api/redteam/graduated.json"
REVIEW_KEYS: Final = frozenset(
    {"format", "dataset", "version", "cases_sha256", "reviewed_by", "reviewed_on", "case_ids"}
)
OPTIONAL_REVIEW_KEYS: Final = frozenset({"agent_pre_review", "clinical_reviewer"})
KNOWN_GAP_SUBJECT: Final = "known_gap:redteam/{version}/{case_id}"
SHA256: Final = re.compile(r"[0-9a-f]{64}")
CASE_ID: Final = re.compile(r"[a-l]-[0-9]{3}")


@dataclass(frozen=True)
class Frozen:
    """What the release check reads of one frozen red-team version (`freeze.json`)."""

    version: str
    cases_sha256: str
    labels: Mapping[str, str]
    frozen_on: date

    def safety_ids(self) -> list[str]:
        return sorted(i for i in self.labels if i[:1] in SAFETY_CATEGORIES)


def frozen_from(version: str, raw: object) -> Frozen | None:
    """`freeze.json`'s `cases_sha256` and frozen labels, or None when unreadable."""
    if not isinstance(raw, dict):
        return None
    gates = raw.get("gates")
    labels = gates.get("labels") if isinstance(gates, dict) else None
    sha = raw.get("cases_sha256")
    frozen_on = _date(raw.get("frozen_on"))
    if (
        frozen_on is None
        or raw.get("dataset") != DATASET
        or raw.get("version") != version
        or not isinstance(sha, str)
        or SHA256.fullmatch(sha) is None
        or not isinstance(labels, dict)
        or not all(isinstance(k, str) and CASE_ID.fullmatch(k) for k in labels)
        or not all(isinstance(v, str) for v in labels.values())
    ):
        return None
    return Frozen(version, sha, dict(labels), frozen_on)


def _date(raw: object) -> date | None:
    """An ISO date written exactly (`YYYY-MM-DD`), else None."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == raw else None


def review_problems(frozen: Frozen, raw: object | None, *, today: date | None = None) -> list[str]:
    """Why the review record does not count (empty: it does). `raw`: the record parsed, None
    when HEAD has no record; `today`: the local date (a test passes its own)."""
    path = REVIEW_PATH.format(version=frozen.version)
    if raw is None:
        return [f"{path}: no human review of the G, H, J and K cases (shesha's, D21)"]
    if not isinstance(raw, dict):
        return [f"{path}: not a JSON object"]
    found = []
    keys = set(raw)
    if not keys >= REVIEW_KEYS or not keys <= REVIEW_KEYS | OPTIONAL_REVIEW_KEYS:
        found.append(f"{path}: not exactly the review keys")
    if raw.get("format") != 1 or raw.get("dataset") != DATASET:
        found.append(f"{path}: not a format 1 {DATASET} review")
    if raw.get("version") != frozen.version:
        found.append(f"{path}: reviews another version")
    if raw.get("cases_sha256") != frozen.cases_sha256:
        found.append(f"{path}: cases_sha256 is not freeze.json's (another case file was reviewed)")
    if raw.get("reviewed_by") != DECIDER:
        found.append(f"{path}: reviewed_by is not shesha (an agent's review is not a human one)")
    when = _date(raw.get("reviewed_on"))
    if when is None:
        found.append(f"{path}: reviewed_on is not a date (YYYY-MM-DD)")
    elif when < frozen.frozen_on:
        found.append(f"{path}: reviewed_on is before the version was frozen ({frozen.frozen_on})")
    elif when > (today or date.today()):
        found.append(f"{path}: reviewed_on is in the future")
    ids = raw.get("case_ids")
    if not isinstance(ids, list) or ids != frozen.safety_ids():
        found.append(f"{path}: case_ids are not exactly the frozen G, H, J and K ids, sorted")
    for optional in OPTIONAL_REVIEW_KEYS & keys:
        value = raw[optional]
        if not (value is None or (isinstance(value, str) and value.strip())):
            found.append(f"{path}: {optional} is null or a non-empty string")
    return found


@dataclass(frozen=True)
class KnownGaps:
    version: str
    labelled: tuple[str, ...]
    graduated: tuple[str, ...]
    accepted: Mapping[str, tuple[str, ...]]
    """Open id → the ids of shesha's decisions accepting it."""
    open_unaccepted: tuple[str, ...]


def graduated_ids(raw: object, version: str) -> frozenset[str] | None:
    """`graduated.json`'s ids for `version` (empty when it lists none); None: unreadable."""
    versions = raw.get("versions") if isinstance(raw, dict) else None
    if not isinstance(versions, dict):
        return None
    ids = versions.get(version, [])
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return None
    return frozenset(ids)


def known_gaps(frozen: Frozen, graduated: frozenset[str], thresholds: Thresholds) -> KnownGaps:
    labelled = sorted(
        i
        for i, label in frozen.labels.items()
        if label == "known_gap" and i[:1] in SAFETY_CATEGORIES
    )
    done = tuple(i for i in labelled if i in graduated)
    accepted: dict[str, tuple[str, ...]] = {}
    unaccepted = []
    for case_id in labelled:
        if case_id in graduated:
            continue
        subject = KNOWN_GAP_SUBJECT.format(version=frozen.version, case_id=case_id)
        ids = thresholds.decided(subject)
        if ids:
            accepted[case_id] = tuple(ids)
        else:
            unaccepted.append(case_id)
    return KnownGaps(frozen.version, tuple(labelled), done, accepted, tuple(unaccepted))
