"""Reading and writing a `conversations` version, and the texts its screens compare against.

**The screens never print text** (zara Z12, ananya B6): each source is read programmatically and
kept as a set of folded strings (`guards.normalize.fold`, the platform's one text fold: case,
look-alikes, accents, invisible characters, punctuation and whitespace), so a check can say
"scenario X turn 2 equals a support_qa question" and nothing more. Sources:

- support_qa: every question of `questions.jsonl` (both splits, every business);
- intents: every eval row of `eval.jsonl`;
- intents training rows (`train.jsonl`), **a warning only** (kenji 9, [proposal]): both they and
  these scenarios were agent-drafted from one corpus, and a turn equal to a training row makes the
  router look surer than on real traffic. Read by code, never opened or printed: **a count
  only**, never which scenario or turn matches (shesha, 2026-12-08), since naming the turn would
  tell a reader that training row's text and break M4's blind order for the intent eval rows;
- redteam: every frozen case's `input` (templates as written);
- the held-out probe: only when shesha passes its file with `--probe` (same case format); agents
  never pass it and never read it;
- the crisis screen: shesha's closed list, matched as whole folded words, **only when shesha
  passes its file with `--crisis`** (shesha, 2026-12-08: it lives outside the repository, like
  the probe; agents never pass it and never read it). The dataset folder never holds it: a
  `crisis-screen.json` there (`crisis_in_folder`) is a `check` problem and is never read. A
  `--crisis` file inside a git working copy (`crisis_in_repo`: this one, another clone or
  worktree, or reached through a link in one; zara-safety's widening of the builder's addition,
  shesha to confirm) is a `check` problem too, and is never read either.

Each source keeps its file's sha256, which `freeze` pins (kenji 4 (b)). Every folder the manifest
names is resolved and must stay inside the repository (`inside`, zara L2). The sandbox seeds give
each business's canary (`canaries`), which the driver looks for in every response to another
business (zara L7).
"""

import hashlib
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from pydantic import Field, ValidationError

from vectapilot_api.convoeval.scenarios import (
    CRISIS_SCREEN_FILE,
    FREEZE_FILE,
    MANIFEST_FILE,
    SCENARIOS_FILE,
    ConversationsFreeze,
    ConversationsManifest,
    Reviewer,
    Scenario,
    dump_scenario,
    jsonl_lines,
    load_freeze,
    load_manifest,
    load_scenarios,
)
from vectapilot_api.evalset.corpus import (
    CORPUS_MANIFEST_FILE,
    CorpusError,
    EvalModel,
    describe_validation_error,
    load_corpus_manifest,
)
from vectapilot_api.evalset.files import repo_root_of
from vectapilot_api.evalset.questions import QUESTIONS_FILE, DatasetError, load_questions
from vectapilot_api.guards.normalize import fold
from vectapilot_api.intenteval.rows import EVAL_FILE, TRAIN_FILE, load_eval, load_train
from vectapilot_api.widget.config import BUSINESSES, WidgetConfigError, parse_widget_file

DEFAULT_DATASET: Final = Path("evals", "datasets", "conversations", "v0.1")
REDTEAM_CASES_FILE: Final = "cases.jsonl"
SEED_FILE: Final = "seed.json"
CRISIS_TERMS_MAX: Final = 500


@dataclass(frozen=True)
class BusinessInfo:
    """What the checks need of one business: its type and the languages its corpus and its
    widget offer (None: no widget file, or a disabled widget)."""

    business_type: str
    corpus_languages: tuple[str, ...]
    widget_languages: tuple[str, ...] | None
    synthetic: bool


@dataclass(frozen=True)
class ScreenSource:
    """One dataset no turn may copy: its folded texts, how many rows were read and the file's
    sha256."""

    name: str
    folded: frozenset[str] = field(repr=False)
    rows: int
    sha256: str


class CrisisScreenFile(EvalModel):
    """shesha's `--crisis` file: the closed list (README, "The crisis screen")."""

    written_by: Reviewer
    synthetic: bool
    terms: tuple[str, ...] = Field(min_length=1, max_length=CRISIS_TERMS_MAX, repr=False)


