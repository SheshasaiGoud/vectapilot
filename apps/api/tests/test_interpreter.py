"""`interpreter.py`: the interpreter a measurement ran on, in its run metadata (ledger N18 (B)).
Unit. Each harness's own tests run its real writer and summarize (`tests/interpreter_checks.py`):
tests/evalrun/test_cli.py and test_explain.py, tests/intenteval/test_harness_cli.py,
tests/tooleval/test_harness_units.py and test_harness_discipline.py,
tests/extracteval/test_runs.py, tests/redteam/test_runs.py, tests/convoeval/test_driver.py and
tests/test_llm_cli.py."""

import platform

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from vectapilot_api.convoeval.summary import RunInfo as ConvoRunInfo
from vectapilot_api.evalrun.explain import Provenance
from vectapilot_api.evalrun.report import RunInfo as EvalRunInfo
from vectapilot_api.extracteval.runinfo import ExtractRunInfo
from vectapilot_api.intenteval.model import ModelInfo
from vectapilot_api.intenteval.runinfo import IntentRunInfo
from vectapilot_api.interpreter import (
    PYTHON_RELEASE,
    PythonVersion,
    python_line,
    running_python,
)
from vectapilot_api.measure.summary import RunInfo as MeasureRunInfo
from vectapilot_api.redteam.runinfo import RedteamRunInfo
from vectapilot_api.tooleval.runinfo import ToolRunInfo


class Toy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    commit: str
    python_version: PythonVersion = None


def test_the_running_release_is_platforms() -> None:
    assert running_python() == platform.python_version()


def test_a_recorded_release_is_dumped_and_an_absent_one_is_left_out() -> None:
    assert Toy(commit="c", python_version="3.12.16").model_dump_json() == (
        '{"commit":"c","python_version":"3.12.16"}'
    )
    assert Toy(commit="c").model_dump_json() == '{"commit":"c"}'  # never `null`
    older = Toy.model_validate_json('{"commit":"c"}')
    assert older.python_version is None
    assert older.model_dump() == {"commit": "c"}


@pytest.mark.parametrize("version", ["3.12.16", "3.15.0rc1", "3.14.0a2", "3.13.1+"])
def test_releases_are_read(version: str) -> None:
    assert Toy(commit="c", python_version=version).python_version == version


@pytest.mark.parametrize(
    "version", ["", "3.12", "3.12.16 ", "v3.12.16", "3.12.16\n", "/usr/bin/python3", "3.12.x"]
)
def test_anything_else_is_refused(version: str) -> None:
    with pytest.raises(ValidationError):
        Toy(commit="c", python_version=version)


def test_running_python_refuses_a_non_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "python_version", lambda: "3.12.16 (custom build)")
    with pytest.raises(ValueError, match="not a release"):
        running_python()


def test_the_summary_line_is_the_release_or_nothing() -> None:
    assert python_line("3.12.16") == "Python 3.12.16"
    assert python_line(None) is None


RUN_MODELS: tuple[type[BaseModel], ...] = (
    EvalRunInfo,
    Provenance,
    IntentRunInfo,
    ModelInfo,
    ToolRunInfo,
    ExtractRunInfo,
    RedteamRunInfo,
    ConvoRunInfo,
    MeasureRunInfo,
)
"""Every harness's run metadata: run.json (evalrun, intenteval, tooleval, extracteval, redteam,
convoeval), M3's latency report, intenteval's model.json and the measurement CLI's summary."""


FIELD_NAMES: dict[type[BaseModel], str] = {ConvoRunInfo: "driver_python_version"}
"""zara's S2: convoeval's driver is not the process it measures, so its field says whose it is."""


@pytest.mark.parametrize("model", RUN_MODELS, ids=lambda m: f"{m.__module__}.{m.__name__}")
def test_every_run_model_carries_the_shared_field(model: type[BaseModel]) -> None:
    name = FIELD_NAMES.get(model, "python_version")
    other = {"python_version", "driver_python_version"} - {name}
    assert not other & set(model.model_fields)  # one name per model
    field = model.model_fields[name]
    assert field.default is None
    assert field.exclude_if is not None and field.exclude_if(None) and not field.exclude_if("3")
    patterns = [getattr(m, "pattern", None) for m in field.metadata]
    assert PYTHON_RELEASE in patterns
