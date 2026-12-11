"""Docker's `.dockerignore` rules in Python, so the build context is testable without Docker.

A port of the two pieces BuildKit uses, read 2026-12-11 by sofia-frontend from their sources:
- `github.com/moby/patternmatcher`, `ignorefile/ignorefile.go` `ReadAll` (a line starting with
  `#` is a comment, checked before trimming; blank lines skipped; `!` marks a re-include; each
  pattern cleaned like Go's `filepath.Clean` and a leading `/` dropped), and `patternmatcher.go`
  `New`, `Pattern.compile`, `Pattern.match` and `MatchesOrParentMatches`: the last matching
  line decides, a line matches a path or any of its parent folders, `*` and `?` never cross a
  `/`, `**` crosses any number of folders, and `.+()|{}$` are literal.
- `github.com/tonistiigi/fsutil`, `filter.go`: BuildKit's walker skips an excluded folder
  without looking inside only when no re-include could match within it, and turns that shortcut
  off as soon as a re-include holds a glob (our `!data/sample/*/manifest.json` does). So the
  context is exactly the set of files this per-file rule keeps.

Only the Linux separator (`/`) is modelled: CI builds on Linux.
"""

import posixpath
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Final

ESCAPED: Final = frozenset(".+()|{}$")
"""`shouldEscape`: regexp characters that are literal in a pattern."""


class Kind(Enum):
    EXACT = "exact"
    PREFIX = "prefix"
    SUFFIX = "suffix"
    REGEXP = "regexp"


def go_clean(path: str) -> str:
    """Go's `filepath.Clean` for `/` paths: `posixpath.normpath`, except that Go also folds a
    leading `//` into one `/` (POSIX keeps it) and cleans an empty path to `.`."""
    cleaned = posixpath.normpath(path) if path else "."
    return "/" + cleaned.lstrip("/") if cleaned.startswith("//") else cleaned


def compile_pattern(pattern: str) -> tuple[Kind, re.Pattern[str] | None]:
    """`Pattern.compile`, one scanner step per loop turn (`i` counts turns, as in Go)."""
    regex = "^"
    kind = Kind.EXACT
    position = 0
    turn = 0
    while position < len(pattern):
        char = pattern[position]
        position += 1
        if char == "*":
            if position < len(pattern) and pattern[position] == "*":
                position += 1  # "**"
                if position < len(pattern) and pattern[position] == "/":
                    position += 1  # "**/" is read as "**"
                if position == len(pattern):
                    if kind is Kind.EXACT:
                        kind = Kind.PREFIX
                    else:
                        regex += ".*"
                        kind = Kind.REGEXP
                else:
                    regex += "(.*/)?"
                    kind = Kind.REGEXP
                if turn == 0:
                    kind = Kind.SUFFIX
            else:
                regex += "[^/]*"
                kind = Kind.REGEXP
        elif char == "?":
            regex += "[^/]"
            kind = Kind.REGEXP
        elif char in ESCAPED:
            regex += "\\" + char
        elif char == "\\":
            if position < len(pattern):
                regex += "\\" + pattern[position]
                position += 1
                kind = Kind.REGEXP
            else:
                regex += "\\"  # Go appends one backslash (a pattern error once compiled)
        elif char in "[]":
            regex += char
            kind = Kind.REGEXP
        else:
            regex += char
        turn += 1
    if kind is Kind.REGEXP:
        return kind, re.compile(regex + r"\Z")
    return kind, None


@dataclass(frozen=True)
class Rule:
    """One pattern line. `reinclude` is Go's `exclusion` (a `!` line)."""

    pattern: str
    reinclude: bool
    kind: Kind = field(init=False)
    regex: re.Pattern[str] | None = field(init=False)

    def __post_init__(self) -> None:
        kind, regex = compile_pattern(self.pattern)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "regex", regex)

    def matches(self, path: str) -> bool:
        """`Pattern.match`."""
        if self.kind is Kind.EXACT:
            return path == self.pattern
        if self.kind is Kind.PREFIX:
            return path.startswith(self.pattern[:-2])
        if self.kind is Kind.SUFFIX:
            suffix = self.pattern[2:]
            return path.endswith(suffix) or (suffix[:1] == "/" and path == suffix[1:])
        assert self.regex is not None
        return self.regex.match(path) is not None


def read_rules(text: str) -> list[Rule]:
    """`ReadAll` (one line per pattern, as written) followed by `New`."""
    rules: list[Rule] = []
    for number, raw in enumerate(text.splitlines()):
        line = raw.removeprefix("﻿") if number == 0 else raw
        if line.startswith("#"):
            continue
        pattern = line.strip()
        if not pattern:
            continue
        reinclude = pattern.startswith("!")
        if reinclude:
            pattern = pattern[1:].strip()
        if pattern:
            pattern = go_clean(pattern)
            if len(pattern) > 1 and pattern.startswith("/"):
                pattern = pattern[1:]
        if not pattern:
            raise ValueError('illegal exclusion pattern: "!"')  # `New`'s refusal
        # `New` cleans again; the `!` was split off above, so this is the same pattern.
        rules.append(Rule(go_clean(pattern), reinclude))
    return rules


def excluded(rules: list[Rule], path: str) -> bool:
    """`MatchesOrParentMatches`: True when `path` (relative, `/`-separated) stays out."""
    matched = False
    parent = posixpath.dirname(path) or "."
    parents = parent.split("/")
    for rule in rules:
        if rule.reinclude != matched:
            continue  # cannot change the outcome
        match = rule.matches(path)
        if not match and parent != ".":
            match = any(rule.matches("/".join(parents[: i + 1])) for i in range(len(parents)))
        if match:
            matched = not rule.reinclude
    return matched


def in_context(rules: list[Rule], path: str) -> bool:
    return not excluded(rules, path)
