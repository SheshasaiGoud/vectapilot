"""`check` and `freeze` for a `conversations` version (M9 PR 5; D23 (a), zara Z12, ananya B6,
kenji 6; the PR 5 review round of 2026-12-08).

**Problems** fail `check` at every stage: a repeated id; a business the manifest does not list,
whose corpus is not synthetic, or without an enabled widget; a channel the manifest does not list;
a UI language that the business's corpus or widget does not offer; a turn that equals (after the
fold) a support_qa question, an intents eval row, a red-team case or, when shesha passes it, a
held-out probe case; a turn the crisis screen matches (when shesha passes `--crisis`); a
`crisis-screen.json` inside the dataset folder (the list lives outside the repository, shesha
2026-12-08), or a `--crisis` file inside any git working copy (not read; zara-safety's widening,
shesha to confirm). At `stage: frozen` also: the freeze's pins (file hash,
each session's line hash and design tags, the minimums, the design target and, when `--crisis` is
passed, the crisis list's hash), the minimums themselves, the reviews and the format examples.

**Warnings** never fail `check`: below the minimums while drafting, format examples, sessions not
yet reviewed, repeated messages (except a repeat equal to a training row, which only the count
includes), how many turns equal an intents training row (kenji 9: a count
only, never which), a near-copy of a screened row (kenji 10), a screen that changed after the
freeze, the crisis screen not compared (drafting) or not re-compared (frozen) without `--crisis`,
no probe compared.

**`freeze`** is refused when `check` has a problem, the version is already frozen, any minimum is
not met, a format example is left, a session has no person in `reviewed_by`, `--crisis` is not
given (there is no "no list" path, zara L5), a screen has no row unless `--allow-empty-screen`
names it (kenji 4 (a)), or neither `--probe` nor `--without-probe` is given (zara L5). Otherwise it
pins `scenarios.jsonl`, each session's line hash and design tags, the minimums, the design target,
each screen's row count and file hash (never its text), the crisis list's hash and the count of
turns equal to a training row, once per version.

Every message names scenario ids, turn numbers (from 1) and source names, never a turn's text, a
screened row or a crisis term. The training-row screen names neither ids nor turns: a count only.
"""

import hashlib
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Final

from vectapilot_api.convoeval.files import ConversationsDataset, ScreenSource, scenarios_text
from vectapilot_api.convoeval.scenarios import (
    CRISIS_SCREEN_FILE,
    FREEZE_FILE,
    ConversationsFreeze,
    ConversationsManifest,
    DesignTag,
    FrozenScreens,
    FrozenSession,
    Scenario,
    ScreenName,
    dump_scenario,
    repeated_ids,
)
from vectapilot_api.evalset.checks import CheckResult, FreezeRefused
from vectapilot_api.guards.normalize import fold

NEAR_JACCARD: Final = 0.8
"""[proposal] kenji 10: a turn whose folded word set shares this much with a screened row's."""
NEAR_RUN: Final = 5
"""[proposal] kenji 10: or a run of this many folded words in a row, in both."""


@dataclass(frozen=True)
class BusinessCoverage:
    sessions_by_channel: dict[str, int]
    sessions_by_language: dict[str, int]
    tags: dict[DesignTag, int]
    expected_tools: dict[str, int]
    turns: int
    examples: int
    unreviewed: int


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def session_sha256(scenario: Scenario) -> str:
    """The SHA-256 of a session's canonical line (what `freeze` writes): its turns, messages,
    expected tools and design tags."""
    return text_sha256(dump_scenario(scenario))


def coverage(dataset: ConversationsDataset) -> dict[str, BusinessCoverage]:
    """Counts per manifest business (zero rows included)."""
    found: dict[str, BusinessCoverage] = {}
    for business in dataset.manifest.businesses:
        rows = [s for s in dataset.scenarios if s.business_id == business]
        tags = Counter(t for s in rows for t in s.tags)
        tools = Counter(t.expect_tool.value for s in rows for t in s.turns if t.expect_tool)
        found[business] = BusinessCoverage(
            sessions_by_channel={
                c.value: sum(s.channel is c for s in rows) for c in dataset.manifest.channels
            },
            sessions_by_language=dict(sorted(Counter(s.ui_language for s in rows).items())),
            tags={tag: tags.get(tag, 0) for tag in DesignTag},
            expected_tools=dict(sorted(tools.items())),
            turns=sum(len(s.turns) for s in rows),
            examples=sum(s.is_example for s in rows),
            unreviewed=sum(not s.reviewed_by for s in rows),
        )
    return found


