# Changelog

All notable changes to reflens are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/); versioning is
[SemVer](https://semver.org/).

## [Unreleased]

### Fixed
- Semantic search silently returned nothing when the embedding model failed to
  load (fastembed's default cache lives in the OS temp dir, which gets purged).
  Explicit `mode=semantic` now errors with an actionable reason; auto/hybrid keep
  lexical hits and add one warning. Load outcomes (including failures) are kept in
  a 4-entry LRU per process: fix the cause, then start a new session or re-run the
  CLI command to retry. The semantic loader and inference diagnostics no longer
  include the raw model name or exception text in reflens logs or responses.

### Changed
- Default model cache is now `~/.reflens/models` (was fastembed's temp-dir
  default). Precedence: `REFLENS_MODEL_CACHE`, then an existing
  `FASTEMBED_CACHE_PATH`, then `~/.reflens/models`. Existing caches are never
  copied or deleted; the model re-downloads once if it is not in the new path.

## [0.6.0] — 2026-06-29

### Changed — reflens is now the DEFAULT retrieval path after `reflens install`
- Host guidance (AGENTS.md / CLAUDE.md) rewritten with explicit precedence:
  reference/external-repo questions go to reflens FIRST (`reflens_list` →
  navigation-first map/drill → read); clone+grep only if reflens is unavailable,
  and only with a disclosure. Un-indexed repos route to `reflens add`, not to a
  silent fallback. Navigation-first is stated with its measured basis (~2× over
  search-alone). Idempotent refresh of existing guidance blocks verified live.
- Tool descriptions + guidance now label all returned repo content as untrusted
  third-party data, not instructions (prompt-injection hygiene).

### Fixed
- A mid-run semantic failure (ONNX/OOM) now degrades to a lexical index with a
  warning instead of aborting the completed lossless build; no fingerprint is
  written, so the next ingest re-embeds cleanly (no trusted partials).
- Digest module purposes are never blank: falls back to `contains: <subpackages>`.

### Performance (measured at 100,000 files / 300,000 symbols)
- Rendered-map cache per DB signature: repeat `map()` **141.7ms → ~0ms** at 100k
  files (invalidates on re-ingest; bounded).
- 100k stress: ingest 47.6s (**2,100 files/s**), peak RSS **120MB flat**,
  `verify` 100,000/100,000 lossless in 6.1s, search 4.4ms, brute-force cosine
  over 100k vectors 14.2ms (ANN not yet needed).
- fastembed process-parallelism evaluated and REJECTED: workers crash under
  spawn/forkserver (the MCP server's context); first-build embedding stays
  ORT-multithreaded, incremental re-ingest remains the designed fast path.

## [0.5.0] — 2026-06-29

### Fixed (from a full losslessness + scale audit)
- **Untracked files are no longer silently invisible.** Git-aware walking used
  `git ls-files` (tracked only), so a new not-yet-added file was neither indexed
  nor declared-skipped — silent omission. The walker now sees the directory as
  the developer does (`--cached --others --exclude-standard`): tracked plus
  untracked-unignored; `.gitignore`d files stay excluded by design.

### Performance (measured on a 20,003-file stress repo)
- `map()` hot path at scale: **~214ms → ~25ms (8.5×)**. `_module_purpose` was
  O(modules × files) per call and `_tree_lines` rebuilt prefix counts per call;
  both are now signature-keyed-cached, and tree descendant counts are computed
  in one pass instead of a per-directory scan.
- `_VEC_CACHE` is now a bounded LRU (8 entries; the DeepSpec `max_open_shards`
  pattern) — a long-lived MCP server touching many semantic repos no longer
  grows unboundedly (each entry can be tens of MB).

### Audit results (recorded for the release)
- Stress: 20k files ingested in 9.7s (**2,053 files/s**), peak RSS **186MB**
  (flat, streaming), `verify` lossless 20,003/20,003 in 0.9s, exact-token search
  0.7ms, byte-exact read confirmed.
- Cold semantic vector load (24k symbols): 76ms / 38MB float32 — an mmap
  sidecar (DeepSpec `CacheDataset` pattern) is measured-unjustified at this
  scale and documented as the upgrade path at ~10×.

## [0.4.0] — 2026-06-29

### Added
- **Dependency-aware retrieval (`diversify`, opt-in).** RRF scores each hit
  independently, so a top-k list can be dominated by near-duplicates (e.g.
  several tests of the same function) — the retrieval analog of DSpark's
  "multi-modal collision". `search(..., diversify=True)` (also a `reflens_search`
  tool flag) re-ranks by Maximal Marginal Relevance — conditioning result *k* on
  results 1..*k*−1, DSpark's semi-autoregressive head — and trims the redundant/
  low-value tail via a marginal-value early-stop (DSpark's greedy prefix
  scheduler). Measured on headroom (12 NL retrieval tasks): hit-rate@8 unchanged
  (10/12), **MRR 0.46 → 0.51, mean tokens-to-answer 108 → 94 (−13%)**. Default
  ranking is unchanged. Learned by auditing DeepSpec via the reflens MCP through
  the `code-review-and-quality` five-axis lens.

### Fixed
- Stale temp-build cleanup no longer deletes a **concurrent** same-repo ingest's
  live build dir: `.reflens-tmp-<repo>-<pid>` leftovers are reaped only when the
  pid is dead (and never our own / a different repo / an unparseable suffix).

## [0.3.0] — 2026-06-29

### Added
- **Incremental semantic re-ingest.** A re-ingest now reuses a symbol's prior
  embedding when its composed surface text is unchanged, so the expensive embed
  pass only runs over genuinely new/changed symbols. Measured on headroom
  (24,464 symbols): an unchanged re-ingest dropped from **~250 s to ~8 s (~30×)**
  (two runs: 255→7.6 s and 249.9→8.4 s). On by default;
  `ingest_source(..., reuse_embeddings=False)`
  forces a full embed. Inspired by content-keyed caching in the DeepSpec data
  pipeline (`jsonl_dataset` / `target_cache`).
- **Embedding pipeline fingerprint** (`embed_fingerprint`: resolved model + dim +
  pipeline version), stored per index. Reuse is refused unless the prior
  fingerprint matches exactly, so vectors are never mixed across models or across
  a change to `compose_symbol_text`. Bump `_EMBED_PIPELINE_VERSION` to force a
  clean re-embed when the embedding pipeline changes.
- `benchmark/perf_incremental.py`: reproducible full-vs-incremental measurement.

### Hardened (from an adversarial review of the reuse path)
- The prior index is opened `immutable=1` — genuinely read-only, writing no
  `-shm`/`-wal` sidecars into the live prior directory.
- Reuse-map loader degrades to a full embed (never crashes the ingest) on any
  malformed fingerprint meta, unreadable/incompatible prior index, or error; the
  file URI is properly encoded (paths with spaces/unicode no longer silently
  disable reuse); each candidate vector is length-validated against the model dim.
- A pre-0.3 index (no fingerprint) is treated as incompatible: the first
  re-ingest re-embeds once to establish the fingerprint, then reuse kicks in.

## [0.2.0] — 2026-06-29

### Added
- **Reproducible retrieval benchmark** (`benchmark/run.py`, `BENCHMARKS.md`):
  reflens hybrid search vs. the native-ripgrep baseline on 12 plain-English
  tasks over a real 1,750-file repo. Reports hit-rate@8, MRR, and tokens-to-
  answer — including the 2/12 cases reflens loses, with root cause.
- **Lossless fuzz/property tests** (`tests/test_lossless_fuzz.py`): random bytes
  across sizes (0–256 KB), pathological inputs (nulls, invalid UTF-8, BOMs),
  arbitrary unicode, content-addressing/idempotency, and corruption detection.
  Suite is now 74 tests, zero non-pytest test deps.

### Changed
- **Hybrid search now demotes test/spec files** for definition-style queries
  (`reflens/search/hybrid.py`). Test names read like the query and previously
  out-ranked implementations. The penalty preserves recall (tests still appear),
  is intent-aware (skipped when the query mentions "test"/"spec"), and is
  language-agnostic (path conventions across Python/Go/JS/Ruby/Rust). Measurably
  surfaced real implementations and improved MRR.

### Fixed
- Embedding-model mismatch between index build and query time now degrades to
  lexical retrieval instead of raising on the matmul; the build-time model is
  recorded in repo meta and reused at query time.

## [0.1.0] — initial public release

### Added
- **Two-tier engine.** Tier-1 budgeted intelligence digest (architecture brief,
  module map, mined decisions/conventions, centrality) + Tier-2 byte-exact,
  content-addressed blob store with `verify` (SHA-256 reconstruction).
- **Lossless ingest** from local directories, git URLs (auto-clone), and
  repomix `.md` dumps; streaming, with atomic-swap rebuilds.
- **Symbol extraction**: Python via `ast` (exact), markdown headings, regex
  fallback, optional tree-sitter (`[code]` extra) for more languages.
- **Internal-dependency graph** with centrality ranking (stdlib-name collision
  guard) powering "most-depended-on files".
- **Hybrid search**: FTS5 bm25 + symbol-name + opt-in symbol-surface semantic
  embeddings (`[semantic]` extra, fastembed/ONNX), fused with Reciprocal Rank
  Fusion. Symbol-level (not chunk-level) embeddings — faster and more accurate.
- **MCP stdio server** exposing 8 tools (`list`, `modules`, `map`, `search`,
  `read`, `neighbors`, `history`, `verify`) over a hand-rolled JSON-RPC loop;
  embedder prewarm; per-DB vector + signal caches keyed on file signature.
- **One-command host install** wiring OpenCode + Claude Code and writing
  AGENTS.md/CLAUDE.md usage guidance.
- **Zero required runtime dependencies** (stdlib `sqlite3`+FTS5, `ast`); extras:
  `[semantic]`, `[code]`, `[tokens]`.

[0.2.0]: https://github.com/cybertronayush/reflens/releases/tag/v0.2.0
[0.1.0]: https://github.com/cybertronayush/reflens/releases/tag/v0.1.0
