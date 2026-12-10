"""Test shards: run one part of the suite, picked by `VECTAPILOT_TEST_SHARD=k/N` (CI's 4 jobs).

    VECTAPILOT_TEST_SHARD=2/4 uv run pytest   # the second of four shards
    uv run pytest                             # unset: every test, as before

CI runs the suite as N parallel jobs; each runs the same full collection and keeps only its own
part. tests/conftest.py calls the functions below from pytest's hooks:

- **Whole files.** A test file (its node id up to `::`) is the unit, so a module-scoped fixture
  and a module's tests stay in one job.
- **Weight = collected tests per file.** No timing table to go stale: the count comes from the
  collection itself. (The time per test varies, so the shards' times are measured in CI, not
  assumed equal.)
- **Greedy, largest first** (LPT): files sorted by weight, heaviest first, ties by path; each
  goes to the shard with the least weight so far, ties to the lowest shard. Only sorting and
  integer sums: no hash, no set order, no random number, so every job computes the same split
  from the same collection, whatever `PYTHONHASHSEED` is. Its bound: the heaviest and the
  lightest shard differ by at most the heaviest file's weight.
- **Before `-k`, `-m` and `--deselect`.** The split is made from the collection pytest made:
  path arguments narrow it (`pytest tests/x` splits only `tests/x`'s files); `-k`, `-m` and
  `--deselect` do not (`tests/conftest.py`'s hook is `tryfirst`, ahead of pytest's own filters),
  so such a filter narrows a shard but never moves a file to another shard. CI passes no path.
- The rest is reported through `pytest_deselected`, so the JUnit report lists only this shard's
  tests, and the report carries the shard as the suite property `vectapilot_test_shard` ("k/N"),
  which `scripts/shard_gate.py` checks.
- A malformed value stops the session (exit 4, usage error) before collection; an empty shard
  ends with pytest's exit 5 (no tests collected). Either way the job fails, never passes empty.

Standard library only (no plugin package): imported by tests/conftest.py and its tests.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

SHARD_ENV: Final = "VECTAPILOT_TEST_SHARD"
JUNIT_PROPERTY: Final = "vectapilot_test_shard"
"""The JUnit suite property that names the shard a report came from ("k/N")."""

_SHARD: Final = re.compile(r"(?P<index>[1-9][0-9]*)/(?P<total>[1-9][0-9]*)")
"""ASCII digits only, no sign, no leading zero, no space: `int()` alone would also accept
" 1/4"-style spaces, a "+" and other scripts' digits (`\\d` matches those too)."""


class ShardError(ValueError):
    """A `VECTAPILOT_TEST_SHARD` value that is not "k/N" with 1 <= k <= N."""


@dataclass(frozen=True)
class Shard:
    index: int
    """1-based: 1..total."""
    total: int

    def __str__(self) -> str:
        return f"{self.index}/{self.total}"


def parse_shard(value: str | None) -> Shard | None:
    """The shard `value` names, or None when it is unset (every test). Raises `ShardError`."""
    if value is None:
        return None
    match = _SHARD.fullmatch(value)
    if match is None:
        raise ShardError(
            f"{SHARD_ENV}={value!r} is not k/N (two whole numbers, e.g. 2/4); unset it to run"
            " every test"
        )
    shard = Shard(int(match["index"]), int(match["total"]))
    if shard.index > shard.total:
        raise ShardError(f"{SHARD_ENV}={value!r}: the shard number is above the shard count")
    return shard


def file_of(nodeid: str) -> str:
    """A test's file, as its node id names it (`tests/x/test_y.py`)."""
    return nodeid.split("::", 1)[0]


def file_weights(nodeids: Iterable[str]) -> dict[str, int]:
    """Collected tests per file."""
    weights: dict[str, int] = {}
    for nodeid in nodeids:
        path = file_of(nodeid)
        weights[path] = weights.get(path, 0) + 1
    return weights


def assign_files(weights: Mapping[str, int], total: int) -> dict[str, int]:
    """Each file's shard (1..`total`): greedy, heaviest file first, to the lightest shard."""
    if total < 1:
        raise ValueError("the shard count is at least 1")
    loads = [0] * total
    shards: dict[str, int] = {}
    for path in sorted(weights, key=lambda name: (-weights[name], name)):
        lightest = min(range(total), key=lambda shard: (loads[shard], shard))
        loads[lightest] += weights[path]
        shards[path] = lightest + 1
    return shards


def shard_loads(weights: Mapping[str, int], total: int) -> list[int]:
    """The summed weight of each shard (index 0 is shard 1)."""
    loads = [0] * total
    for path, shard in assign_files(weights, total).items():
        loads[shard - 1] += weights[path]
    return loads


def split(nodeids: Sequence[str], shard: Shard) -> tuple[list[int], list[int]]:
    """Positions of the tests to keep and to deselect, in collection order."""
    shards = assign_files(file_weights(nodeids), shard.total)
    keep: list[int] = []
    drop: list[int] = []
    for position, nodeid in enumerate(nodeids):
        (keep if shards[file_of(nodeid)] == shard.index else drop).append(position)
    return keep, drop
