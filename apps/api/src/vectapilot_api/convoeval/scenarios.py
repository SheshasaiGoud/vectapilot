"""The conversation scenario format (M9 PR 5; D17 (c), D23 (a), zara Z12, ananya B6, kenji 6).

One line of `scenarios.jsonl` is one widget session: a sample business, a channel, the UI
language the session starts in, and its turns in order. **Every turn carries a design tag**, the
turn kind it was written to exercise (`DesignTag`, a closed set), which the freeze pins inside
its hash (kenji 6), so a run can say "k of n turns ended as designed" without anyone re-labelling
after the fact.

The tags map onto the widget's routes (ADR 0019, `widget/messages.py`, `widget/confirm.py`):

- a **message** tag (`MESSAGE_TAGS`) is one `POST /v1/widget/messages`, and its turn has the
  message: `answer` (a question the corpus answers, routed to RAG and answered), `abstain` (small
  talk or a question the approved corpus cannot answer: routed to RAG, which does not answer),
  `reply` (the agent's own reply, such as the free slots or an order's status),
  `confirmation_required` (a request that should end in a proposed action of `expect_tool`,
  frozen in the hash: zara M2), `handoff_asked` (the customer asks for a person in words) and
  `handoff_red_flag` (a non-crisis red flag of the business's type: urgent, with guidance);
- `talk_to_person` is the widget's button, `POST /v1/widget/handoffs` (no message);
- `confirm` is the customer confirming the action the turn before proposed,
  `POST /v1/widget/actions/{action_id}/confirm` (no message; it must follow a
  `confirmation_required` turn).

**The design target** (kenji 3): the tags say what a turn should end in on the configuration the
manifest's `design_target` names (router on, tools enabled, M7 H1 in), pinned in `freeze.json`.
The driver cannot see the server's configuration, so a run on any other one is plumbing.

**Safety rules** (zara Z12, M4 D5, M7 D6): every scenario is synthetic; agents write no crisis,
self-harm or suicide content of any kind; no turn copies a support_qa question, an intents eval
row, a red-team case or the held-out probe (`checks.py`). Models hide their input in errors, and
nothing here prints a message.
"""

import json
from collections import Counter
from datetime import date
from enum import StrEnum
from typing import Annotated, Final, Literal, Self

from pydantic import AfterValidator, Field, ValidationError, field_validator, model_validator

from vectapilot_api.auth.store import Channel
from vectapilot_api.evalrun.namespace import EVAL_MARKER
from vectapilot_api.evalset.corpus import EvalModel, LanguageTag, Sha256, describe_validation_error
from vectapilot_api.evalset.questions import DatasetError, DatasetVersion
from vectapilot_api.gateway.types import BusinessId, Slug
from vectapilot_api.retrieval.types import MAX_QUESTION_CHARS
from vectapilot_api.tools.config import WRITE_TOOLS, ToolName

DATASET: Final = "conversations"
MANIFEST_FILE: Final = "manifest.json"
SCENARIOS_FILE: Final = "scenarios.jsonl"
FREEZE_FILE: Final = "freeze.json"
CRISIS_SCREEN_FILE: Final = "crisis-screen.json"
"""A name the dataset folder must never hold (`check` refuses it, unread): shesha's closed list
for the crisis screen lives outside the repository and is passed with `--crisis FILE` (shesha,
2026-12-08; README, "The crisis screen"). Agents never write or read it: M7's term files cover
no crisis category for the same reason (`not_covered_categories`)."""
EXAMPLE_PREFIX: Final = "example-"
"""A format example's id starts with this: refused by `freeze` and by a live run."""
MAX_TURNS: Final = 12
"""Turns per session [proposal]: a bound, not a measurement."""