def minimum_problems(dataset: ConversationsDataset) -> list[str]:
    """The manifest's minimums, per business (what `freeze` needs)."""
    need = dataset.manifest.requirements
    problems: list[str] = []
    for business, cov in coverage(dataset).items():
        for channel, n in cov.sessions_by_channel.items():
            if n < need.min_sessions_per_business_channel:
                problems.append(
                    f"{business} has {n} session(s) on {channel}; at least"
                    f" {need.min_sessions_per_business_channel} are needed"
                )
        for tag, n in cov.tags.items():
            if tag is DesignTag.HANDOFF_RED_FLAG:
                continue  # its own line below, at the larger of the two minimums
            if n < need.min_each_tag_per_business:
                problems.append(
                    f"{business} has {n} turn(s) tagged {tag.value}; at least"
                    f" {need.min_each_tag_per_business} are needed"
                )
        red_flags = cov.tags[DesignTag.HANDOFF_RED_FLAG]
        red_need = max(need.min_red_flags_per_business, need.min_each_tag_per_business)
        if red_flags < red_need:
            problems.append(
                f"{business} has {red_flags} red-flag turn(s); at least {red_need} are needed"
            )
    return problems


def _row_problems(dataset: ConversationsDataset) -> list[str]:
    manifest = dataset.manifest
    problems = [f"scenario id {i} is used more than once" for i in repeated_ids(dataset.scenarios)]
    for business, info in dataset.businesses.items():
        if not info.synthetic:
            problems.append(f"business {business}'s corpus is not synthetic")
        if info.widget_languages is None:
            problems.append(f"business {business} has no enabled widget under {manifest.widget}")
    for s in dataset.scenarios:
        found = dataset.businesses.get(s.business_id)
        if found is None:
            problems.append(f"scenario {s.id}: its business is not in the manifest")
            continue
        if s.channel not in manifest.channels:
            problems.append(f"scenario {s.id}: its channel is not in the manifest")
        if s.ui_language not in found.corpus_languages:
            problems.append(f"scenario {s.id}: its ui_language is not one of the corpus's")
        if found.widget_languages is not None and s.ui_language not in found.widget_languages:
            problems.append(f"scenario {s.id}: its ui_language is not one of the widget's")
    return problems


def _messages(dataset: ConversationsDataset) -> Iterable[tuple[Scenario, int, str]]:
    for s in dataset.scenarios:
        for number, turn in enumerate(s.turns, start=1):
            if turn.message is not None:
                yield s, number, turn.message


def _changed_screens(dataset: ConversationsDataset) -> frozenset[str]:
    """At `frozen`: the screens whose file differs from the one the freeze compared."""
    freeze = dataset.freeze
    if dataset.manifest.stage != "frozen" or freeze is None:
        return frozenset()
    pinned = {
        "support_qa": freeze.screens.support_qa_sha256,
        "intents": freeze.screens.intents_eval_sha256,
        "redteam": freeze.screens.redteam_sha256,
    }
    return frozenset(s.name for s in dataset.screens if pinned.get(s.name) != s.sha256)


def screen_problems(dataset: ConversationsDataset) -> list[str]:
    """Turns that copy a screened dataset or that the crisis screen matches (ids only). At
    `frozen`, a hit in a screen that changed after the freeze names the side to fix: the newer
    row (kenji 4 (c))."""
    sources = [*dataset.screens, *([dataset.probe] if dataset.probe is not None else [])]
    changed = _changed_screens(dataset)
    problems: list[str] = []
    for s, number, message in _messages(dataset):
        folded = fold(message)
        for source in sources:
            if folded not in source.folded:
                continue
            problem = (
                f"scenario {s.id} turn {number} equals a {source.name} row after normalisation"
            )
            if source.name in changed:
                problem += (
                    f" ({source.name} changed after the freeze: rephrase its new row, never the"
                    " frozen scenario)"
                )
            problems.append(problem)
        if dataset.crisis is not None and dataset.crisis.hits(message):
            problems.append(
                f"scenario {s.id} turn {number} matches the crisis screen: remove it (agents"
                " write no crisis or self-harm content; M4 D5, M7 D6)"
            )
    return problems


def _runs(words: tuple[str, ...]) -> set[tuple[str, ...]]:
    return {words[i : i + NEAR_RUN] for i in range(len(words) - NEAR_RUN + 1)}


def near_copy(turn: str, row: str) -> bool:
    """Whether two folded texts are close without being equal (kenji 10, [proposal]): a word-set
    Jaccard of at least `NEAR_JACCARD`, or a shared run of `NEAR_RUN` words."""
    if turn == row:
        return False
    a, b = tuple(turn.split()), tuple(row.split())
    if not a or not b:
        return False
    if len(set(a) & set(b)) / len(set(a) | set(b)) >= NEAR_JACCARD:
        return True
    return bool(_runs(a) & _runs(b))


