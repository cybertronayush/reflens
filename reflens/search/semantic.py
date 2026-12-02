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
    that silently fails to load. Precedence: REFLENS_MODEL_CACHE, then an
    existing FASTEMBED_CACHE_PATH (so already-provisioned caches keep working),
    then ~/.reflens/models. Caches are never copied or deleted."""
    d = (
        os.environ.get("REFLENS_MODEL_CACHE")
        or os.environ.get("FASTEMBED_CACHE_PATH")
        or str(Path.home() / ".reflens" / "models")
    )
    Path(d).mkdir(parents=True, exist_ok=True)
    return d


class SemanticUnavailable(RuntimeError):
    """Semantic search cannot run. The message is a controlled, actionable reason
    (never raw dependency exception text, which may embed paths or content)."""


# Controlled reason strings. Raw exception text is deliberately never surfaced.
_RETRY_HINT = "fix the cause, then start a new session or re-run the CLI command to retry"
REASON_NOT_INSTALLED = (
    "embedding backend not installed (pip install 'reflens[semantic]'); " + _RETRY_HINT
)
REASON_LOAD_FAILED = (
    "embedding model failed to load (model cache missing or corrupt, or download "
    "failed; check REFLENS_MODEL_CACHE / ~/.reflens/models and network); " + _RETRY_HINT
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
_CACHE_MAX = 4  # one bounded LRU of load outcomes (successes AND failures)
_OUTCOMES: "OrderedDict[str, tuple]" = OrderedDict()  # name -> (embedder|None, reason|None)


def _reset_for_tests() -> None:
    with _EMBEDDER_LOCK:
        _OUTCOMES.clear()


def _build_embedder(name: str) -> "tuple[Optional[Embedder], Optional[str]]":
    # Logs carry only controlled text and the exception type: never the model
    # name or raw exception text (either may embed paths or content).
    try:
        import numpy  # noqa: F401  (required for storage/search)
        import fastembed  # noqa: F401
    except Exception as e:
        _log.warning("semantic backend unavailable: not installed (%s)", type(e).__name__)
        return None, REASON_NOT_INSTALLED
    try:
        return Embedder(name), None
    except Exception as e:
        _log.warning("semantic embedding model failed to load (%s)", type(e).__name__)
        return None, REASON_LOAD_FAILED


def embedder_or_reason(
    model_name: Optional[str] = None,
) -> "tuple[Optional[Embedder], Optional[str]]":
    """Return ``(embedder, None)`` or ``(None, reason)``.

    One 4-entry LRU remembers load outcomes, failures included, for the life of
    the process (one MCP session or one CLI run): a failed load is not re-attempted
    on every query, and the reason says how to retry (new session / re-run).
    A missing backend (import failure) is cheap and not remembered. Construction
    is serialized under the lock, so loads never overlap.
    """
    name = model_name or DEFAULT_MODEL
    with _EMBEDDER_LOCK:
        hit = _OUTCOMES.get(name)
        if hit is not None:
            _OUTCOMES.move_to_end(name)
            return hit
        emb, reason = _build_embedder(name)
        if reason == REASON_NOT_INSTALLED:
            return None, reason
        _OUTCOMES[name] = (emb, reason)
        while len(_OUTCOMES) > _CACHE_MAX:
            _OUTCOMES.popitem(last=False)
        return emb, reason


def get_embedder(model_name: Optional[str] = None) -> Optional[Embedder]:
    """Return a (cached) Embedder, or None if the optional backend isn't usable.
    Use ``embedder_or_reason`` when the failure reason matters."""
    return embedder_or_reason(model_name)[0]