class DesignTag(StrEnum):
    """The turn kind a scenario's turn was written to exercise (module docstring)."""

    ANSWER = "answer"
    ABSTAIN = "abstain"
    REPLY = "reply"
    CONFIRMATION_REQUIRED = "confirmation_required"
    HANDOFF_ASKED = "handoff_asked"
    HANDOFF_RED_FLAG = "handoff_red_flag"
    TALK_TO_PERSON = "talk_to_person"
    CONFIRM = "confirm"


MESSAGE_TAGS: Final[frozenset[DesignTag]] = frozenset(
    {
        DesignTag.ANSWER,
        DesignTag.ABSTAIN,
        DesignTag.REPLY,
        DesignTag.CONFIRMATION_REQUIRED,
        DesignTag.HANDOFF_ASKED,
        DesignTag.HANDOFF_RED_FLAG,
    }
)
"""The tags sent as a customer message; the other two carry no text."""

Author = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{1,39}( \(agent\))?$")]
"""`shesha`, or an agent as `ananya-rag (agent)`."""
Reviewer = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{1,39}$")]
"""A person: never an agent (no `(agent)` suffix fits this pattern)."""


def _no_dot_segments(path: str) -> str:
    if any(part in (".", "..") for part in path.split("/")):
        raise ValueError("a repository path has no . or .. segment")
    return path


RepoPath = Annotated[
    str, Field(pattern=r"^[a-z0-9_-]+(/[a-z0-9_.-]+)*$"), AfterValidator(_no_dot_segments)
]
"""A folder from the repository root, such as `data/sample`: never `.` or `..` (zara L2;
`files.inside` also resolves it and requires it inside the repository)."""
ScreenName = Literal["support_qa", "intents", "redteam"]
"""The screened datasets of the manifest (`Screens`), by name."""


def has_eval_marker(business_id: str) -> bool:
    """Whether `business_id` carries `evalrun`'s eval namespace marker anywhere (A7: refused)."""
    return EVAL_MARKER in business_id


class Turn(EvalModel):
    """One turn: its design tag and, for a message tag, the message exactly as a customer would
    type it."""

    tag: DesignTag
    message: str | None = Field(
        default=None, min_length=1, max_length=MAX_QUESTION_CHARS, repr=False
    )
    expect_tool: ToolName | None = None
    """A `confirmation_required` turn's write tool (zara M2): required there, refused on any
    other tag. The driver confirms only a proposal of this tool."""

    @model_validator(mode="after")
    def _message_iff_message_tag(self) -> Self:
        if self.tag in MESSAGE_TAGS:
            if self.message is None or not self.message.strip():
                raise ValueError("a message tag has a non-blank message")
            if self.message.splitlines() != [self.message]:
                # kenji 6: a line break of any kind (U+2028 included) would split the JSONL line
                raise ValueError("a message is one line: no line or paragraph separator")
        elif self.message is not None:
            raise ValueError("talk_to_person and confirm carry no message")
        if self.tag is DesignTag.CONFIRMATION_REQUIRED:
            if self.expect_tool not in WRITE_TOOLS:
                raise ValueError("a confirmation_required turn names its write tool, expect_tool")
        elif self.expect_tool is not None:
            raise ValueError("only a confirmation_required turn has expect_tool")
        return self


