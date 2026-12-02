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


class _Loader:
    """Stub for semantic._build_embedder (the loader boundary): independent of
    fastembed/numpy, counts constructions per key. ``failing`` is True (all),
    a set of names, or False."""

    def __init__(self, failing=True):
        self.failing = failing
        self.n = 0
        self.per: dict = {}
        self.hook = None  # optional callable(name) run inside the constructor

    def __call__(self, name):
        from reflens.search import semantic as sem

        self.n += 1
        self.per[name] = self.per.get(name, 0) + 1
        if self.hook:
            self.hook(name)
        if self.failing is True or (self.failing and name in self.failing):
            return None, sem.REASON_LOAD_FAILED
        emb = _FakeEmbedder()
        emb.model_name = name
        return emb, None


def _outage(monkeypatch, failing=True):
    from reflens.search import semantic as sem

    sem._reset_for_tests()
    loader = _Loader(failing)
    monkeypatch.setattr(sem, "_build_embedder", loader)
    return loader


def _real_outage(monkeypatch, exc=None):
    """Real loader fails inside Embedder.__init__ (needs fastembed + numpy)."""
    pytest.importorskip("fastembed")
    pytest.importorskip("numpy")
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

    _real_outage(monkeypatch)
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


def _real_model_available():
    """Load the real default model once into the session cache (network on first
    use). Returns the cache dir."""
    from reflens.search import semantic as sem

    sem._reset_for_tests()
    emb, reason = sem.embedder_or_reason(None)
    assert emb is not None, reason
    sem._reset_for_tests()
    return sem.model_cache_dir()


def test_failure_is_remembered_not_retried_by_clock(monkeypatch):
    """No timed retry: a failed load stays failed for the process lifetime, even
    if the cause is repaired and an hour passes; recovery is a new process."""
    import os
    import subprocess
    import sys
    import time as _time
    from pathlib import Path

    from reflens.search import semantic as sem

    clock = {"now": 1000.0}
    monkeypatch.setattr(_time, "monotonic", lambda: clock["now"])
    loader = _outage(monkeypatch)
    for _ in range(3):
        emb, reason = sem.embedder_or_reason("m1")
        assert emb is None and "new session" in reason
    assert loader.n == 1
    clock["now"] += 3600
    loader.failing = False  # repair the cause WITHOUT clearing state
    emb, reason = sem.embedder_or_reason("m1")
    assert emb is None and reason == sem.REASON_LOAD_FAILED
    assert loader.n == 1
    # recovery = a second interpreter with a working loader
    root = str(Path(sem.__file__).resolve().parents[2])
    code = (
        "from reflens.search import semantic as s\n"
        "s._build_embedder = lambda n: (object(), None)\n"
        "e, r = s.embedder_or_reason('m1'); print(e is not None, r)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONPATH": root},
    )
    assert out.stdout.strip() == "True None", out.stderr


