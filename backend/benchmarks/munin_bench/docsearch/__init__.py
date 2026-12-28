"""Document-search track: do people find what they uploaded? See README.md."""

import sys
from pathlib import Path

# The chunks, the keywords and the search are the ones of the service.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "retrieval"))
