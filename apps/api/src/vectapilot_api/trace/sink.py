"""The record sink: the metadata records the API already logs, appended to the request's buffer (M9
PR 2; D3 (a), O3, O5, leo 11, zara Z2, Z7).

**One handler, on the loggers that write records.** `RECORD_SINK` is one module-level
`logging.Handler`. `install_record_sink` attaches it to each logger in `RECORD_LOGGERS` (the
loggers of the seven records in the plan's Facts, "Records"; tests/trace/test_sink.py reads them
from the modules that emit them), and `uninstall_record_sink` detaches it. `create_app` installs it
at startup only when `trace_store = "on"` and uninstalls it at shutdown; installs are counted, so
two apps in one process (tests, the red-team harness) share the one handler, a record reaches it
once, and it stays until the last app that installed it shuts down. Those loggers are
process-global, so this module never relies on a fresh process.

**It reads, never changes (O5).** For a record of ours (`guards.redact._metadata_key`: one of
`METADATA_RECORDS`, from a `vectapilot_api` logger, its one extra under that name a dict) whose
kind is one of the seven, it reads that dict through stdout's own gate (`_ids_checked`: an id
field of the wrong shape) and re-validates `llm_call` and `embedding_call` as `CallRecord` and
`EmbeddingCallRecord`. A record that fails either is dropped whole and counted
(`record_rejected`), never a part of it. What passes is appended to the request's buffer as a new
dict (`context._append_record`); the `LogRecord` itself, which every other handler (stdout's
formatter first) sees, is never formatted, mutated or filtered, so stdout is byte-identical with
and without this handler (tests/trace/test_sink.py). Any other line is ignored.

**Fail open (O3).** Without a buffer (every harness, every log line outside a traced request) it
does nothing. `emit` catches every `Exception`, drops and counts; `handleError` does nothing, so
logging's own error path never prints a record's message or arguments to stderr.
"""

import logging
import threading
from collections.abc import Mapping
from typing import Final

from pydantic import BaseModel

from vectapilot_api.embeddings.runner import EmbeddingCallRecord
from vectapilot_api.gateway.types import CallRecord
from vectapilot_api.guards.redact import _ids_checked, _metadata_key
from vectapilot_api.trace.context import _append_record, current_buffer
from vectapilot_api.trace.types import RecordKind, TraceDrop

RECORD_LOGGERS: Final = (
    "vectapilot_api.gateway",
    "vectapilot_api.embeddings",
    "vectapilot_api.answer",
    "vectapilot_api.agent",
    "vectapilot_api.tools",
    "vectapilot_api.guards",
    "vectapilot_api.extraction.service",
)
"""The loggers that write the seven records: `llm_call`, `embedding_call`, `rag_answer`,
`agent_turn`, `tool_call` (the executor's and the confirm audit's), `guard` and `extraction`.
Leaves of `vectapilot_api` only, so a record is never handled twice through a parent."""

_KINDS: Final = frozenset(kind.value for kind in RecordKind)
_REVALIDATED: Final[Mapping[RecordKind, type[BaseModel]]] = {
    RecordKind.LLM_CALL: CallRecord,
    RecordKind.EMBEDDING_CALL: EmbeddingCallRecord,
}
"""The records that become rows (D3 (a)): re-validated as the models that built them (O5)."""


def gated(record: logging.LogRecord) -> tuple[RecordKind, dict[str, object] | None] | None:
    """`(kind, fields)` for one of the seven records, `fields` None when it fails stdout's gate or
    its re-validation; None for any other line. Reads `record`, never changes it."""
    key = _metadata_key(record)
    if key is None or key not in _KINDS:
        return None
    kind = RecordKind(key)
    raw = vars(record)[key]
    checked = _ids_checked(raw)
    if not isinstance(checked, dict) or checked != raw:
        return kind, None  # an id field stdout would write as `[redaction_failed]`
    model = _REVALIDATED.get(kind)
    if model is None:
        return kind, checked
    try:
        valid = model.model_validate(checked)
    except Exception:  # a ValidationError: never formatted (it would quote the value)
        return kind, None
    return kind, valid.model_dump(mode="json")


class RecordSink(logging.Handler):
    """The handler (module docstring). One instance: `RECORD_SINK`."""

    def emit(self, record: logging.LogRecord) -> None:
        buffer = current_buffer()
        if buffer is None:
            return
        try:
            found = gated(record)
            if found is None:
                return
            kind, fields = found
            if fields is None:
                buffer.lost_record(TraceDrop.RECORD_REJECTED)
                return
            _append_record(kind, fields)
        except Exception:
            buffer.lost_record(TraceDrop.RECORD_REJECTED)

    def handleError(self, record: logging.LogRecord) -> None:
        """Nothing: logging's default prints the record's message and arguments to stderr."""


RECORD_SINK: Final = RecordSink()
_LOCK: Final = threading.Lock()
_installs = 0


def install_record_sink() -> None:
    """Attach `RECORD_SINK` to every logger in `RECORD_LOGGERS` (once each) and count the
    install."""
    global _installs
    with _LOCK:
        _installs += 1
        for name in RECORD_LOGGERS:
            logger = logging.getLogger(name)
            if RECORD_SINK not in logger.handlers:
                logger.addHandler(RECORD_SINK)


def uninstall_record_sink() -> None:
    """Undo one install; detach `RECORD_SINK` when none is left. Extra calls change nothing."""
    global _installs
    with _LOCK:
        _installs = max(0, _installs - 1)
        if _installs == 0:
            for name in RECORD_LOGGERS:
                logging.getLogger(name).removeHandler(RECORD_SINK)


def record_sink_installed() -> bool:
    """Whether `RECORD_SINK` is attached to any record logger (tests; the harness fence)."""
    return any(RECORD_SINK in logging.getLogger(name).handlers for name in RECORD_LOGGERS)
