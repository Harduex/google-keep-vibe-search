"""Tests for the content-hash tagging embedding cache (SQLiteVectorStore-backed)."""

from pathlib import Path

import numpy as np

from app.core.config import settings
from app.services.tagging import embed
from app.services.tagging.embed import embed_notes, load_tag_embeddings_cache


def test_embed_notes_caching_and_identity(tmp_path, monkeypatch, capsys):
    lib_dir = tmp_path / "tag_lib"
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "library_path", "")
    embed._set_store_for_test(None)

    sample_notes = [
        f"Cleaned note content number {i} for testing embedding cache." for i in range(20)
    ]

    # First run: missing texts, computes and saves into library.sqlite3
    embeds_run1 = embed_notes(sample_notes)
    captured1 = capsys.readouterr()

    assert embeds_run1.shape[0] == 20
    assert (lib_dir / "library.sqlite3").exists()
    assert not list(Path(tmp_path).rglob("*.npy"))
    assert not list(Path(tmp_path).rglob("*.meta.json"))
    assert "Embedding 20 missing note texts" in captured1.out

    # Second run: all cached, returns identical array and prints "0 to embed"
    embeds_run2 = embed_notes(sample_notes)
    captured2 = capsys.readouterr()

    assert "0 to embed" in captured2.out
    np.testing.assert_array_almost_equal(embeds_run1, embeds_run2, decimal=5)
    embed._set_store_for_test(None)


def test_embed_notes_partial_cache_reuses_stored(tmp_path, monkeypatch, capsys):
    lib_dir = tmp_path / "tag_lib_partial"
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "library_path", "")
    embed._set_store_for_test(None)

    first = ["alpha note about python", "beta note about keyboards"]
    embed_notes(first)
    capsys.readouterr()

    # Add a new note; only it should be encoded.
    second = first + ["gamma note about cooking"]
    embed_notes(second)
    captured = capsys.readouterr()
    assert "Embedding 1 missing note texts" in captured.out
    embed._set_store_for_test(None)


def test_load_tag_embeddings_cache_round_trips(tmp_path, monkeypatch):
    lib_dir = tmp_path / "tag_lib_roundtrip"
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "library_path", "")
    embed._set_store_for_test(None)

    embed_notes(["a persistent note", "another persistent note"])
    cache = load_tag_embeddings_cache()

    assert len(cache) == 2
    for vec in cache.values():
        assert len(vec) == 384
    embed._set_store_for_test(None)


def test_embed_notes_empty_input_returns_empty_matrix(tmp_path, monkeypatch):
    lib_dir = tmp_path / "tag_lib_empty"
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "library_path", "")
    embed._set_store_for_test(None)

    result = embed_notes([])
    assert result.shape == (0, 384)
    embed._set_store_for_test(None)
