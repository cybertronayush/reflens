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
    """Index has vectors but the embedding backend cannot be loaded."""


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
_EMBEDDERS: dict = {}
_LAST_ERROR: Optional[str] = None


def last_error() -> Optional[str]:
    """Why the embedder is unavailable (None if the last attempt succeeded)."""
    return _LAST_ERROR


def _build_embedder(model_name: Optional[str]) -> Optional[Embedder]:
    global _LAST_ERROR
    try:
        import numpy  # noqa: F401  (required for storage/search)
        import fastembed  # noqa: F401
    except Exception as e:
        _LAST_ERROR = f"embedding backend not installed ({type(e).__name__}: {e})"
        _log.warning("semantic search disabled: %s", _LAST_ERROR)
        return None
    try:
        emb = Embedder(model_name or DEFAULT_MODEL)
        _LAST_ERROR = None
        return emb
    except Exception as e:
        _LAST_ERROR = f"embedding model failed to load ({type(e).__name__}: {e})"
        _log.warning("semantic search disabled: %s", _LAST_ERROR)
        return None


def get_embedder(model_name: Optional[str] = None) -> Optional[Embedder]:
    """Return a (cached) Embedder, or None if the backend/model can't be loaded
    (reason in ``last_error()``).

    Only successes are cached, so a transient failure (model cache purged,
    network down during first download) is retried on the next call instead of
    poisoning the long-lived MCP server until restart. The lock serializes
    construction so the pre-warm thread and a first query can't double-load.
    """
    with _EMBEDDER_LOCK:
        emb = _EMBEDDERS.get(model_name)
        if emb is None:
            emb = _build_embedder(model_name)
            if emb is not None:
                _EMBEDDERS[model_name] = emb
        return emb
