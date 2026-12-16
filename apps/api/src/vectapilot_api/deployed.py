"""`create_app`'s startup rules for a deployed environment that need what it loaded (M10 PR 5;
D18 (a), D34 (a); ADR 0021 decision 3).

The rules Settings alone decides live in `config.Settings.require_deployed_settings`; these read
the log-masking probe, the guard self-test, the tool and widget folders. Each one is a no-op
outside its named set (`config.DEPLOYED_ENVIRONMENTS` or a subset), so local, test and ci start as
before. Every refusal is fixed text naming settings, files and rules, never a value, a business
id or a term (R7): it says how many businesses, not which.
"""

from collections.abc import Mapping
from typing import Final

from vectapilot_api.config import (
    API_PAID_PROVIDERS,
    DEPLOYED_ENVIRONMENTS,
    MATCHER_REQUIRED_ENVIRONMENTS,
    REAL_SPEND_ENVIRONMENTS,
    TOOLS_OFF_ENVIRONMENTS,
    Settings,
)
from vectapilot_api.guards.selftest import SelftestResult, SelftestStatus
from vectapilot_api.guards.spend import SpendBudgets
from vectapilot_api.intents.policy import HEALTH_TYPES, BusinessType
from vectapilot_api.tools.files import BusinessTools
from vectapilot_api.widget.config import WidgetRegistry

MASKING_REFUSED: Final = (
    "log masking is unavailable (the log-masking probe found a stub, M7 H2): a deployed"
    " environment refuses to start (D18)"
)
MATCHER_REFUSED: Final = (
    "the guard self-test reports the term matcher unavailable (M7 H1): production refuses to start"
    " (D18); staging starts and warns"
)
TOOL_ENABLED_REFUSED: Final = (
    "production requires enabled_tools: [] in every business's tools.json (D34: no tool backend"
    " exists for a real business); {count} business(es) enable a tool"
)
TOOLS_FILE_REQUIRED: Final = (
    "a deployed environment requires a tools.json for every business with an enabled widget"
    " (D34): without one the business hands off as not_configured, before W11's guidance;"
    " {count} business(es) have none (VECTAPILOT_TOOLS_CONFIG_DIR)"
)
HEALTH_ACK_REFUSED: Final = (
    "health_handoff_only_acknowledged (VECTAPILOT_HEALTH_HANDOFF_ONLY_ACKNOWLEDGED) must be true on"
    " a deployed environment while agent_router is 'off' and a health business is served: every"
    " health message hands off (D18)"
)

SPEND_DIR_REQUIRED: Final = (
    "a deployed environment with a paid provider allowed (VECTAPILOT_API_ALLOW_PAID_LLM) requires"
    " per-business budgets (VECTAPILOT_SPEND_CONFIG_DIR and VECTAPILOT_PROVIDER_MONTHLY_LIMIT_USD):"
    " without them every business shares the platform's day's budget, unchecked against the"
    " provider's monthly limit (M10 PR 10)"
)
SPEND_SYNTHETIC_REFUSED: Final = (
    "production refuses spend files marked synthetic (VECTAPILOT_SPEND_CONFIG_DIR):"
    " {count} file(s) say synthetic: true; a real business needs its own reviewed file (M10 PR 10)"
)


class DeploymentRefused(RuntimeError):
    """A deployed environment must not start with what was loaded. Fixed text (module docstring)."""


def require_log_masking(settings: Settings, *, masked: bool) -> None:
    """D18 (a): staging and production refuse to start while the API's log lines are not masked
    (`log.configure_logging`'s probe), after its `log_masking` warning was written."""
    if settings.environment in DEPLOYED_ENVIRONMENTS and not masked:
        raise DeploymentRefused(MASKING_REFUSED)


def require_matcher(settings: Settings, selftest: SelftestResult | None) -> None:
    """D18 (a): production refuses the self-test's `matcher_unavailable` (H1 a stub); staging
    keeps M7's warning. Without a guard folder no self-test ran (None): no guarded route serves a
    business then, or `require_guard_config` refused already, and every guarded message hands
    off as `guards_not_configured`."""
    if (
        settings.environment in MATCHER_REQUIRED_ENVIRONMENTS
        and selftest is not None
        and selftest.status is SelftestStatus.MATCHER_UNAVAILABLE
    ):
        raise DeploymentRefused(MATCHER_REFUSED)


def require_tools_off(
    settings: Settings, tools: Mapping[str, BusinessTools] | None, widgets: WidgetRegistry
) -> None:
    """D34 (a): on a deployed environment every business with an enabled widget has a
    `tools.json` (a missing file hands off as `not_configured` before W11 and the router, so a
    health business would not get its guidance: zara's PR 5 review, S4, for staging too), and in
    production every one says `enabled_tools: []`: "tools off" is that empty list, never a
    missing file. Staging runs the sandbox, labelled synthetic."""
    if settings.environment not in DEPLOYED_ENVIRONMENTS:
        return
    configured = tools or {}
    enabled = sum(1 for loaded in configured.values() if loaded.config.enabled_tools)
    if enabled and settings.environment in TOOLS_OFF_ENVIRONMENTS:
        raise DeploymentRefused(TOOL_ENABLED_REFUSED.format(count=enabled))
    without = sum(
        1
        for business_id, widget in widgets.businesses.items()
        if widget.enabled and business_id not in configured
    )
    if without:
        raise DeploymentRefused(TOOLS_FILE_REQUIRED.format(count=without))


def require_health_acknowledged(
    settings: Settings, served: Mapping[str, BusinessType], widgets: WidgetRegistry
) -> None:
    """D18 (a): a deployed stack with `agent_router = off` that serves a health business (a type
    a guarded route reads, or an enabled widget the manifest or guard file calls health) starts
    only with `health_handoff_only_acknowledged`: W11 hands off every such message, with its
    guidance."""
    if (
        settings.environment not in DEPLOYED_ENVIRONMENTS
        or settings.agent_router != "off"
        or settings.health_handoff_only_acknowledged
    ):
        return
    health = any(business_type in HEALTH_TYPES for business_type in served.values()) or any(
        widget.enabled and widget.health for widget in widgets.businesses.values()
    )
    if health:
        raise DeploymentRefused(HEALTH_ACK_REFUSED)


def require_spend_controls(settings: Settings, spend: SpendBudgets | None) -> None:
    """M10 PR 10 (zara's S3 and Q7): a deployed environment that allows a paid provider (the
    opt-in, with a provider in `API_PAID_PROVIDERS` other than the fake) starts only with the
    spend folder, and production refuses any of its files that says `synthetic: true`. Staging is
    fake and unopted by construction (D3 (a)), so only the second half bites in M10's staging-only
    plan; production's first paid boot (M11) meets both. Fixed text with a count, never an id."""
    if settings.environment not in DEPLOYED_ENVIRONMENTS:
        return
    paid = any(getattr(settings, name) != "fake" for name in API_PAID_PROVIDERS)
    if settings.api_allow_paid_llm and paid and settings.spend_config_dir is None:
        raise DeploymentRefused(SPEND_DIR_REQUIRED)
    if settings.environment in REAL_SPEND_ENVIRONMENTS and spend is not None and spend.synthetic:
        raise DeploymentRefused(SPEND_SYNTHETIC_REFUSED.format(count=len(spend.synthetic)))