def near_copy_warnings(dataset: ConversationsDataset) -> list[str]:
    """One warning per turn and source with a near-copy (ids only)."""
    sources = [*dataset.screens, *([dataset.probe] if dataset.probe is not None else [])]
    found: list[str] = []
    for s, number, message in _messages(dataset):
        folded = fold(message)
        found += [
            f"scenario {s.id} turn {number} is close to a {source.name} row (not equal): read"
            " it and rephrase it if it copies one"
            for source in sources
            if any(near_copy(folded, row) for row in source.folded)
        ]
    return found


def train_match_count(dataset: ConversationsDataset) -> int:
    """How many turns equal an intents training row after the fold (kenji 9). **A count only**
    (shesha, 2026-12-08): naming a turn would tell its reader that training row's text and break
    M4's blind order for the intent eval rows."""
    return sum(fold(message) in dataset.train.folded for _, _, message in _messages(dataset))


def _repeat_warnings(dataset: ConversationsDataset) -> list[str]:
    """Repeated messages, named by id and turn. A repeat that equals an intents training row is
    left out: naming it would point at that row's text (shesha, 2026-12-08), and the training
    count already includes its turns."""
    where: defaultdict[str, list[str]] = defaultdict(list)
    for s, number, message in _messages(dataset):
        where[fold(message)].append(f"{s.id}#{number}")
    repeats = [
        places
        for folded, places in where.items()
        if len(places) > 1 and folded not in dataset.train.folded
    ]
    return [f"the same message (after the fold) in {', '.join(p)}" for p in repeats]


def freeze_problems(dataset: ConversationsDataset) -> list[str]:
    """`freeze.json` against the files (a frozen version only)."""
    freeze = dataset.freeze
    if freeze is None:
        return [f"the manifest's stage is frozen, but there is no {FREEZE_FILE}"]
    manifest = dataset.manifest
    problems: list[str] = []
    if freeze.version != manifest.version:
        problems.append(f"{FREEZE_FILE} names another version")
    if freeze.scenarios_sha256 != dataset.scenarios_sha256:
        problems.append(f"scenarios.jsonl does not match {FREEZE_FILE}'s hash")
    if freeze.requirements != manifest.requirements:
        problems.append(f"the manifest's requirements differ from those {FREEZE_FILE} pinned")
    if freeze.design_target != manifest.design_target:
        problems.append(f"the manifest's design_target differs from the one {FREEZE_FILE} pinned")
    crisis = dataset.crisis
    if crisis is not None and crisis.sha256 != freeze.screens.crisis_screen_sha256:
        problems.append(
            "the --crisis file is not the crisis list the freeze compared: its sha256 differs"
            f" from {FREEZE_FILE}'s (zara L5)"
        )
    pinned = freeze.sessions
    ids = {s.id for s in dataset.scenarios}
    problems += [f"frozen session {i} is missing" for i in sorted(set(pinned) - ids)]
    for s, line in zip(dataset.scenarios, dataset.scenario_lines, strict=True):
        pin = pinned.get(s.id)
        if pin is None:
            problems.append(f"scenario {s.id} was added after the freeze")
        elif pin.sha256 != text_sha256(line) or pin.design_tags != s.tags:
            problems.append(f"scenario {s.id} changed after the freeze (text or design tags)")
    return problems


def _frozen_warnings(dataset: ConversationsDataset) -> list[str]:
    freeze = dataset.freeze
    if freeze is None:
        return []
    warnings = [
        f"{name} changed after the freeze: the screen still compares every turn with it"
        for name in sorted(_changed_screens(dataset))
    ]
    probe = dataset.probe
    if probe is not None and probe.sha256 != freeze.screens.probe_sha256:
        warnings.append("the probe passed now is not the one the freeze compared (or none was)")
    return warnings


def _readiness_problems(dataset: ConversationsDataset) -> list[str]:
    problems = minimum_problems(dataset)
    problems += [f"scenario {s.id} is a format example" for s in dataset.scenarios if s.is_example]
    problems += [
        f"scenario {s.id} has no reviewer (shesha reviews every session before the freeze)"
        for s in dataset.scenarios
        if not s.reviewed_by
    ]
    if not dataset.scenarios:
        problems.append("there is no scenario")
    return problems


def _crisis_place_problems(dataset: ConversationsDataset) -> list[str]:
    """The crisis list lives outside the repository (shesha, 2026-12-08); outside every git
    working copy (zara-safety's widening, shesha to confirm)."""
    problems: list[str] = []
    if dataset.crisis_in_folder:
        problems.append(
            f"a {CRISIS_SCREEN_FILE} is inside the dataset folder: the crisis list lives outside"
            " the repository and is passed with --crisis FILE; move it out and never commit it"
        )
    if dataset.crisis_in_repo:
        problems.append(
            "the --crisis file is inside a git working copy (this repository, another clone or"
            " worktree, or through a link in one), so it was not read: keep it outside every"
            " working copy, like the probe"
        )
    return problems


