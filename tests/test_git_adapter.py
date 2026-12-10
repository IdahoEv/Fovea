"""Tests for remote-URL slug parsing in the git worktree adapter."""

from __future__ import annotations

import pytest

from fovea.adapters.worktree.git import slug_from_remote_url


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("git@github.com:IdahoEv/Fovea.git", "IdahoEv/Fovea"),
        ("https://github.com/IdahoEv/Fovea.git", "IdahoEv/Fovea"),
        ("https://github.com/IdahoEv/Fovea", "IdahoEv/Fovea"),
        ("ssh://git@github.com/acme/widget.git", "acme/widget"),
        ("", ""),
    ],
)
def test_slug_from_remote_url(url: str, slug: str) -> None:
    assert slug_from_remote_url(url) == slug