def test_constructors_never_overlap_and_failure_coalesces(monkeypatch):
    import threading

    from reflens.search import semantic as sem

    loader = _outage(monkeypatch, failing=False)
    guard = threading.Lock()
    state = {"active": 0, "max": 0}
    a_in, gate_a, b_in = threading.Event(), threading.Event(), threading.Event()

    def hook(name):
        with guard:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        try:
            if name == "A":
                a_in.set()
                gate_a.wait(10)
            elif name == "B":
                b_in.set()
        finally:
            with guard:
                state["active"] -= 1

    loader.hook = hook
    b_start = threading.Event()

    def run_b():
        b_start.set()
        sem.embedder_or_reason("B")

    ta = threading.Thread(target=lambda: sem.embedder_or_reason("A"), daemon=True)
    tb = threading.Thread(target=run_b, daemon=True)
    try:
        ta.start()
        assert a_in.wait(5), "A never entered the constructor"
        tb.start()
        assert b_start.wait(5)
        assert not b_in.wait(0.3)  # B's constructor cannot start while A holds it
        assert tb.is_alive() and sem._EMBEDDER_LOCK.locked()  # B is waiting on the lock
    finally:
        gate_a.set()
        ta.join(10)
        tb.join(10)
    assert not ta.is_alive() and not tb.is_alive()
    assert state["max"] == 1 and loader.per == {"A": 1, "B": 1}

    # 8 callers on one failing cold key: one construction, same controlled failure
    loader = _outage(monkeypatch)
    barrier = threading.Barrier(8)
    results = []

    def caller():
        barrier.wait(5)
        results.append(sem.embedder_or_reason("cold"))

    ts = [threading.Thread(target=caller, daemon=True) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert not any(t.is_alive() for t in ts)
    assert loader.per == {"cold": 1}
    assert results == [(None, sem.REASON_LOAD_FAILED)] * 8


def test_outcome_cache_eviction_and_bound(monkeypatch):
    from reflens.search import semantic as sem

    loader = _outage(monkeypatch, failing={"A"})
    assert sem.embedder_or_reason("A") == (None, sem.REASON_LOAD_FAILED)
    assert loader.per == {"A": 1}
    loader.failing = False  # repair; resident failure is still served from the LRU
    assert sem.embedder_or_reason("A")[0] is None and loader.per["A"] == 1
    for i in range(sem._CACHE_MAX):
        assert sem.embedder_or_reason(f"other-{i}")[0] is not None  # evicts A
    assert "A" not in sem._OUTCOMES
    emb, reason = sem.embedder_or_reason("A")  # cold again: exactly one reconstruction
    assert emb is not None and reason is None and loader.per["A"] == 2
    assert sem.embedder_or_reason("A")[0] is emb and loader.per["A"] == 2  # next hit: none
    # failures share the same bound
    _outage(monkeypatch)
    for i in range(12):
        sem.embedder_or_reason(f"bad-{i}")
    assert len(sem._OUTCOMES) <= sem._CACHE_MAX


def test_backend_import_failure_is_remembered(monkeypatch):
    """A missing backend is one failed load like any other: 3 requests, 1 attempt."""
    import sys
    from unittest.mock import patch

    from reflens.search import semantic as sem

    sem._reset_for_tests()
    monkeypatch.setitem(sys.modules, "fastembed", None)  # import raises ImportError
    with patch.object(sem, "_build_embedder", wraps=sem._build_embedder) as b:
        results = [sem.embedder_or_reason("A") for _ in range(3)]
    assert results == [(None, sem.REASON_NOT_INSTALLED)] * 3
    assert b.call_count == 1


def test_keyboard_interrupt_leaves_no_state(monkeypatch):
    import threading

    pytest.importorskip("fastembed")
    import fastembed

    from reflens.search import semantic as sem

    sem._reset_for_tests()

    class Interrupt:
        def __init__(self, *a, **k):
            raise KeyboardInterrupt

    monkeypatch.setattr(fastembed, "TextEmbedding", Interrupt)
    with pytest.raises(KeyboardInterrupt):
        sem.embedder_or_reason("kb")
    assert sem._EMBEDDER_LOCK.acquire(False)  # lock was released
    sem._EMBEDDER_LOCK.release()
    assert "kb" not in sem._OUTCOMES

    class Ok:
        def __init__(self, *a, **k):
            pass

    monkeypatch.setattr(fastembed, "TextEmbedding", Ok)
    out = []
    t = threading.Thread(target=lambda: out.append(sem.embedder_or_reason("kb")))
    t.start()
    t.join(10)
    assert out and out[0][0] is not None


def test_unusable_cache_path_degrades_with_warning(fake_index, monkeypatch, tmp_path):
    import sys
    from pathlib import Path

    pytest.importorskip("fastembed")
    from reflens.search import semantic as sem

    sem._reset_for_tests()
    afile = tmp_path / "afile"
    afile.write_text("x")
    bad = afile / "sub"  # parent is a regular file
    monkeypatch.setenv("REFLENS_MODEL_CACHE", str(bad))
    failed = []
    orig = Path.mkdir

    def spy(self, *a, **k):
        try:
            return orig(self, *a, **k)
        except OSError:
            # only count reflens' own mkdir (not fastembed's, which hits the same path)
            if sys._getframe(1).f_code.co_name == "model_cache_dir":
                failed.append(str(self))
            raise

    monkeypatch.setattr(Path, "mkdir", spy)
    with Repo.open(fake_index) as r:
        assert r.db.has_embeddings()
        hits, warns = r.search_with_diagnostics("helper", k=3)
        assert hits and warns == [sem.REASON_LOAD_FAILED]
    assert failed == [str(bad)]  # the actual failing mkdir was reached


def test_mcp_surface_during_outage(fake_index, monkeypatch):
    import re

    from reflens.mcp.server import handle_call

    _outage(monkeypatch)
    with Repo.open(fake_index) as r:
        assert r.db.has_embeddings()
    row = re.compile(r"\[\w+/lexical\] pkg/util\.py:\d+-\d+")
    base = {"repo": fake_index, "query": "helper"}
    text, err = handle_call("reflens_search", {**base, "mode": "lexical"})
    assert err is False and row.search(text) and "degraded" not in text
    text, err = handle_call("reflens_search", {**base, "mode": "semantic"})
    assert err is True and "new session" in text and "pkg/util.py" not in text
    for mode in ("auto", "hybrid"):
        text, err = handle_call("reflens_search", {**base, "mode": mode})
        assert err is False and row.search(text), text
        assert text.count("degraded") == 1 and "new session" in text


def test_name_and_exception_sentinels_not_logged(monkeypatch, caplog):
    from reflens.search import semantic as sem

    caplog.set_level("DEBUG")
    _real_outage(monkeypatch, OSError("EXC-SENTINEL-77"))
    sem.embedder_or_reason("NAME-SENTINEL-42")
    assert "NAME-SENTINEL-42" not in caplog.text and "EXC-SENTINEL-77" not in caplog.text


def test_cache_path_precedence(monkeypatch, tmp_path):
    from reflens.search import semantic as sem

    home, a, b = tmp_path / "home", tmp_path / "a", tmp_path / "b"
    monkeypatch.setenv("HOME", str(home))  # default path must never touch the real $HOME
    monkeypatch.delenv("REFLENS_MODEL_CACHE", raising=False)
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(a))
    assert sem.model_cache_dir() == str(a)
    monkeypatch.setenv("REFLENS_MODEL_CACHE", str(b))
    assert sem.model_cache_dir() == str(b)  # REFLENS_MODEL_CACHE wins
    monkeypatch.delenv("REFLENS_MODEL_CACHE")
    monkeypatch.delenv("FASTEMBED_CACHE_PATH")
    assert sem.model_cache_dir() == str(home / ".reflens" / "models")


