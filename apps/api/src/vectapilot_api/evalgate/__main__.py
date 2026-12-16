"""`uv run python -m vectapilot_api.evalgate release --level demo|pilot` (see `cli.py`)."""

import sys

from vectapilot_api.evalgate.cli import main

sys.exit(main())
