"""`uv run python -m vectapilot_api.smoke run --environment ... ` (see `cli.py`)."""

import sys

from vectapilot_api.smoke.cli import main

sys.exit(main())
