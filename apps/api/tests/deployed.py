"""Settings for tests that start a deployed app (M10 PR 5): `staging` and `production` with
everything `create_app` requires there, so a test changes only the rule it checks. Every expected
value is written out, never read from the constants under test."""

import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest
from fastapi import FastAPI

from tests.conftest import make_settings, no_trace_writer, trusted_proxy, without_owner_url
from tests.tools.helpers import CORPUS_DIR, REPO_ROOT, SANDBOX_DIR
from vectapilot_api import main
from vectapilot_api.config import Settings

ORIGIN: Final = "https://api.vectapilot.example"
TLS_DATABASE_URL: Final = (
    "postgresql+asyncpg://vectapilot_app:not-a-real-secret@127.0.0.1:1/vectapilot?ssl=verify-full"
)
"""M10 PR 6 (D15 (a')): a deployed API's database URL uses TLS (still unreachable: port 1)."""
TLS_REDIS_URL: Final = "rediss://:not-a-real-secret@127.0.0.1:1/0"
"""M10 PR 6 (D15 (a')): rediss:// with the default user's password (still unreachable)."""
PRODUCTION_SPEND: Final[dict[str, Any]] = {
    "spend_config_dir": Path(__file__).parent / "guards" / "fixtures" / "spend_production",
    "provider_monthly_limit_usd": Decimal("100.00"),
}
"""M10 PR 10 (zara's S3, Q7): production with a paid provider allowed needs per-business budgets,
and refuses a synthetic spend file; this test-only folder's files say `synthetic: false` for the
fictional businesses the tests serve (its README)."""
RETENTION_DIR: Final = REPO_ROOT / "data" / "retention"
"""M10 PR 11 (rule 9): a deployed API needs the retention folder, with a file per business of the
corpus manifests (the committed sample has both)."""
STAGING: Final[dict[str, Any]] = {
    "environment": "staging",
    "database_url": TLS_DATABASE_URL,
    "redis_url": TLS_REDIS_URL,
    "public_origin": ORIGIN,  # a deployed environment needs one, https (M8 PR 1, M10 PR 5)
    "trace_store": "on",  # P1
    "surface": "widget",  # M10 PR 9 (D7 (a)): a deployed app names its one surface
    "retention_config_dir": RETENTION_DIR,  # M10 PR 11: required when deployed
    "corpus_dir": CORPUS_DIR,  # the retention files name the manifests' businesses
}
"""Staging as D3 (a) requires it: the fakes (the test default) and no paid opt-in."""
PRODUCTION: Final[dict[str, Any]] = {
    "environment": "production",
    "database_url": TLS_DATABASE_URL,
    "redis_url": TLS_REDIS_URL,
    "llm_provider": "anthropic",
    "anthropic_api_key": "not-a-real-key",
    "api_allow_paid_llm": True,  # production is never fake, so the API needs the opt-in
    "embeddings_provider": "voyage",
    "voyage_api_key": "not-a-real-key",
    "public_origin": ORIGIN,
    "trace_store": "on",
    "surface": "widget",
    **PRODUCTION_SPEND,
    "retention_config_dir": RETENTION_DIR,
    "corpus_dir": CORPUS_DIR,
}
DEPLOYED: Final[dict[str, dict[str, Any]]] = {"staging": STAGING, "production": PRODUCTION}


def deployed_settings(environment: str, **overrides: Any) -> Settings:
    return make_settings(**(DEPLOYED[environment] | overrides))


def create_deployed_app(settings: Settings, **seams: Any) -> FastAPI:
    """`create_app` for a deployed environment, with the owner URL out of the process and no trace
    writer only while it runs (the R5 check reads the environment there and nowhere else; the
    sink is built there): for module-scoped apps, where no function-scoped `monkeypatch` exists."""
    with pytest.MonkeyPatch.context() as patch:
        without_owner_url(patch)
        no_trace_writer(patch)
        trusted_proxy(patch)  # M10 PR 9: uvicorn's proxy trust, named (`proxy`)
        return main.create_app(settings, **seams)


def tools_off(destination: Path, *, drop: str | None = None) -> Path:
    """The sample sandbox with `enabled_tools: []` for every business (D34: what production
    requires), or with one business's folder dropped."""
    folder = Path(shutil.copytree(SANDBOX_DIR, destination))
    for tools in folder.glob("*/tools.json"):
        data = json.loads(tools.read_text("utf-8"))
        data["enabled_tools"] = []
        tools.write_text(json.dumps(data), "utf-8")
    if drop is not None:
        shutil.rmtree(folder / drop)
    return folder
