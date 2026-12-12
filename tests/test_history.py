"""Store d'historique SQLite : tri (desc/asc), recherche plein texte, CRUD."""

from pathlib import Path

from dictee_whisper.daemon.history import HistoryStore


def make_store(tmp_path: Path) -> HistoryStore:
    store = HistoryStore(tmp_path / "history.db")
    for i, (texte, duree) in enumerate([("alpha", 1.0), ("beta", 2.0), ("alphonse", 3.0)]):
        store.add(text=texte, audio_path=None, duration_s=duree, model="small")
        # created_at est à la seconde près : horodatages déterministes pour tester le tri.
        store._conn.execute("UPDATE entries SET created_at=? WHERE id=?", (f"2026-01-0{i + 1}T00:00:00", i + 1))  # noqa: SLF001
    store._conn.commit()
    return store


def test_tri_desc_et_asc(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    assert [e.text for e in store.list()] == ["alphonse", "beta", "alpha"]
    assert [e.text for e in store.list(order="asc")] == ["alpha", "beta", "alphonse"]
    store.close()


def test_recherche_plein_texte(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    assert [e.text for e in store.list(query="alph")] == ["alphonse", "alpha"]
    assert [e.text for e in store.list(query="zzz")] == []
    store.close()


def test_crud(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    assert store.get(2).text == "beta"
    assert store.delete(2) is True
    assert store.delete(2) is False
    assert store.total_size() == 0  # aucun fichier audio enregistré ici
    store.close()
