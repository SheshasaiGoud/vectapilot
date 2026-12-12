"""`uv run python -m vectapilot_api.deploy preflight ...` (see `cli.py`)."""

import sys

from vectapilot_api.deploy.cli import main

sys.exit(main())
