"""Retrieval: lexical FTS5 always; optional semantic vectors; RRF hybrid."""

from __future__ import annotations

from .hybrid import search, search_with_diagnostics

__all__ = ["search", "search_with_diagnostics"]
