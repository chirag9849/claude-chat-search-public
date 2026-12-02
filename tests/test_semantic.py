"""Meaning search. Skipped when fastembed is not installed or the model cannot be downloaded."""

from __future__ import annotations

import pytest

from chatsearch import semantic
from chatsearch.search import search
from tests.conftest import SESSION_B, WEB_A, WEB_B

pytestmark = pytest.mark.skipif(not semantic.available(), reason="fastembed not installed")


@pytest.fixture
def embedded(store):
    logs = []
    if not semantic.update(store, log=logs.append):  # no network for the one-time model download
        pytest.skip("embedding model unavailable: " + (logs[-1] if logs else ""))
    return store


def _top(res):
    return res["results"][0]["id"] if res["results"] else None


def test_meaning_finds_chats_without_shared_words(embedded):
    assert _top(search(embedded, "letter to the person I rent my flat from", mode="meaning")) == f"web:{WEB_B}"
    assert _top(search(embedded, "website menu bar on phones", mode="meaning")) == f"cc:{SESSION_B}"
    assert _top(search(embedded, "presentation for a startup competition", mode="meaning")) == f"web:{WEB_A}"


def test_hybrid_reports_reasons(embedded):
    r = search(embedded, "presentation for a startup competition")["results"][0]
    assert r["id"] == f"web:{WEB_A}" and "meaning" in r["why"]


def test_reembed_only_changed(embedded):
    assert semantic.update(embedded, log=lambda m: None) == 0


def _no_download(monkeypatch):
    import fastembed

    def fail(*a, **kw):
        raise ValueError("Could not load model from any source.")

    monkeypatch.setattr(fastembed, "TextEmbedding", fail)
    monkeypatch.setattr(semantic, "_model_cache", {})


def test_offline_first_run_explains_and_keeps_keyword_search(store, monkeypatch):
    _no_download(monkeypatch)
    logs = []
    assert semantic.update(store, log=logs.append) == 0
    assert any("download failed" in m and "--no-semantic" in m for m in logs)
    res = search(store, "navbar")  # keyword search still answers
    assert res["results"]


def test_search_survives_a_missing_model(embedded, monkeypatch):
    _no_download(monkeypatch)
    res = search(embedded, "navbar")
    assert res["results"] and "meaning" not in res["modes_used"]
    assert any("Meaning search is unavailable" in n for n in res["notices"])