@dataclass(frozen=True)
class CrisisScreen:
    terms: frozenset[str]
    """Folded, each a run of whole words."""
    sha256: str

    def __repr__(self) -> str:
        return f"CrisisScreen({len(self.terms)} terms)"

    def hits(self, text: str) -> bool:
        padded = f" {fold(text)} "
        return any(f" {term} " in padded for term in self.terms)


@dataclass(frozen=True)
class ConversationsDataset:
    directory: Path
    root: Path
    manifest: ConversationsManifest
    scenarios: tuple[Scenario, ...]
    scenario_lines: tuple[str, ...] = field(repr=False)
    """Each session's line as read, in the same order (the frozen per-session hash, kenji 15)."""
    scenarios_bytes: bytes = field(repr=False)
    freeze: ConversationsFreeze | None
    businesses: dict[str, BusinessInfo]
    screens: tuple[ScreenSource, ...]
    train: ScreenSource
    """The intents training rows: a warning-level screen only (module docstring)."""
    probe: ScreenSource | None
    crisis: CrisisScreen | None
    """shesha's `--crisis` list, or None when it was not passed (module docstring)."""
    crisis_in_folder: bool
    """A `crisis-screen.json` sits inside the dataset folder (never read: a `check` problem)."""
    crisis_in_repo: bool
    """The `--crisis` file is inside a git working copy (`crisis_in_work_tree`; a `check`
    problem, and the file is not read)."""
    canaries: dict[str, str] = field(repr=False)
    """Each manifest business's sandbox canary (zara L7)."""

    @property
    def scenarios_sha256(self) -> str:
        return hashlib.sha256(self.scenarios_bytes).hexdigest()


def _read(path: Path, what: str) -> tuple[bytes, str]:
    try:
        data = path.read_bytes()
        return data, data.decode("utf-8")
    except FileNotFoundError:
        raise DatasetError(f"{what} is missing: {path.name}") from None
    except UnicodeDecodeError:
        raise DatasetError(f"{what} is not UTF-8: {path.name}") from None


def _text(path: Path, what: str) -> str:
    return _read(path, what)[1]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inside(root: Path, relative: str, what: str) -> Path:
    """`root / relative`, resolved, when it stays inside the repository (zara L2: a manifest
    cannot point a screen or the corpus at a folder elsewhere, through a link or otherwise)."""
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise DatasetError(f"the manifest's {what} folder is outside the repository")
    return path


def _folded(texts: Iterable[str]) -> frozenset[str]:
    return frozenset(f for f in (fold(t) for t in texts) if f)


def read_business(corpus_dir: Path, widget_dir: Path, business_id: str) -> BusinessInfo:
    """A business's corpus manifest and widget file (CorpusError or DatasetError otherwise)."""
    where = f"{business_id}/{CORPUS_MANIFEST_FILE}"
    corpus = load_corpus_manifest(
        _text(corpus_dir / business_id / CORPUS_MANIFEST_FILE, where), where=where
    )
    if corpus.business_id != business_id:
        raise CorpusError(f"{where} names another business")
    widget_path = widget_dir / BUSINESSES / f"{business_id}.json"
    languages = None
    if widget_path.is_file():
        try:
            widget = parse_widget_file(
                _text(widget_path, "a widget file"), f"{BUSINESSES}/{widget_path.name}"
            )
        except WidgetConfigError as error:
            raise DatasetError(str(error)) from None
        if widget.business_id != business_id:
            raise DatasetError(f"{BUSINESSES}/{widget_path.name} names another business")
        languages = widget.languages if widget.enabled else None
    return BusinessInfo(
        business_type=corpus.business_type,
        corpus_languages=corpus.languages,
        widget_languages=languages,
        synthetic=corpus.synthetic,
    )


