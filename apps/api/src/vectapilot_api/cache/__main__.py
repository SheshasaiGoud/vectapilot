"""`uv run python -m vectapilot_api.cache purge ...` (see `cli.py`)."""

import sys

from vectapilot_api.cache.cli import main

sys.exit(main())
