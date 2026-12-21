"""`uv run python -m vectapilot_api.evalgate release --level demo|pilot --environment ENV` (see
`cli.py`)."""

import sys

from vectapilot_api.evalgate.cli import main

sys.exit(main())
