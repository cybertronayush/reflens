"""Lossless-contract regression: files must never be SILENTLY invisible.

Audit finding: git-aware walking used `git ls-files` (tracked only), so an
untracked-but-present file was neither indexed nor declared-skipped — silent
omission, violating the "reported, not silently dropped" contract. The walker
must see the directory as the developer does: tracked + untracked-unignored,
with .gitignore'd files excluded by design (they are not source).
"""

from __future__ import annotations

import subprocess

import pytest

from reflens.engine import Repo
from reflens.ingest import ingest_source


@pytest.fixture
def git_repo(tmp_path):
    root = tmp_path / "gr"
    root.mkdir()
    (root / "tracked.py").write_text("def tracked(): pass\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
        cwd=root, check=True,
    )
    return root


def test_untracked_file_is_ingested(git_repo):
    (git_repo / "untracked_new.py").write_text("def brand_new(): pass\n", encoding="utf-8")
    ingest_source("demo", str(git_repo))
    with Repo.open("demo") as r:
        paths = {row["path"] for row in r.db.list_files()}
    assert "tracked.py" in paths
    assert "untracked_new.py" in paths, "untracked-but-present source must be seen"


def test_gitignored_file_stays_excluded(git_repo):
    (git_repo / ".gitignore").write_text("*.log\nsecrets.py\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=git_repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "gi"],
        cwd=git_repo, check=True,
    )
    (git_repo / "noise.log").write_text("log line\n", encoding="utf-8")
    (git_repo / "secrets.py").write_text("KEY = 'x'\n", encoding="utf-8")
    ingest_source("demo", str(git_repo))
    with Repo.open("demo") as r:
        paths = {row["path"] for row in r.db.list_files()}
    assert "noise.log" not in paths  # ignored => not source, stays out
    assert "secrets.py" not in paths
    assert "tracked.py" in paths


def test_deleted_but_tracked_file_is_declared_not_silent(git_repo):
    (git_repo / "gone.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "gone.py"], cwd=git_repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add"],
        cwd=git_repo, check=True,
    )
    (git_repo / "gone.py").unlink()  # tracked in git, missing on disk
    res = ingest_source("demo", str(git_repo))
    with Repo.open("demo") as r:
        paths = {row["path"] for row in r.db.list_files()}
    assert "gone.py" not in paths
    assert any("gone.py" in s for s in res.skipped)  # declared, not silent