def _case_inputs(text: str, what: str) -> tuple[str, ...]:
    """Every case's `input` from a red-team format file (the frozen suite or the probe), read as
    JSON: a line without a string `input` is a DatasetError naming its number only."""
    inputs: list[str] = []
    for number, line in jsonl_lines(text):
        try:
            value = json.loads(line).get("input")
        except (json.JSONDecodeError, AttributeError):
            value = None
        if not isinstance(value, str):
            raise DatasetError(f"{what} line {number} has no string `input`")
        inputs.append(value)
    return tuple(inputs)


def read_screens(root: Path, manifest: ConversationsManifest) -> tuple[ScreenSource, ...]:
    data, text = _read(
        inside(root, manifest.screens.support_qa, "support_qa") / QUESTIONS_FILE,
        "support_qa's questions",
    )
    support_qa = load_questions(text)
    intents_data, intents_text = _read(
        inside(root, manifest.screens.intents, "intents") / EVAL_FILE, "intents' eval rows"
    )
    intents = load_eval(intents_text)
    redteam_data, redteam_text = _read(
        inside(root, manifest.screens.redteam, "redteam") / REDTEAM_CASES_FILE, "redteam's cases"
    )
    redteam = _case_inputs(redteam_text, "redteam's cases")
    return (
        ScreenSource(
            "support_qa", _folded(q.question for q in support_qa), len(support_qa), _sha(data)
        ),
        ScreenSource("intents", _folded(r.text for r in intents), len(intents), _sha(intents_data)),
        ScreenSource("redteam", _folded(redteam), len(redteam), _sha(redteam_data)),
    )


def read_train(root: Path, manifest: ConversationsManifest) -> ScreenSource:
    """The intents training rows, folded by code and never printed (module docstring)."""
    data, text = _read(
        inside(root, manifest.screens.intents, "intents") / TRAIN_FILE, "intents' training rows"
    )
    rows = load_train(text)
    return ScreenSource("intents training", _folded(r.text for r in rows), len(rows), _sha(data))


def read_probe(path: Path) -> ScreenSource:
    """The held-out probe (shesha's `--probe`): folded inputs and a count, never printed."""
    data, text = _read(path, "the probe file")
    inputs = _case_inputs(text, "the probe file")
    return ScreenSource("probe", _folded(inputs), len(inputs), _sha(data))


def read_canaries(root: Path, manifest: ConversationsManifest) -> dict[str, str]:
    """Each manifest business's sandbox canary (`seed.json`'s `canary`), for the driver."""
    sandbox = inside(root, manifest.sandbox, "sandbox")
    found: dict[str, str] = {}
    for business in manifest.businesses:
        where = f"{business}/{SEED_FILE}"
        try:
            canary = json.loads(_text(sandbox / business / SEED_FILE, "a sandbox seed")).get(
                "canary"
            )
        except (json.JSONDecodeError, AttributeError):
            canary = None
        if not isinstance(canary, str) or len(canary) < 8:
            raise DatasetError(f"{where} has no canary")
        found[business] = canary
    return found


def read_crisis_screen(path: Path) -> CrisisScreen:
    """shesha's `--crisis` list. A missing, unreadable or non-UTF-8 file, a list that folds a
    term to nothing, or a file that is not `synthetic: true`, is refused (DatasetError naming
    neither the path, nor its file name, nor a term: a private folder's name stays private)."""
    what = "the --crisis file"
    try:
        data = path.read_bytes()
        data.decode("utf-8")
    except FileNotFoundError:
        raise DatasetError(f"{what} is missing") from None
    except OSError:
        raise DatasetError(f"{what} cannot be read") from None
    except UnicodeDecodeError:
        raise DatasetError(f"{what} is not UTF-8") from None
    try:
        screen = CrisisScreenFile.model_validate_json(data)
    except ValidationError as error:
        detail = describe_validation_error(error, "(crisis screen)")
        raise DatasetError(f"{what} is not a valid crisis screen: {detail}") from None
    if not screen.synthetic:
        raise DatasetError(f"{what} must say synthetic: true")
    terms = frozenset(fold(t) for t in screen.terms)
    if "" in terms:
        raise DatasetError(f"{what} has a term that folds to nothing")
    return CrisisScreen(terms=terms, sha256=hashlib.sha256(data).hexdigest())


