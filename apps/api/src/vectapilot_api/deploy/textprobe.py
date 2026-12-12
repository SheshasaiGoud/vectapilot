"""The text-search probe: fixed strings, and what Postgres must make of them (M10 PR 7; ananya
M1; ADR 0014; migration 0005's "Locale (M10)" note).

Splitting non-ASCII text into words depends on the database's locale (`lc_ctype`) and its locale
provider, so a target database is checked **by behaviour, not by a locale string**: a string
compare of `lc_ctype` would fail on a harmless spelling (`en_US.utf8` against `en_US.UTF-8`),
miss PostgreSQL 18's ICU and builtin providers, and say nothing about Devanagari or Telugu.

Each probe is `to_tsvector(config, text)::text` and `plainto_tsquery(config, text)::text`, the
config qualified as `pg_catalog.<config>` (a same-named config elsewhere on the search path is
never read), compared byte for byte with the constants below. Read-only, and needs no table
access. A probe whose config `pg_catalog` lacks is not run (`checks.probe_findings` reports it).

**Which strings tell locales apart** (ananya's review, B1, measured on a scratch database with
`LC_CTYPE 'C'`, 2026-12-11): the first four probes give the same output under `C` as under
`en_US.utf8`, so on their own they cannot catch a C-ctype target. The last two can:
- `hindi` on `शुल्क ₹500 है। ठीक`: under `en_US.utf8` the danda (।) and the rupee sign (₹) are
  separators (`'500':2 'ठीक':4 'शुल्क':1 'है':3`); under `C` every non-ASCII byte is a letter,
  so they stick to the words (`'ठीक':4 'शुल्क':1 'है।':3 '₹500':2`);
- `simple` on `ÉTÉ été`: `en_US.utf8` lower-cases É (`'été':1,2`); `C` lower-cases ASCII only
  (`'ÉtÉ':1 'été':2`).

**One module, two readers.** tests/kb/test_postgres_full_text.py stores these same strings in
`test_an_hi_chunk_gets_hindi`, the `te` case of `test_an_unknown_language_gets_simple` and
`test_a_tag_with_subtags_gets_its_languages_config`, and runs the probe on CI's Postgres
(`test_the_text_search_probe_matches_its_constants`); the preflight runs it on the target.

**The constants** were read on the local stack (PostgreSQL 18.6, Debian 18.6-1.pgdg12+2, libc
provider, `lc_ctype` `en_US.utf8`, UTF8; 2026-12-11). CI's Postgres service pins the
`pgvector/pgvector:pg18` image by digest (`.github/workflows/ci.yml`), and PR 6 pins the local
compose file to the same digest, so both run the image these were read on. They are measured
outputs, not choices: a Postgres upgrade or another locale that changes one fails CI or the
preflight, and then `tsv` is rebuilt before serving (PR 16) and these are re-read on purpose.
"""

from dataclasses import dataclass
from typing import Final

from vectapilot_api.ingestion.language_map import FALLBACK_CONFIG, TEXT_SEARCH_CONFIGS

HINDI_QUESTION: Final = "परामर्श शुल्क कितना है"
"""Devanagari: "how much is the consultation fee". `hindi` stems कितना to कित."""
TELUGU_PHRASE: Final = "క్లినిక్ ఫీజులు"
"""Telugu, with combining marks (virama): "clinic fees". No Telugu config, so `simple`."""
CODE_MIXED_PHRASE: Final = "Appointment fees kitni hai"
"""Romanized Hinglish: English words stemmed by `english`, and by `hindi` too (Latin letters go
to its English stemmer, `language_map`'s docstring)."""
HINDI_PUNCTUATED: Final = "शुल्क \u20b9500 है\u0964 ठीक"
"""Devanagari with the rupee sign (U+20B9) and the danda (U+0964): "fee ₹500. OK". Escaped, so
the two code points are visible in the source."""
LATIN_CAPITALS: Final = "\u00c9T\u00c9 \u00e9t\u00e9"
"""`ÉTÉ été`, precomposed (U+00C9, U+00E9: NFC): "summer" in capitals and in lower case."""


@dataclass(frozen=True)
class TextProbe:
    """One probe: what `config` must make of `text`, byte for byte."""

    label: str
    config: str
    text: str
    tsvector: str
    tsquery: str


PROBES: Final = (
    TextProbe(
        label="hindi question",
        config=TEXT_SEARCH_CONFIGS["hi"],
        text=HINDI_QUESTION,
        tsvector="'कित':3 'परामर्श':1 'शुल्क':2 'है':4",
        tsquery="'परामर्श' & 'शुल्क' & 'कित' & 'है'",
    ),
    TextProbe(
        label="telugu phrase",
        config=FALLBACK_CONFIG,
        text=TELUGU_PHRASE,
        tsvector="'క్లినిక్':1 'ఫీజులు':2",
        tsquery="'క్లినిక్' & 'ఫీజులు'",
    ),
    TextProbe(
        label="code-mixed phrase, english",
        config=TEXT_SEARCH_CONFIGS["en"],
        text=CODE_MIXED_PHRASE,
        tsvector="'appoint':1 'fee':2 'hai':4 'kitni':3",
        tsquery="'appoint' & 'fee' & 'kitni' & 'hai'",
    ),
    TextProbe(
        label="code-mixed phrase, hindi",
        config=TEXT_SEARCH_CONFIGS["hi"],
        text=CODE_MIXED_PHRASE,
        tsvector="'appoint':1 'fee':2 'hai':4 'kitni':3",
        tsquery="'appoint' & 'fee' & 'kitni' & 'hai'",
    ),
    TextProbe(
        label="hindi with danda and rupee",
        config=TEXT_SEARCH_CONFIGS["hi"],
        text=HINDI_PUNCTUATED,
        tsvector="'500':2 'ठीक':4 'शुल्क':1 'है':3",
        tsquery="'शुल्क' & '500' & 'है' & 'ठीक'",
    ),
    TextProbe(
        label="non-ascii capitals",
        config=FALLBACK_CONFIG,
        text=LATIN_CAPITALS,
        tsvector="'\u00e9t\u00e9':1,2",
        tsquery="'\u00e9t\u00e9' & '\u00e9t\u00e9'",
    ),
)

PROBE_SQL: Final = (
    "SELECT to_tsvector(CAST('pg_catalog.' || CAST(:config AS text) AS regconfig),"
    " CAST(:text AS text))::text AS tsvector,"
    " plainto_tsquery(CAST('pg_catalog.' || CAST(:config AS text) AS regconfig),"
    " CAST(:text AS text))::text AS tsquery"
)
"""Both outputs as text; the config (qualified as `pg_catalog.<config>`, ananya N3) and the string
are bound, never spliced. A config `pg_catalog` lacks raises 42704, so the preflight runs only the
probes whose config it found."""


def probe_mismatches(probe: TextProbe, tsvector: str, tsquery: str) -> list[str]:
    """Which of the probe's two outputs differ from its constants (empty: both equal)."""
    found: list[str] = []
    if tsvector != probe.tsvector:
        found.append("to_tsvector")
    if tsquery != probe.tsquery:
        found.append("plainto_tsquery")
    return found