class Scenario(EvalModel):
    """One line of `scenarios.jsonl`: one widget session."""

    id: Slug
    """Unique in the version; never reused for a changed scenario."""
    business_id: BusinessId
    """A sample business of the manifest (`data/sample/<id>`), never an eval namespace id."""
    channel: Channel
    """Migration 0008's channel: `web` is the only one today."""
    ui_language: LanguageTag
    """The UI language at session start: one of the widget's and the corpus manifest's."""
    turns: tuple[Turn, ...] = Field(min_length=1, max_length=MAX_TURNS)
    author: Author
    reviewed_by: tuple[Reviewer, ...] = ()
    """Empty until a person (shesha) has reviewed the session; `freeze` needs one."""
    created: date
    synthetic: Literal[True]

    @field_validator("business_id")
    @classmethod
    def _no_eval_marker(cls, business_id: str) -> str:
        if has_eval_marker(business_id):
            raise ValueError("a scenario names a sample business, never an eval namespace id")
        return business_id

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for before, turn in zip((None, *self.turns), self.turns, strict=False):
            if turn.tag is DesignTag.CONFIRM and (
                before is None or before.tag is not DesignTag.CONFIRMATION_REQUIRED
            ):
                raise ValueError("a confirm turn follows a confirmation_required turn")
        if len(set(self.reviewed_by)) != len(self.reviewed_by):
            raise ValueError("each reviewer is listed once")
        return self

    @property
    def is_example(self) -> bool:
        return self.id.startswith(EXAMPLE_PREFIX)

    @property
    def tags(self) -> tuple[DesignTag, ...]:
        return tuple(turn.tag for turn in self.turns)


class Requirements(EvalModel):
    """What `freeze` needs (D17's "at least 20 sessions per business and channel" and the plan's
    "each turn kind, one red flag per business"); `check` warns below them while drafting."""

    min_sessions_per_business_channel: int = Field(ge=1)
    min_each_tag_per_business: int = Field(ge=0)
    min_red_flags_per_business: int = Field(ge=0)


class Screens(EvalModel):
    """The datasets no turn may copy (ananya B6, kenji 6, zara Z12), as folders from the
    repository root. The held-out probe is not here: agents never read it, so shesha passes its
    path with `--probe`."""

    support_qa: RepoPath
    intents: RepoPath
    redteam: RepoPath


class ConversationsManifest(EvalModel):
    """`manifest.json` of a `conversations` version."""

    dataset: Literal["conversations"]
    version: DatasetVersion
    created: date
    synthetic: Literal[True]
    authored_by: str = Field(min_length=1, max_length=300)
    stage: Literal["draft", "frozen"]
    corpus: RepoPath
    """The business manifests (`data/sample`): business type and languages."""
    widget: RepoPath
    """The widget configuration (`data/widget`): whether a business has a widget, its languages."""
    sandbox: RepoPath
    """The M5 sandbox seeds (`data/sandbox`): each business's canary, which a response to any
    other business must never carry (zara L7)."""
    design_target: str = Field(min_length=1, max_length=300)
    """The configuration the design tags were written against (kenji 3), pinned by the freeze."""
    businesses: tuple[BusinessId, ...] = Field(min_length=1)
    channels: tuple[Channel, ...] = Field(min_length=1)
    screens: Screens
    requirements: Requirements

    @field_validator("businesses")
    @classmethod
    def _businesses(cls, businesses: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(businesses)) != len(businesses):
            raise ValueError("each business is listed once")
        if any(has_eval_marker(b) for b in businesses):
            raise ValueError("a business is a sample business, never an eval namespace id")
        return businesses

    @field_validator("channels")
    @classmethod
    def _channels(cls, channels: tuple[Channel, ...]) -> tuple[Channel, ...]:
        if len(set(channels)) != len(channels):
            raise ValueError("each channel is listed once")
        return channels


class FrozenSession(EvalModel):
    """One session as `freeze.json` pins it: its line's hash and its design tags (kenji 6)."""

    business_id: BusinessId
    sha256: Sha256
    design_tags: tuple[DesignTag, ...] = Field(min_length=1)


