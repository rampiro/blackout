"""
Global test fixtures.
Patches nansenscope.config.cfg with a real Settings instance
so monkeypatch.setattr works correctly in all tests.
"""

from __future__ import annotations

import os
import pytest

# Ensure a dummy API key exists before any module imports cfg
os.environ.setdefault("NSP_NANSEN_API_KEY", "test_key_for_tests")


@pytest.fixture(autouse=True)
def real_cfg(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the lazy proxy with an actual Settings instance for each test."""
    import nansenscope.config as config_module
    from nansenscope.config import Settings

    real = Settings()
    monkeypatch.setattr(config_module, "cfg", real)
    # Also patch in every module that imports cfg at the top level
    import nansenscope.signals as signals_mod
    import nansenscope.alerts  as alerts_mod
    monkeypatch.setattr(signals_mod, "cfg", real)
    monkeypatch.setattr(alerts_mod,  "cfg", real)
