"""`uv run python -m vectapilot_api.opsreport report ...` (see `cli.py`)."""

import sys

from vectapilot_api.opsreport.cli import main

sys.exit(main())