def test_model_staged_only_in_fastembed_cache_path_works_offline(sample_repo, monkeypatch, tmp_path):
    import shutil

    pytest.importorskip("fastembed")
    pytest.importorskip("numpy")
    from reflens.search import semantic as sem

    src = _real_model_available()
    staged = tmp_path / "staged"
    shutil.copytree(src, staged, symlinks=True)
    monkeypatch.delenv("REFLENS_MODEL_CACHE", raising=False)
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(staged))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    sem._reset_for_tests()
    assert sem.model_cache_dir() == str(staged)
    ingest_source("stg", str(sample_repo), semantic=True)
    with Repo.open("stg") as r:
        hits, warns = r.search_with_diagnostics("the engine that runs things", k=5, mode="semantic")
    assert warns == [] and any(h.name == "Engine" and h.source == "semantic" for h in hits)


def test_healthy_stdio_wire_smoke(sample_repo, monkeypatch):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    pytest.importorskip("fastembed")
    pytest.importorskip("numpy")
    from reflens.search import semantic as sem

    _real_model_available()
    ingest_source("wire", str(sample_repo), semantic=True)
    root = str(Path(sem.__file__).resolve().parents[2])
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "reflens_search",
                    "arguments": {"repo": "wire", "query": "the engine that runs things"}}},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "reflens", "serve"],
        input="\n".join(json.dumps(x) for x in reqs) + "\n",
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "PYTHONPATH": root},
    )
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.split("\n")
    assert lines[-1] == "" and all(ln for ln in lines[:-1]), repr(proc.stdout)  # no blank lines
    msgs = [json.loads(ln) for ln in lines[:-1]]  # every stdout line is JSON-RPC, unfiltered
    assert [m["id"] for m in msgs] == [1, 2]
    assert all(m["jsonrpc"] == "2.0" and "error" not in m for m in msgs)
    result = msgs[1]["result"]
    assert result["isError"] is False
    text = result["content"][0]["text"]
    assert "[symbol/semantic]" in text and "Engine" in text and "degraded" not in text
