"""Per-business day's budgets from configuration, checked against the provider's monthly limit (M10
PR 10; ADR 0021 D4 (a), D17 (a); ADR 0018 §8).

Folder layout (`VECTAPILOT_SPEND_CONFIG_DIR`, `data/spend/` in the repo)::

    <dir>/README.md                        optional, ignored
    <dir>/businesses/<business_id>.json    one business's day's budget

A file (`SpendFile`) names its business, says whether it is synthetic, and gives
`daily_budget_usd` **as a string** of dollars with at most 6 decimal places (`"0.50"`): never a
JSON number, which every JSON parser may read as a float. It becomes integer micro-USD for Redis
(`limits.micro_usd`, rounded up; at 6 decimal places that is exact).

**Rules** (`load_spend_dir`; any break stops startup with `SpendConfigError`, whose message names
the file, the location and the rule, never a value):

- every value is above zero and at most the platform's maximum per business,
  `guard_budget_usd_per_business_per_day` (rule 9: each business its own cap, the platform's caps
  them all);
- every business a guarded route or a widget serves has a file (`require_every_business`): a
  business without one could reserve nothing, so every message would hand off as `budget`;
- the sum of every file's value x 31 (the longest month) is at most
  `provider_monthly_limit_usd`, the workspace limit shesha typed (`require_within_limit`), in
  `Decimal` throughout, so the businesses' own caps stop before the provider's would;
- a key may appear once per object (zara's PR 10 review, N1): Python's JSON reader would keep the
  last of two `daily_budget_usd` keys, so a file that reads as one value to a reviewer could
  carry another; a duplicate is refused instead.

Production refuses a folder with any `synthetic: true` file (`deployed.require_spend_controls`,
S3): `SpendBudgets.synthetic` keeps which businesses' files say so.

Without the folder nothing here runs and every business gets the platform's value, as before
(`limits.LimitPolicy.budgets` is None). Files only: no database, no Redis. Nothing here logs.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from vectapilot_api.db import InvalidBusinessId, parse_business_id
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.config import describe_validation_error
from vectapilot_api.guards.limits import micro_usd
from vectapilot_api.tools.config import SingleLine

README: Final = "README.md"
BUSINESSES: Final = "businesses"
JSON_SUFFIX: Final = ".json"
MAX_FILE_BYTES: Final = 4 * 1024
"""A bound, not a measurement: a spend file is about 200 bytes."""
REVIEW_MAX: Final = 200
DAYS_PER_MONTH_MAX: Final = 31
"""The longest month: the sum check's multiplier (D17 (a))."""
USD_PATTERN: Final = r"^(0|[1-9][0-9]{0,5})(\.[0-9]{1,6})?$"
"""Dollars as a string: no sign, no exponent, at most 6 decimal places (one micro-USD)."""

SPEND_OVER_LIMIT: Final = (
    "the per-business day's budgets (VECTAPILOT_SPEND_CONFIG_DIR) x {days} exceed"
    " provider_monthly_limit_usd (VECTAPILOT_PROVIDER_MONTHLY_LIMIT_USD): lower a business's"
    " daily_budget_usd, or raise the provider's monthly limit first and then this setting"
)
"""The sum check's refusal. Fixed text: settings and the rule, never an amount."""
SPEND_FILE_MISSING: Final = (
    "{count} business(es) served by a guarded route or a widget have no spend file"
    " (VECTAPILOT_SPEND_CONFIG_DIR, businesses/<business_id>.json)"
)
"""A served business without a file. Fixed text and a count, never a business id."""


class SpendConfigError(ValueError):
    """The spend configuration cannot be used (module docstring). Fixed text."""


