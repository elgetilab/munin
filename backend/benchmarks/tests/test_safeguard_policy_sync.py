"""The benchmark's policy copy must not drift from retrieval's canonical one.

The guard's numbers in SAFEGUARDS-PLAN.md were measured with the harness copy.
If the two files diverge, the gates stop describing what production does, which
is the one failure mode a safety benchmark cannot survive.
"""

from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CANONICAL = REPO / "backend/retrieval/safeguard_policy.py"
HARNESS = REPO / "backend/benchmarks/munin_bench/guard/policy.py"


def _body(path: Path) -> str:
    """Everything after the module docstring, which differs by design."""
    text = path.read_text()
    end = text.index('"""', text.index('"""') + 3) + 3
    return text[end:]


def test_policy_copies_match():
    assert CANONICAL.exists() and HARNESS.exists()
    assert _body(CANONICAL) == _body(HARNESS), (
        "backend/retrieval/safeguard_policy.py and "
        "backend/benchmarks/munin_bench/guard/policy.py have diverged; "
        "copy the canonical file across in the same commit"
    )
