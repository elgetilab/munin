"""Test setup: point DB_PATH / QUOTAS_PATH at a tmp dir before importing main."""
import sys
from pathlib import Path

import pytest

# Add gateway dir to import path so `import main` works when pytest runs elsewhere.
GATEWAY_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GATEWAY_DIR))


@pytest.fixture(autouse=True)
def no_block_sync(monkeypatch):
    """No user block sync in tests: it would call whatever runs on this host.
    test_user_blocks.py turns it on against fake targets."""
    monkeypatch.setenv("USER_BLOCKS_SYNC_DISABLED", "1")


@pytest.fixture
def gw_env(tmp_path, monkeypatch):
    """Isolate DB_PATH / QUOTAS_PATH per test."""
    db_path = tmp_path / "gateway.db"
    quotas_path = tmp_path / "quotas.yml"
    quotas_path.write_text("defaults:\n  requests_per_minute: 1000\n")
    monkeypatch.setenv("DB_PATH", str(db_path))
    monkeypatch.setenv("QUOTAS_PATH", str(quotas_path))
    # No Munin Code mirror task in tests; its tests drive mirror_once by hand.
    monkeypatch.setenv("MUNIN_CODE_MIRROR_DISABLED", "1")

    # Force a fresh import of main so it picks up the patched env.
    for mod in list(sys.modules):
        if mod == "main" or mod.startswith("main."):
            del sys.modules[mod]
    import main  # noqa: E402

    # Override the module-level Path constants too (env is read at import).
    main.DB_PATH = db_path
    main.QUOTAS_PATH = quotas_path
    monkeypatch.setattr(main.munin_code, "MIRROR_DIR", tmp_path / "munin-code")
    yield main


@pytest.fixture
def client(gw_env):
    """TestClient with the schema initialised."""
    from fastapi.testclient import TestClient

    gw_env.init_db()
    with TestClient(gw_env.app) as c:
        c.cookies.clear()
        yield c
