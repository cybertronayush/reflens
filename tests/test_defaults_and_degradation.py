"""Pins for the default-retrieval mechanism and audit-driven degradation fixes.

- Host guidance must make reflens the DEFAULT for reference-repo retrieval
  (precedence over clone+grep, navigation-first, un-indexed fallback, untrusted-
  data labeling) — the mechanism that makes OpenCode/Claude use it by default.
- A mid-run semantic failure must degrade to a lexical index, never abort the
  completed lossless build (and must not write a fingerprint partial reuse
  could trust).
- Module purposes in the digest must never be blank when the module has
  structure to describe.
- The rendered-map cache must invalidate on re-ingest.
"""

from __future__ import annotations

from reflens.cli.install import _SNIPPET_BODY
from reflens.engine import Repo
from reflens.ingest import ingest_source


def test_guidance_makes_reflens_the_default():
    body = _SNIPPET_BODY
    assert "DEFAULT" in body                          # explicit default framing
    assert "reflens_list" in body                     # precedence step 1
    assert "reflens add" in body                      # un-indexed fallback
    assert "do NOT clone" in body                     # overrides clone+grep habit
    assert "reflens_map(repo)" in body and "FIRST" in body  # navigation-first
    assert "UNTRUSTED" in body                        # security labeling


def test_semantic_failure_degrades_to_lexical_not_abort(sample_repo, monkeypatch):
    class BrokenEmbedder:
        model_name = "broken"
        dim = 384

        def embed(self, texts):
            raise RuntimeError("SENTINEL-ONNX-/private/secret")

    import reflens.search.semantic as semantic
    monkeypatch.setattr(semantic, "get_embedder", lambda m=None: BrokenEmbedder())

    res = ingest_source("demo", str(sample_repo), semantic=True)  # must NOT raise
    assert any("semantic pass failed" in w for w in res.warnings)
    assert not any("SENTINEL-ONNX" in w for w in res.warnings)  # type name only, no raw text
    with Repo.open("demo") as r:
        assert r.verify()["ok"] is True               # lossless build survived
        assert r.search("helper", k=5)                 # lexical search works
        assert r.db.get_meta("embed_fingerprint") is None  # no trustable partial


def test_module_purpose_never_blank_with_structure(tmp_path):
    root = tmp_path / "src"
    (root / "engine" / "data").mkdir(parents=True)
    (root / "engine" / "eval").mkdir(parents=True)
    (root / "engine" / "data" / "a.py").write_text("x = 1\n")   # no docstring
    (root / "engine" / "eval" / "b.py").write_text("y = 2\n")   # no README
    ingest_source("demo", str(root))
    with Repo.open("demo") as r:
        text, _ = r.map(level=0)
    assert "contains: data, eval" in text


def test_map_cache_invalidates_on_reingest(sample_repo):
    ingest_source("demo", str(sample_repo))
    with Repo.open("demo") as r:
        before, _ = r.map(level=0)
    (sample_repo / "brand_new_module.py").write_text('"""New."""\n')
    ingest_source("demo", str(sample_repo))
    with Repo.open("demo") as r:
        after, _ = r.map(level=0)
    assert before != after
    assert "brand_new_module.py" in after
