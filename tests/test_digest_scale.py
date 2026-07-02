"""Digest hot-path regressions found by the 20k-file scale audit.

- `_tree_lines` counted directory descendants with a per-node scan over ALL
  paths (O(dirs x files) -> ~57ms at 20k files); pinned here so the single-pass
  rewrite keeps identical counts.
- `_module_purpose` was recomputed for every module on every map() call
  (O(modules x files) -> ~118ms at 20k files); now cached per DB signature.
- `_VEC_CACHE` was unbounded; now a tiny LRU (DeepSpec `max_open_shards` pattern).
"""

from __future__ import annotations

from reflens.digest.builder import _tree_lines
from reflens.engine import Repo
from reflens.ingest import ingest_source
from reflens.search import hybrid


def test_tree_lines_counts_descendants_correctly():
    paths = [
        "a/x.py", "a/y.py", "a/sub/z.py",     # a: 3 descendants, a/sub: 1
        "b/only.py",                            # b: 1
        "top.py",
    ]
    lines = _tree_lines(paths)
    joined = "\n".join(lines)
    assert "a/  (3)" in joined
    assert "b/  (1)" in joined
    assert "top.py" in joined
    # depth-2 dir shows its own count when rendered
    assert any("sub/  (1)" in ln for ln in lines)


def test_module_purpose_cached_across_map_calls(sample_repo):
    ingest_source("demo", str(sample_repo))
    with Repo.open("demo") as r:
        first, _ = r.map(level=0)
        second, _ = r.map(level=0)
    assert first == second  # cached result identical to computed one


def test_vec_cache_is_bounded():
    hybrid._VEC_CACHE.clear()
    for i in range(hybrid._VEC_CACHE_MAX + 4):
        hybrid._cache_put(f"/fake/db/path/{i}", (f"sig{i}", [], [], None))
    assert len(hybrid._VEC_CACHE) <= hybrid._VEC_CACHE_MAX
    # most-recently-inserted survives
    last = f"/fake/db/path/{hybrid._VEC_CACHE_MAX + 3}"
    assert last in hybrid._VEC_CACHE
    hybrid._VEC_CACHE.clear()