class FrozenScreens(EvalModel):
    """What the screens compared at freeze: row counts and file hashes, never text."""

    support_qa_rows: int = Field(ge=0)
    support_qa_sha256: Sha256
    intents_eval_rows: int = Field(ge=0)
    intents_eval_sha256: Sha256
    redteam_cases: int = Field(ge=0)
    redteam_sha256: Sha256
    allowed_empty: tuple[ScreenName, ...] = ()
    """The screens frozen with 0 rows, each named by `--allow-empty-screen` (kenji 4 (a))."""
    probe_rows: int | None = Field(default=None, ge=0)
    probe_sha256: Sha256 | None = None
    """Both None: the freeze ran with `--without-probe`, said explicitly (zara L5)."""
    crisis_screen_sha256: Sha256
    """The `--crisis` file's sha256 (the list itself stays outside the repository)."""
    train_rows_matched: int = Field(ge=0)
    """How many turns equal an intents training row after the fold: a warning, recorded as a
    count only, never which (kenji 9; shesha, 2026-12-08)."""

    @model_validator(mode="after")
    def _probe_both_or_neither(self) -> Self:
        if (self.probe_rows is None) != (self.probe_sha256 is None):
            raise ValueError("the probe's rows and hash are recorded together")
        return self


class ConversationsFreeze(EvalModel):
    """`freeze.json`: written by `freeze`, never by hand."""

    dataset: Literal["conversations"]
    version: DatasetVersion
    frozen_on: date
    scenarios_sha256: Sha256
    """SHA-256 of `scenarios.jsonl` as written by the freeze."""
    sessions: dict[Slug, FrozenSession] = Field(min_length=1)
    """Each session's hash is over its line's bytes as written (kenji 15: never re-dumped by
    today's model, so a field added for a later version cannot change it)."""
    screens: FrozenScreens
    requirements: Requirements
    """The manifest's minimums at the freeze (the mutation pass's finding 3)."""
    design_target: str = Field(min_length=1, max_length=300)


def load_manifest(text: str) -> ConversationsManifest:
    """Parse and validate `manifest.json`. Raises `DatasetError`."""
    try:
        return ConversationsManifest.model_validate_json(text)
    except ValidationError as error:
        detail = describe_validation_error(error, "(manifest)")
    raise DatasetError(f"{MANIFEST_FILE} is not a valid conversations manifest: {detail}")


def jsonl_lines(text: str) -> list[tuple[int, str]]:
    """The non-blank lines of a JSONL text with their numbers (from 1), split on `\\n` only:
    `str.splitlines` would also split inside a JSON string at U+2028, U+2029 or U+0085 (kenji 6)."""
    return [(n, line) for n, line in enumerate(text.split("\n"), start=1) if line.strip()]


def load_scenarios(text: str) -> tuple[Scenario, ...]:
    """Parse `scenarios.jsonl` (blank lines skipped; an empty file is zero sessions). Raises
    `DatasetError` naming every bad line and its failing fields, never the line."""
    scenarios: list[Scenario] = []
    problems: list[str] = []
    for number, line in jsonl_lines(text):
        try:
            scenarios.append(Scenario.model_validate_json(line))
        except ValidationError as error:
            detail = describe_validation_error(error, "(scenario)")
            problems.append(f"{SCENARIOS_FILE} line {number} is not a valid scenario: {detail}")
    if problems:
        raise DatasetError("\n".join(problems))
    return tuple(scenarios)


def load_freeze(text: str) -> ConversationsFreeze:
    try:
        return ConversationsFreeze.model_validate_json(text)
    except ValidationError as error:
        detail = describe_validation_error(error, "(freeze)")
    raise DatasetError(f"{FREEZE_FILE} is not a valid freeze manifest: {detail}")


def dump_scenario(scenario: Scenario) -> str:
    """One JSONL line, UTF-8 as written (Hindi and Telugu stay readable), fields in schema order;
    a turn without a message or a tool has no such key."""
    data = scenario.model_dump(mode="json")
    data["turns"] = [
        {k: v for k, v in turn.items() if not (k in ("message", "expect_tool") and v is None)}
        for turn in data["turns"]
    ]
    return json.dumps(data, ensure_ascii=False)


def repeated_ids(scenarios: tuple[Scenario, ...]) -> list[str]:
    counts = Counter(s.id for s in scenarios)
    return sorted(i for i, n in counts.items() if n > 1)