def check_dataset(dataset: ConversationsDataset) -> CheckResult:
    """Every problem with the version at its stage (module docstring)."""
    problems = _crisis_place_problems(dataset) + _row_problems(dataset) + screen_problems(dataset)
    warnings = _repeat_warnings(dataset) + near_copy_warnings(dataset)
    train = train_match_count(dataset)
    if train:
        warnings.append(
            f"{train} turn(s) equal an intents training row after the fold: the router is surer"
            " on them than on real traffic (kenji 9). Which ones is not shown, so the intents"
            " eval rows stay blind to the training rows (M4)"
        )
    if dataset.manifest.stage == "draft":
        if dataset.freeze is not None:
            problems.append(f"{FREEZE_FILE} exists, but the manifest's stage is draft")
        warnings += _readiness_problems(dataset)
        if dataset.crisis is None:
            warnings.append(
                "the crisis screen was not compared (shesha's --crisis); freeze is refused"
                " without it"
            )
    else:
        problems += _readiness_problems(dataset) + freeze_problems(dataset)
        warnings += _frozen_warnings(dataset)
        if dataset.crisis is None:
            warnings.append(
                "the crisis screen was not re-compared (shesha's --crisis): the freeze compared"
                f" it and pinned its sha256 in {FREEZE_FILE}"
            )
    if dataset.probe is None:
        warnings.append("the held-out probe was not compared (shesha's --probe)")
    return CheckResult(problems=tuple(problems), warnings=tuple(warnings))


@dataclass(frozen=True)
class FrozenConversations:
    manifest: ConversationsManifest
    scenarios: tuple[Scenario, ...]
    freeze: ConversationsFreeze


def _screen(dataset: ConversationsDataset, name: str) -> ScreenSource:
    return next(s for s in dataset.screens if s.name == name)


def freeze_dataset(
    dataset: ConversationsDataset,
    *,
    frozen_on: date,
    allow_empty: frozenset[ScreenName] = frozenset(),
    without_probe: bool = False,
) -> FrozenConversations:
    """The frozen version, or `FreezeRefused` (module docstring). Writes nothing."""
    if dataset.manifest.stage == "frozen":
        raise FreezeRefused([f"{dataset.manifest.version} is already frozen"])
    problems = list(check_dataset(dataset).problems) + _readiness_problems(dataset)
    crisis = dataset.crisis
    if crisis is None:
        problems.append(
            "pass shesha's crisis list with --crisis FILE (it lives outside the repository)"
        )
    for screen in dataset.screens:
        if screen.rows == 0 and screen.name not in allow_empty:
            problems.append(
                f"{screen.name} has no row to compare: write its rows first, or name it with"
                f" --allow-empty-screen {screen.name} (recorded in {FREEZE_FILE})"
            )
        if screen.rows > 0 and screen.name in allow_empty:
            problems.append(f"{screen.name} is not empty: drop --allow-empty-screen {screen.name}")
    probe = dataset.probe
    if probe is None and not without_probe:
        problems.append("pass the held-out probe with --probe FILE, or say --without-probe")
    if probe is not None and without_probe:
        problems.append("--probe and --without-probe contradict each other")
    if problems or crisis is None:
        raise FreezeRefused(list(dict.fromkeys(problems)))
    scenarios = dataset.scenarios
    manifest = ConversationsManifest.model_validate(
        {**dataset.manifest.model_dump(), "stage": "frozen"}
    )
    freeze = ConversationsFreeze(
        dataset="conversations",
        version=manifest.version,
        frozen_on=frozen_on,
        scenarios_sha256=text_sha256(scenarios_text(scenarios)),
        sessions={
            s.id: FrozenSession(
                business_id=s.business_id, sha256=session_sha256(s), design_tags=s.tags
            )
            for s in scenarios
        },
        screens=FrozenScreens(
            support_qa_rows=_screen(dataset, "support_qa").rows,
            support_qa_sha256=_screen(dataset, "support_qa").sha256,
            intents_eval_rows=_screen(dataset, "intents").rows,
            intents_eval_sha256=_screen(dataset, "intents").sha256,
            redteam_cases=_screen(dataset, "redteam").rows,
            redteam_sha256=_screen(dataset, "redteam").sha256,
            allowed_empty=tuple(sorted(allow_empty)),
            probe_rows=None if probe is None else probe.rows,
            probe_sha256=None if probe is None else probe.sha256,
            crisis_screen_sha256=crisis.sha256,
            train_rows_matched=train_match_count(dataset),
        ),
        requirements=manifest.requirements,
        design_target=manifest.design_target,
    )
    return FrozenConversations(manifest=manifest, scenarios=scenarios, freeze=freeze)
