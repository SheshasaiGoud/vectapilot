"""Reading the convoeval driver's `trace-join.jsonl` (M9 PR 9 gate, kenji 5): untrusted input.

The driver (`convoeval.driver.JoinLine`) writes one line per sent turn that got an `X-Trace-Id`:
the business, the scenario id, the step (`turn`), the turn number, the design tag and the trace
id. The file is git-ignored; the ops report joins it to the window's stored traces
(`tags.tag_section`) so latency can be given per design tag before the spans' weekly purge.

**Read as untrusted** (rule 5): a closed, strict model (`JoinEntry`: no extra field, no coercion,
the tag from the closed `DesignTag` set, a W3C trace id); the file is capped at `MAX_JOIN_BYTES`
before it is parsed; a line that does not parse, a line for another business than `--business`
and a line repeating an earlier trace id each refuse the whole file (`JoinFileError`), naming the
line number only, never its content or the path. Blank lines are skipped; a file without a line
is refused (an aggregate over nothing says nothing).
"""

from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vectapilot_api.convoeval.scenarios import MAX_TURNS, DesignTag
from vectapilot_api.gateway.types import BusinessId, Slug, TraceId
from vectapilot_api.opsreport.tags import TaggedTrace, TagJoin

MAX_JOIN_BYTES: Final = 1_048_576
"""1 MiB [proposal; a bound, not a measurement]: v0.1 sends at most 50 sessions x 12 turns, about
600 lines of about 200 bytes each, so the cap leaves room for later versions and stops a wrong
file before it is parsed."""
TAG_ORDER: Final = tuple(tag.value for tag in DesignTag)
"""The report's tag order: `DesignTag`'s, the closed set the freeze pins."""


class JoinFileError(ValueError):
    """The join file cannot be used. The message names a line number or a rule, never a value."""


class JoinEntry(BaseModel):
    """One line of `trace-join.jsonl`, exactly as `convoeval.driver.JoinLine` writes it (a test
    compares the two models' fields)."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    business_id: BusinessId
    scenario_id: Slug
    step: Literal["turn"]
    turn_index: int = Field(ge=1, le=MAX_TURNS)
    tag: DesignTag
    trace_id: TraceId


def parse_join(data: bytes, business_id: str) -> tuple[JoinEntry, ...]:
    """The file's entries, in file order (module docstring for every refusal)."""
    if len(data) > MAX_JOIN_BYTES:
        raise JoinFileError(f"the --join file is larger than {MAX_JOIN_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise JoinFileError("the --join file is not UTF-8") from None
    entries: list[JoinEntry] = []
    seen: set[str] = set()
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            entry = JoinEntry.model_validate_json(line)
        except ValidationError:
            raise JoinFileError(f"--join line {number} is not a join line") from None
        if entry.business_id != business_id:
            raise JoinFileError(f"--join line {number} is for another business than --business")
        if entry.trace_id in seen:
            raise JoinFileError(f"--join line {number} repeats an earlier line's trace id")
        seen.add(entry.trace_id)
        entries.append(entry)
    if not entries:
        raise JoinFileError("the --join file has no line")
    return tuple(entries)


def read_join(path: Path, business_id: str) -> tuple[JoinEntry, ...]:
    """`parse_join` over a file, reading at most one byte past the cap."""
    if not path.is_file():
        raise JoinFileError("the --join file is missing or not a file")
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_JOIN_BYTES + 1)
    except OSError:
        raise JoinFileError("the --join file cannot be read") from None
    return parse_join(data, business_id)


def tag_join(entries: tuple[JoinEntry, ...]) -> TagJoin:
    """What the report needs of the entries: each one's tag and trace id, and the tag order."""
    return TagJoin(
        traces=tuple(TaggedTrace(tag=e.tag.value, trace_id=e.trace_id) for e in entries),
        tag_order=TAG_ORDER,
    )
