"""Optional semantic embeddings via fastembed (ONNX; no torch).

Disabled-by-default and fully optional: if fastembed/numpy aren't installed,
``get_embedder`` returns None and the system runs lexical-only. Vectors are
stored L2-normalized as float32 bytes so similarity is a plain dot product.

Search is a brute-force cosine scan in numpy — correct and simple at H1 scale
(tens of thousands of chunks). The upgrade path at larger scale is an ANN index
(e.g. hnswlib) over the same stored vectors; the storage format already supports
it (embeddings.vec is contiguous float32).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Optional

_log = logging.getLogger("reflens.semantic")

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"

# Bump whenever `compose_symbol_text` OR the embedding pipeline changes in a way
# that alters the produced vectors. Cross-ingest embedding reuse is refused
# unless the fingerprint matches, so a bump forces a clean re-embed instead of
# silently mixing vector "generations" in one index.
_EMBED_PIPELINE_VERSION = 1


def compose_symbol_text(
    kind: object, name: object, signature: object, docstring: object
) -> str:
    """The text embedded for a symbol: its kind, name, signature, and docstring —
    the distilled intent, far denser than a raw code body."""
    parts = [str(p) for p in (kind, name, signature) if p]
    text = " ".join(parts)
    if docstring:
        text += f": {docstring}"
    return text or (str(name) if name else "")


def model_cache_dir() -> str:
    """Persistent model cache. fastembed's default is under the OS temp dir,
    which macOS/Linux periodically purge, leaving dangling symlinks and a model
    that silently fails to load. Override with REFLENS_MODEL_CACHE."""
    d = os.environ.get("REFLENS_MODEL_CACHE") or str(Path.home() / ".reflens" / "models")
    Path(d).mkdir(parents=True, exist_ok=True)
    return d


class SemanticUnavailable(RuntimeError):
    """Semantic search cannot run. The message is a controlled, actionable reason
    (never raw dependency exception text, which may embed paths or content)."""


# Controlled reason strings. Raw exception text is deliberately never surfaced.
REASON_NOT_INSTALLED = (
    "embedding backend not installed (pip install 'reflens[semantic]')"
)
REASON_LOAD_FAILED = (
    "embedding model failed to load (model cache missing or corrupt, or download "
    "failed; check REFLENS_MODEL_CACHE / ~/.reflens/models and network)"
)
REASON_INFERENCE_FAILED = "embedding model failed while embedding the query"
REASON_NO_VECTORS = (
    "this index has no semantic vectors; re-ingest with semantic enabled "
    "(reflens add ... --semantic)"
)
REASON_DIM_MISMATCH = (
    "index vectors do not match the loaded embedding model; re-ingest with semantic enabled"
)


class Embedder:
    def __init__(self, model_name: str) -> None:
        from fastembed import TextEmbedding  # type: ignore

        self._model = TextEmbedding(model_name=model_name, cache_dir=model_cache_dir())
        self.model_name = model_name
        self._dim: Optional[int] = None

    @property
    def dim(self) -> int:
        if self._dim is None:
            vecs = self.embed(["dimension probe"])
            self._dim = len(vecs[0]) // 4  # float32 => 4 bytes each
        return self._dim

    def embed(self, texts: list[str]) -> list[bytes]:
        import numpy as np  # type: ignore

        out: list[bytes] = []
        for vec in self._model.embed(texts):
            arr = np.asarray(vec, dtype="float32")
            norm = float(np.linalg.norm(arr))
            if norm > 0:
                arr = arr / norm
            out.append(arr.astype("float32").tobytes())
        return out

    def embed_query(self, text: str) -> bytes:
        return self.embed([text])[0]


def embed_fingerprint(embedder: Embedder) -> str:
    """Identity of the vector-producing pipeline: resolved model, dim, version.

    Two indexes with the same fingerprint produce byte-identical vectors for the
    same input text, so a stored vector is reuse-compatible across ingests iff
    the fingerprints match. Uses the *resolved* model name (not a nullable
    request), so the default-model case can't be confused with a different model
    that happens to share a dimension.
    """
    return f"{embedder.model_name}|{embedder.dim}|v{_EMBED_PIPELINE_VERSION}"


_EMBEDDER_LOCK = threading.Lock()
_CACHE_MAX = 4  # bounded LRU of loaded models, keyed by resolved model name
_RETRY_COOLDOWN_S = 30.0  # don't re-attempt a failed load on every query
_EMBEDDERS: "OrderedDict[str, Embedder]" = OrderedDict()
_FAILURES: dict = {}  # resolved model name -> (retry_not_before_monotonic, reason)


def _reset_for_tests() -> None:
    with _EMBEDDER_LOCK:
        _EMBEDDERS.clear()
        _FAILURES.clear()


def _build_embedder(name: str) -> "tuple[Optional[Embedder], Optional[str]]":
    try:
        import numpy  # noqa: F401  (required for storage/search)
        import fastembed  # noqa: F401
    except Exception as e:
        _log.warning("semantic backend unavailable: not installed (%s)", type(e).__name__)
        return None, REASON_NOT_INSTALLED
    try:
        return Embedder(name), None
    except Exception as e:
        _log.warning("semantic model %s failed to load (%s)", name, type(e).__name__)
        return None, REASON_LOAD_FAILED


def embedder_or_reason(
    model_name: Optional[str] = None,
) -> "tuple[Optional[Embedder], Optional[str]]":
    """Return ``(embedder, None)`` or ``(None, reason)``.

    Successes are cached (bounded LRU). A failure is remembered per model for a
    short cooldown, so a purged cache doesn't make every query on the serial MCP
    loop re-attempt a slow load, yet a fix (or restored network) is picked up
    after the cooldown without a restart. Same-model concurrent loads coalesce:
    the lock is held through the load, and waiters see the cached result/failure.
    """
    name = model_name or DEFAULT_MODEL
    with _EMBEDDER_LOCK:
        emb = _EMBEDDERS.get(name)
        if emb is not None:
            _EMBEDDERS.move_to_end(name)
            return emb, None
        failed = _FAILURES.get(name)
        if failed is not None and time.monotonic() < failed[0]:
            return None, failed[1]
        emb, reason = _build_embedder(name)
        if emb is None:
            _FAILURES[name] = (time.monotonic() + _RETRY_COOLDOWN_S, reason)
            return None, reason
        _FAILURES.pop(name, None)
        _EMBEDDERS[name] = emb
        while len(_EMBEDDERS) > _CACHE_MAX:
            _EMBEDDERS.popitem(last=False)
        return emb, None


def get_embedder(model_name: Optional[str] = None) -> Optional[Embedder]:
    """Return a (cached) Embedder, or None if the optional backend isn't usable.
    Use ``embedder_or_reason`` when the failure reason matters."""
    return embedder_or_reason(model_name)[0]
