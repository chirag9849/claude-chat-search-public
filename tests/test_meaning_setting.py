"""The meaning-search switch and the meaning list, with a fake embedding model (no download, no network).

The fake model maps words to a handful of made-up "ideas", so "tenant lease" lands near the chat about a
landlord although the two share no word. That is the job the real model does; the tests check the plumbing
around it: the switch, the fallback when the package is missing, incremental embedding and the fused ranking.
"""

from __future__ import annotations

import json

import pytest

from chatsearch import cli, indexer, semantic
from chatsearch.search import search
from tests.conftest import SESSION_A, WEB_A, WEB_B

IDEAS = {
    "housing": {"landlord", "rent", "rented", "flat", "owner", "tenant", "lease", "hike"},
    "pitch": {"pitch", "slides", "deck", "startup", "presentation", "competition"},
    "finance": {"dcf", "valuation", "wacc", "cash", "flow", "discounted"},
    "language": {"translate", "translation", "hindi", "email"},
}
NAMES = list(IDEAS)


class FakeModel:
    def _vec(self, text):
        np = pytest.importorskip("numpy")
        words = {w.strip(".,:?!").lower() for w in text.split()}
        v = np.zeros(len(NAMES) + 1, dtype=np.float32)
        for i, n in enumerate(NAMES):
            v[i] = len(words & IDEAS[n])
        v[-1] = 0.05  # never all zero
        return v

    def passage_embed(self, texts, batch_size=64):
        return [self._vec(t) for t in texts]

    def query_embed(self, texts):
        return [self._vec(t) for t in texts]


@pytest.fixture
def fake_model(monkeypatch):
    pytest.importorskip("numpy")
    monkeypatch.setattr(semantic, "available", lambda: True)
    monkeypatch.setattr(semantic, "_model", lambda name: FakeModel())
    semantic._matrix_cache.clear()
    yield
    semantic._matrix_cache.clear()


def _ids(res):
    return [r["id"] for r in res["results"]]


# ---- the switch --------------------------------------------------------------------------------

def test_default_is_auto_and_follows_the_install(env, monkeypatch):
    assert semantic.setting() == "auto"
    monkeypatch.setattr(semantic, "available", lambda: False)
    assert not semantic.enabled()
    monkeypatch.setattr(semantic, "available", lambda: True)
    assert semantic.enabled()


def test_config_and_environment_switch_it(env, monkeypatch):
    monkeypatch.setattr(semantic, "available", lambda: True)
    indexer.save_config({"meaning": "off"})
    assert semantic.setting() == "off" and not semantic.enabled()
    indexer.save_config({"meaning": False})
    assert not semantic.enabled()
    indexer.save_config({"meaning": "nonsense"})
    assert semantic.setting() == "auto"
    monkeypatch.setenv("CHATSEARCH_MEANING", "off")
    assert not semantic.enabled()
    monkeypatch.setenv("CHATSEARCH_MEANING", "ON")
    indexer.save_config({"meaning": "off"})
    assert semantic.enabled()  # the environment wins over the file


def test_broken_config_falls_back_to_auto(env):
    from chatsearch import paths

    paths.config_path().parent.mkdir(parents=True, exist_ok=True)
    paths.config_path().write_text("{not json", encoding="utf-8")
    assert semantic.setting() == "auto"


def test_cli_writes_the_setting_and_keeps_other_keys(env, capsys):
    indexer.save_config({"exports": [], "claude_code_dirs": ["X"]})
    cli.main(["meaning", "off"])
    from chatsearch import paths

    cfg = json.loads(paths.config_path().read_text(encoding="utf-8"))
    assert cfg["meaning"] == "off" and cfg["claude_code_dirs"] == ["X"]
    assert "off" in capsys.readouterr().out
    cli.main(["meaning"])
    assert "setting: off" in capsys.readouterr().out


# ---- the meaning list ------------------------------------------------------------------------

def test_a_same_meaning_search_finds_the_chat_only_with_meaning_on(store, fake_model):
    assert semantic.update(store, log=lambda m: None) > 0
    hit = search(store, "tenant lease")
    assert _ids(hit)[0] == f"web:{WEB_B}" and "meaning" in hit["results"][0]["why"]
    indexer.save_config({"meaning": "off"})
    off = search(store, "tenant lease")
    assert f"web:{WEB_B}" not in _ids(off) and "meaning" not in off["modes_used"]


def test_package_missing_behaves_exactly_like_keyword_only(store, fake_model, monkeypatch):
    semantic.update(store, log=lambda m: None)
    monkeypatch.setattr(semantic, "available", lambda: False)
    a = search(store, "pitch deck")
    indexer.save_config({"meaning": "off"})
    monkeypatch.setattr(semantic, "available", lambda: True)
    b = search(store, "pitch deck")
    assert _ids(a) == _ids(b) and a["modes_used"] == b["modes_used"] == ["keyword", "files"]


def test_exact_words_keep_their_chat_first(store, fake_model):
    semantic.update(store, log=lambda m: None)
    for q, want in (("Northwind", f"cc:{SESSION_A}"), ("fintrail", f"web:{WEB_A}"), ("landlord", f"web:{WEB_B}")):
        assert _ids(search(store, q))[0] == want, q


def test_embedding_is_incremental(store, fake_model):
    assert semantic.update(store, log=lambda m: None) > 0
    assert semantic.update(store, log=lambda m: None) == 0  # nothing changed: nothing embedded again
    store.db.execute("UPDATE conversations SET sig='changed' WHERE id=?", (f"web:{WEB_B}",))
    store.commit()
    n = semantic.update(store, log=lambda m: None)
    assert 0 < n <= 4  # only that chat: its title and its two messages


def test_index_command_skips_embedding_when_switched_off(env, fake_model, capsys):
    indexer.save_config({"meaning": "off"})
    cli.main(["index", "--no-downloads"])
    assert "switched off" in capsys.readouterr().out
    from chatsearch.store import Store

    s = Store()
    try:
        assert s.db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    finally:
        s.close()


def test_meaning_only_breaks_ties_when_the_words_were_found(store, fake_model, monkeypatch):
    from chatsearch import search as search_mod

    semantic.update(store, log=lambda m: None)

    def score(q, gate):
        monkeypatch.setattr(search_mod, "MEANING_GATE", gate)
        r = next(r for r in search(store, q)["results"] if r["id"] == f"web:{WEB_B}")
        return r["score"]

    # "landlord" is in the chat: the meaning list counts at a quarter weight.
    assert score("landlord", 0.25) < score("landlord", 1.0)
    # "tenant lease" is not: the meaning list keeps its full weight whatever the gate.
    assert score("tenant lease", 0.25) == score("tenant lease", 1.0)