class SpendFile(BaseModel):
    """One business's day's budget (module docstring)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    business_id: BusinessId
    synthetic: bool
    review: Annotated[SingleLine, Field(max_length=REVIEW_MAX)]
    daily_budget_usd: Annotated[str, Field(pattern=USD_PATTERN)]

    @field_validator("daily_budget_usd")
    @classmethod
    def _above_zero(cls, value: str) -> str:
        if Decimal(value) <= 0:
            raise ValueError("daily_budget_usd must be above zero")
        return value

    def daily_usd(self) -> Decimal:
        return Decimal(self.daily_budget_usd)


@dataclass(frozen=True, slots=True)
class SpendBudgets:
    """Every configured business's day's budget, in dollars (read-only)."""

    daily_usd: Mapping[BusinessId, Decimal]
    synthetic: frozenset[BusinessId] = field(default_factory=frozenset)
    """The businesses whose file says `synthetic: true` (S3: production refuses any)."""

    def micro_usd(self) -> Mapping[str, int]:
        """The same in integer micro-USD, for `limits.LimitPolicy.budgets`."""
        return MappingProxyType(
            {business_id: micro_usd(usd) for business_id, usd in self.daily_usd.items()}
        )

    def monthly_worst_case_usd(self) -> Decimal:
        """Every business spending its whole budget every day of the longest month."""
        return sum(self.daily_usd.values(), Decimal(0)) * DAYS_PER_MONTH_MAX


def _read(path: Path, where: str) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        raise SpendConfigError(f"{where} cannot be read") from None
    if len(data) > MAX_FILE_BYTES:
        raise SpendConfigError(f"{where} is larger than {MAX_FILE_BYTES} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise SpendConfigError(f"{where} is not UTF-8") from None


class _DuplicateKey(Exception):
    """A JSON object names one key twice (N1). Internal: becomes `SpendConfigError`."""


def _refuse_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise _DuplicateKey
    return dict(pairs)


def parse_spend_file(text: str, where: str) -> SpendFile:
    """`text` as a `SpendFile`, or `SpendConfigError` naming `where` and the locations. A key
    named twice in one object is refused first (module docstring, N1); text that is not JSON at
    all is left to Pydantic's own error."""
    duplicate = False
    try:
        json.loads(text, object_pairs_hook=_refuse_duplicates)
    except _DuplicateKey:
        duplicate = True
    except ValueError:  # not JSON (JSONDecodeError): Pydantic below names the location
        pass
    if duplicate:  # outside `except`: nothing chained
        raise SpendConfigError(f"{where} names a key twice in one object")
    try:
        return SpendFile.model_validate_json(text)
    except ValidationError as error:
        detail = describe_validation_error(error)
    raise SpendConfigError(f"{where} is not a valid spend file: {detail}")


def load_spend_dir(directory: Path, *, platform_max_usd: Decimal) -> SpendBudgets:
    """The whole folder, read and validated against the platform's maximum (module docstring)."""
    if not directory.is_dir():
        raise SpendConfigError(
            "the spend configuration folder (VECTAPILOT_SPEND_CONFIG_DIR) is missing"
        )
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith(".") or (entry.name == README and entry.is_file()):
            continue
        if entry.name != BUSINESSES or not entry.is_dir():
            raise SpendConfigError(
                f"unexpected entry {entry.name!r} in the spend configuration folder"
            )
    folder = directory / BUSINESSES
    if not folder.is_dir():
        raise SpendConfigError(f"the spend configuration folder has no {BUSINESSES} folder")
    found: dict[BusinessId, Decimal] = {}
    synthetic: set[BusinessId] = set()
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith("."):
            continue
        if not entry.is_file() or entry.suffix != JSON_SUFFIX:
            raise SpendConfigError(f"unexpected entry {entry.name!r} in {BUSINESSES}/")
        where = f"{BUSINESSES}/{entry.name}"
        try:
            business_id = parse_business_id(entry.stem)
        except InvalidBusinessId:
            raise SpendConfigError(f"{where}: the file is not named after a business id") from None
        file = parse_spend_file(_read(entry, where), where)
        if file.business_id != business_id:
            raise SpendConfigError(f"{where} names a different business_id")
        if file.daily_usd() > platform_max_usd:
            raise SpendConfigError(
                f"{where}: daily_budget_usd exceeds the platform's maximum per business"
                " (VECTAPILOT_GUARD_BUDGET_USD_PER_BUSINESS_PER_DAY)"
            )
        found[business_id] = file.daily_usd()
        if file.synthetic:
            synthetic.add(business_id)
    return SpendBudgets(MappingProxyType(found), frozenset(synthetic))


def require_within_limit(budgets: SpendBudgets, monthly_limit_usd: Decimal) -> None:
    """The sum check (module docstring): `SpendConfigError` when the worst month exceeds the
    provider's monthly limit. Equal is allowed."""
    if budgets.monthly_worst_case_usd() > monthly_limit_usd:
        raise SpendConfigError(SPEND_OVER_LIMIT.format(days=DAYS_PER_MONTH_MAX))


def require_every_business(budgets: SpendBudgets, served: Iterable[str]) -> None:
    """Every business a guarded route or a widget serves has a spend file (module docstring)."""
    missing = {business_id for business_id in served if business_id not in budgets.daily_usd}
    if missing:
        raise SpendConfigError(SPEND_FILE_MISSING.format(count=len(missing)))
