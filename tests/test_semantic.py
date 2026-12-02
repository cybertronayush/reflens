"""Symbol-level semantic index: faster to build + concept-accurate, lossless intact."""

from __future__ import annotations

import pytest

from reflens.engine import Repo
from reflens.ingest import ingest_source
from reflens.search.semantic import compose_symbol_text


def test_compose_symbol_text():
    assert compose_symbol_text("function", "run", "def run(self) -> int", "Runs it.") == (
        "function run def run(self) -> int: Runs it."
    )
    assert compose_symbol_text("class", "Foo", "class Foo", None) == "class Foo class Foo"


def test_semantic_embeds_symbols_and_retrieves(sample_repo):
    pytest.importorskip("fastembed")
    pytest.importorskip("numpy")
    ingest_source("sem", str(sample_repo), semantic=True)
    with Repo.open("sem") as r:
        assert r.db.has_embeddings()
        units = {row["unit"] for row in r.db.iter_embeddings()}
        assert units == {"symbol"}  # semantic index is over the symbol surface
        hits = r.search("the engine that runs things", k=5, mode="semantic")
        assert hits
        assert all(h.kind == "symbol" for h in hits)
        # the Engine class (docstring "Runs things.") should be retrievable
        assert any(h.name == "Engine" for h in hits)
        # losslessness is unaffected by the semantic-unit change
        assert r.verify()["ok"] is True


def test_lossless_unaffected_without_semantic(sample_repo):
    ingest_source("nosem", str(sample_repo))  # lexical only
    with Repo.open("nosem") as r:
        assert r.db.has_embeddings() is False
        assert r.verify()["ok"] is True
        assert r.search("helper", k=3)  # lexical still works


def _reset_embedder_cache(sem):
    getattr(sem._build_embedder, "cache_clear", lambda: None)()
    getattr(sem, "_EMBEDDERS", {}).clear()


def test_semantic_mode_fails_loudly_when_model_cannot_load(sample_repo, monkeypatch):
    """Index has vectors but the model fails to load (e.g. purged cache): explicit
    semantic mode must raise, not silently return an empty list."""
    pytest.importorskip("fastembed")
    pytest.importorskip("numpy")
    from reflens.search import semantic as sem

    ingest_source("semfail", str(sample_repo), semantic=True)
    _reset_embedder_cache(sem)

    def boom(self, model_name):
        raise OSError("model_optimized.onnx: File doesn't exist")

    monkeypatch.setattr(sem.Embedder, "__init__", boom)
    with Repo.open("semfail") as r:
        assert r.db.has_embeddings()
        with pytest.raises(RuntimeError, match="semantic search unavailable"):
            r.search("the engine that runs things", k=5, mode="semantic")
        # auto mode degrades to lexical, still returns hits
        assert r.search("helper", k=3, mode="auto")
    _reset_embedder_cache(sem)


def test_embedder_failure_is_not_cached(monkeypatch):
    """A transient load failure must not poison get_embedder until restart."""
    from reflens.search import semantic as sem

    _reset_embedder_cache(sem)
    calls = {"n": 0}

    def flaky(self, model_name):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("transient")
        self.model_name = model_name

    monkeypatch.setattr(sem.Embedder, "__init__", flaky)
    monkeypatch.setattr(sem, "model_cache_dir", lambda: "/tmp", raising=False)
    assert sem.get_embedder("flaky-model") is None
    assert sem.last_error() if hasattr(sem, "last_error") else True
    assert sem.get_embedder("flaky-model") is not None
    _reset_embedder_cache(sem)
