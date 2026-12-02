from __future__ import annotations

import pytest


@pytest.fixture(scope="session")
def _session_model_cache(tmp_path_factory):
    # One throwaway cache per test session: tests never read or write the user's
    # real ~/.reflens/models, and a real model downloads at most once per run.
    return str(tmp_path_factory.mktemp("reflens-models"))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch, _session_model_cache):
    """Point REFLENS_HOME and REFLENS_MODEL_CACHE at temp dirs so tests never
    touch real state, and start each test with a clean embedder cache."""
    monkeypatch.setenv("REFLENS_HOME", str(tmp_path / "reflens-home"))
    monkeypatch.setenv("REFLENS_MODEL_CACHE", _session_model_cache)
    from reflens.search import semantic

    semantic._reset_for_tests()
    yield
    semantic._reset_for_tests()


@pytest.fixture
def sample_repo(tmp_path):
    root = tmp_path / "src"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "core.py").write_text(
        '"""Core module."""\n'
        "import os\n"
        "from .util import helper\n"
        "API_KEY = 'x'\n"
        "class Engine:\n"
        '    """Runs things."""\n'
        "    def run(self, n: int) -> int:\n"
        "        return helper(n)\n"
        "def main() -> None:\n"
        "    Engine().run(3)\n",
        encoding="utf-8",
    )
    (root / "pkg" / "util.py").write_text("def helper(x):\n    return x * 2\n", encoding="utf-8")
    (root / "README.md").write_text("# Demo\n\nA demo repo.\n", encoding="utf-8")
    # a unicode + tricky-content file to stress losslessness
    (root / "notes.txt").write_text("café \u00e9 \U0001f600\nline2\ttab\n```fenced```\n", encoding="utf-8")
    return root
