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



# ---- failure policy: request-local, loud, sanitized, bounded ------------------

SENTINEL = "SENTINEL-/private/tmp/secret-path-9f3a"


class _FakeEmbedder:
    """Deterministic stand-in so outage tests never need the real ONNX model."""

    model_name = "fake"
    dim = 8

    def embed(self, texts):
        import numpy as np

        out = []
        for t in texts:
            v = np.zeros(8, dtype="float32")
            for i, ch in enumerate(t.encode()):
                v[i % 8] += ch
            n = float(np.linalg.norm(v)) or 1.0
            out.append((v / n).astype("float32").tobytes())
        return out

    def embed_query(self, text):
        return self.embed([text])[0]


@pytest.fixture
def fake_index(sample_repo, monkeypatch):
    pytest.importorskip("numpy")
    from reflens.search import semantic as sem

    with monkeypatch.context() as m:
        m.setattr(sem, "get_embedder", lambda model=None: _FakeEmbedder())
        ingest_source("fk", str(sample_repo), semantic=True)
    return "fk"


def _outage(monkeypatch, exc=None):
    """Make the real loader fail (stub Embedder.__init__), with sentinel text."""
    from reflens.search import semantic as sem

    sem._reset_for_tests()
    calls = {"n": 0}

    def boom(self, model_name):
        calls["n"] += 1
        raise exc or OSError(SENTINEL)

    monkeypatch.setattr(sem.Embedder, "__init__", boom)
    return calls


def _healthy(monkeypatch):
    from reflens.search import semantic as sem

    sem._reset_for_tests()
    monkeypatch.setattr(sem, "embedder_or_reason", lambda m=None: (_FakeEmbedder(), None))


def test_explicit_semantic_raises_when_model_cannot_load(fake_index, monkeypatch):
    _outage(monkeypatch)
    with Repo.open(fake_index) as r:
        assert r.db.has_embeddings()
        with pytest.raises(RuntimeError, match="semantic search unavailable"):
            r.search("the engine that runs things", k=5, mode="semantic")


def test_warning_is_request_local(fake_index, monkeypatch):
    from reflens.mcp.server import _fmt_search

    _outage(monkeypatch)
    with Repo.open(fake_index) as r:
        hits, warns = r.search_with_diagnostics("helper", k=3)  # auto, degraded
        assert hits and warns
        assert "degraded" in _fmt_search(fake_index, "helper", hits, "auto", warns)
        # lexical-mode search issued while the backend is still broken: no warning
        hits, warns = r.search_with_diagnostics("helper", k=3, mode="lexical")
        assert hits and warns == []
        assert "degraded" not in _fmt_search(fake_index, "helper", hits, "lexical", warns)
        # backend recovers: a later healthy search carries no stale warning
        _healthy(monkeypatch)
        hits, warns = r.search_with_diagnostics("helper", k=3)
        assert hits and warns == []
        assert "degraded" not in _fmt_search(fake_index, "helper", hits, "auto", warns)
        # Repo.search keeps returning a plain hit list
        assert isinstance(r.search("helper", k=3), list)


def test_inference_failure_degrades_in_auto_and_raises_in_semantic(fake_index, monkeypatch):
    from reflens.search import semantic as sem

    class Bad(_FakeEmbedder):
        def embed_query(self, text):
            raise RuntimeError(SENTINEL)

    monkeypatch.setattr(sem, "embedder_or_reason", lambda m=None: (Bad(), None))
    with Repo.open(fake_index) as r:
        hits, warns = r.search_with_diagnostics("helper", k=3)
        assert hits and len(warns) == 1 and SENTINEL not in warns[0]
        with pytest.raises(RuntimeError) as ei:
            r.search("helper", k=3, mode="semantic")
        assert SENTINEL not in str(ei.value)


def test_no_vector_index_semantic_vs_auto(sample_repo):
    ingest_source("lexonly", str(sample_repo))
    with Repo.open("lexonly") as r:
        hits, warns = r.search_with_diagnostics("helper", k=3)  # auto: quiet
        assert hits and warns == []
        with pytest.raises(RuntimeError, match="re-ingest"):
            r.search("helper", k=3, mode="semantic")


def test_failure_details_never_leak(fake_index, monkeypatch, caplog, capsys):
    from reflens.cli.main import main as cli_main
    from reflens.mcp.server import _fmt_search

    _outage(monkeypatch)
    caplog.set_level("DEBUG")
    with Repo.open(fake_index) as r:
        hits, warns = r.search_with_diagnostics("helper", k=3)
        with pytest.raises(RuntimeError) as ei:
            r.search("helper", k=3, mode="semantic")
    assert SENTINEL not in str(ei.value)
    assert SENTINEL not in "".join(warns)
    assert SENTINEL not in _fmt_search(fake_index, "helper", hits, "auto", warns)
    cli_main(["search", fake_index, "helper"])
    cli_main(["search", fake_index, "helper", "--mode", "semantic"])
    cap = capsys.readouterr()
    assert "degraded" in cap.err
    assert SENTINEL not in cap.out + cap.err
    assert SENTINEL not in caplog.text


def test_failed_load_cooldown_and_recovery(monkeypatch):
    from reflens.search import semantic as sem

    calls = _outage(monkeypatch)
    for _ in range(3):
        emb, reason = sem.embedder_or_reason("m1")
        assert emb is None and reason
    assert calls["n"] == 1  # cooldown: no re-load per query
    t = {"now": 1000.0}
    monkeypatch.setattr(sem.time, "monotonic", lambda: t["now"])
    sem._FAILURES["m1"] = (t["now"] - 1, reason)  # cooldown expired
    sem.embedder_or_reason("m1")
    assert calls["n"] == 2  # retried without restart


def test_embedder_cache_is_bounded(monkeypatch):
    from reflens.search import semantic as sem

    sem._reset_for_tests()

    def ok(self, model_name):
        self.model_name = model_name

    monkeypatch.setattr(sem.Embedder, "__init__", ok)
    for i in range(sem._CACHE_MAX + 3):
        assert sem.embedder_or_reason(f"model-{i}")[0] is not None
    assert len(sem._EMBEDDERS) == sem._CACHE_MAX