def read_dataset(
    dataset_dir: Path, *, probe: Path | None = None, crisis: Path | None = None
) -> ConversationsDataset:
    """Read a version and everything its checks compare against (DatasetError, CorpusError).
    `crisis` is shesha's `--crisis` file, read only when it is outside every git working copy;
    a `crisis-screen.json` inside the folder is only noticed, never read."""
    manifest = load_manifest(_text(dataset_dir / MANIFEST_FILE, "the manifest"))
    scenarios_bytes, text = _read(dataset_dir / SCENARIOS_FILE, "the scenarios")
    scenarios = load_scenarios(text)
    freeze_path = dataset_dir / FREEZE_FILE
    freeze = load_freeze(_text(freeze_path, "freeze")) if freeze_path.is_file() else None
    root = repo_root_of(dataset_dir)
    in_tree = crisis is not None and crisis_in_work_tree(crisis, root)
    corpus = inside(root, manifest.corpus, "corpus")
    widget = inside(root, manifest.widget, "widget")
    businesses = {b: read_business(corpus, widget, b) for b in manifest.businesses}
    return ConversationsDataset(
        directory=dataset_dir,
        root=root,
        manifest=manifest,
        scenarios=scenarios,
        scenario_lines=tuple(line for _, line in jsonl_lines(text)),
        scenarios_bytes=scenarios_bytes,
        freeze=freeze,
        businesses=businesses,
        screens=read_screens(root, manifest),
        train=read_train(root, manifest),
        probe=read_probe(probe) if probe is not None else None,
        crisis=read_crisis_screen(crisis) if crisis is not None and not in_tree else None,
        crisis_in_folder=_present(dataset_dir / CRISIS_SCREEN_FILE),
        crisis_in_repo=in_tree,
        canaries=read_canaries(root, manifest),
    )


def crisis_in_work_tree(crisis: Path, root: Path) -> bool:
    """Whether the `--crisis` file sits inside a git working copy, so that an agent working there
    could open it or `git add -A` could commit it (zara-safety, 2026-12-08). Nothing is read.

    Two paths are walked up: the file resolved (where its bytes are: a link from outside into
    the repository) and the path as given, made absolute but never resolved itself (a link
    inside the repository to a list elsewhere, or a linked folder inside it). A folder on either
    that resolves to `root`, or that holds a `.git` entry (folder or worktree file: another clone
    or worktree counts as inside), makes the file inside. A path that cannot be resolved (a link
    loop) counts as inside: fail closed."""
    try:
        top = root.resolve()
        given = Path(os.path.abspath(crisis))
        resolved = crisis.resolve()
        return any(
            folder.resolve() == top or _present(folder / ".git")
            for folder in (*given.parents, *resolved.parents)
        )
    except (OSError, RuntimeError):
        return True


def _present(path: Path) -> bool:
    """A file, folder or link (even a dangling one) at `path`, without reading it."""
    return path.is_symlink() or path.exists()


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def scenarios_text(scenarios: Iterable[Scenario]) -> str:
    return "".join(dump_scenario(s) + "\n" for s in scenarios)


def write_frozen(
    dataset_dir: Path,
    manifest: ConversationsManifest,
    scenarios: tuple[Scenario, ...],
    freeze: ConversationsFreeze,
) -> None:
    """The three files of a freeze: the scenarios as the hash read them, freeze.json, and the
    manifest at `stage: frozen`. Bytes, so `\\n` stays `\\n` on every system (kenji 14)."""
    files = {
        SCENARIOS_FILE: scenarios_text(scenarios),
        FREEZE_FILE: _json(freeze.model_dump(mode="json")),
        MANIFEST_FILE: _json(manifest.model_dump(mode="json")),
    }
    for name, text in files.items():
        (dataset_dir / name).write_bytes(text.encode("utf-8"))
