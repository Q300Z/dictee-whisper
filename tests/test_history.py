"""Store d'historique SQLite et barre de progression audio avec surlignage."""

import sqlite3
import wave
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent

from dictee_whisper.daemon.history import HistoryStore
from dictee_whisper.ui.history import (
    _AudioSeekBar,
    _EntryCard,
    detect_speech_intervals_wav,
    extract_waveform_peaks,
)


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


def test_list_limit_offset_pousses_en_sql(tmp_path: Path) -> None:
    """limit/offset sont appliqués en SQL : seules les lignes de la page sont
    matérialisées (3 entrées en base : alphonse, beta, alpha en ordre desc)."""
    store = make_store(tmp_path)
    assert store.count() == 3
    assert [e.text for e in store.list(limit=2)] == ["alphonse", "beta"]
    assert [e.text for e in store.list(limit=2, offset=2)] == ["alpha"]
    assert store.list(limit=0) == []
    assert store.list(offset=10) == []
    store.close()


def test_count_avec_filtres(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    assert store.count(query="alph") == 2  # alphonse + alpha
    assert store.count(query="zzz") == 0
    store.close()


def test_purge_older_than(tmp_path: Path) -> None:
    """Purge des entrées antérieures au cutoff : lignes BDD + fichiers audio."""
    store = make_store(tmp_path)  # created_at : 2026-01-01/02/03 (ids 1/2/3)
    wav = tmp_path / "vieux.wav"
    wav.write_bytes(b"RIFF")
    store._conn.execute("UPDATE entries SET audio_path=? WHERE id=1", (str(wav),))  # noqa: SLF001
    store._conn.commit()
    assert store.purge_older_than("2026-01-02T00:00:00") == 1
    assert store.get(1) is None
    assert store.count() == 2
    assert not wav.exists()  # le fichier audio suit la ligne supprimée
    assert store.purge_older_than("2030-01-01T00:00:00") == 2
    assert store.count() == 0
    store.close()


def test_suppression_retire_ligne_et_fichier(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    wav = tmp_path / "audio.wav"
    wav.write_bytes(b"RIFF")
    store._conn.execute("UPDATE entries SET audio_path=? WHERE id=1", (str(wav),))  # noqa: SLF001
    store._conn.commit()
    assert store.delete(1) is True
    assert store.get(1) is None
    assert not wav.exists()
    store.close()


def test_suppression_fichier_deja_absent(tmp_path: Path) -> None:
    """Un fichier déjà supprimé du disque ne doit pas empêcher la suppression BDD."""
    store = make_store(tmp_path)
    store._conn.execute("UPDATE entries SET audio_path=? WHERE id=1", (str(tmp_path / "disparu.wav"),))  # noqa: SLF001
    store._conn.commit()
    assert store.delete(1) is True
    assert store.get(1) is None
    store.close()


def test_suppression_fichier_non_supprimable(tmp_path: Path) -> None:
    """Si le fichier ne peut pas être supprimé (c'est un dossier), la ligne BDD
    est quand même supprimée ; le fichier orphelin est seulement loggé."""
    store = make_store(tmp_path)
    dossier = tmp_path / "audio"
    dossier.mkdir()
    store._conn.execute("UPDATE entries SET audio_path=? WHERE id=1", (str(dossier),))  # noqa: SLF001
    store._conn.commit()
    assert store.delete(1) is True
    assert store.get(1) is None
    assert dossier.exists()
    store.close()


def test_segments_persistance_et_migration(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            audio_path TEXT,
            duration_s REAL NOT NULL DEFAULT 0,
            text TEXT NOT NULL,
            model TEXT,
            size_bytes INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO entries(created_at, audio_path, duration_s, text, model, size_bytes)
        VALUES('2026-01-01T00:00:00', NULL, 2.0, 'ancien texte', 'small', 0);
        """
    )
    conn.commit()
    conn.close()

    store = HistoryStore(db)
    assert store.get(1).segments == []
    segs = [{"start": 0.2, "end": 1.4, "text": "Bonjour monde"}]
    ajout = store.add(text="Bonjour monde", audio_path=None, duration_s=2.0, model="small", segments=segs)
    assert ajout.segments == segs
    assert store.get(ajout.id).segments == segs
    store.close()


def test_detect_speech_intervals_wav(tmp_path: Path) -> None:
    wav_path = tmp_path / "test.wav"
    rate = 16000
    silence = np.zeros(rate, dtype=np.int16)
    t = np.linspace(0, 1, rate, endpoint=False)
    voix = (0.5 * 32767.0 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.int16)
    samples = np.concatenate([silence, voix, silence])
    with wave.open(str(wav_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())

    intervalles = detect_speech_intervals_wav(wav_path, 3.0)
    assert len(intervalles) == 1
    assert 0.9 <= float(intervalles[0]["start"]) <= 1.1  # type: ignore[arg-type]
    assert 1.9 <= float(intervalles[0]["end"]) <= 2.1  # type: ignore[arg-type]


def test_extract_waveform_peaks(tmp_path: Path) -> None:
    wav_path = tmp_path / "wave.wav"
    rate = 16000
    silence = np.zeros(rate, dtype=np.int16)
    t = np.linspace(0, 1, rate, endpoint=False)
    voix = (0.5 * 32767.0 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.int16)
    samples = np.concatenate([silence, voix, silence])
    with wave.open(str(wav_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())

    peaks = extract_waveform_peaks(wav_path, num_bars=60)
    assert len(peaks) == 60
    assert all(0.0 <= p <= 1.0 for p in peaks)
    assert max(peaks[:15]) < 0.05
    assert min(peaks[22:38]) > 0.5
    assert max(peaks[45:]) < 0.05


def test_seek_bar_et_surlignage_carte() -> None:
    bar = _AudioSeekBar()
    bar.resize(200, 36)
    bar.set_duration_ms(10000)
    bar.set_segments([{"start": 2.0, "end": 4.0, "text": "deuxième phrase"}])
    bar.set_peaks([0.1, 0.3, 0.9, 0.4, 0.1])
    bar.grab()  # exécute paintEvent en offscreen

    seeks: list[int] = []
    hovers: list[int] = []
    bar.seekRequested.connect(seeks.append)
    bar.segmentHovered.connect(hovers.append)

    # Clic à 50 % → 5000 ms
    ev_press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(100.0, 12.0),
        QPointF(100.0, 12.0),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    bar.mousePressEvent(ev_press)
    assert seeks == [5000]

    # Survol à 30 % (3,0 s) → segment 0
    ev_move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(60.0, 12.0),
        QPointF(60.0, 12.0),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    bar.mouseMoveEvent(ev_move)
    assert hovers[-1] == 0

    # Carte complète : affichage lecteur + surlignage HTML au survol + restauration à la sortie
    segs = [
        {"start": 0.5, "end": 2.0, "text": "Premier mot"},
        {"start": 3.0, "end": 5.0, "text": "deuxième phrase"},
    ]
    carte = _EntryCard([1, "2026-12-13T00:00:00", 6.0, "Premier mot deuxième phrase", "small", 1024, "", segs])
    assert carte._player_bar.isHidden() is True  # noqa: SLF001
    carte.setPlaybackState(True, True)
    assert carte._player_bar.isHidden() is False  # noqa: SLF001

    carte._on_segment_hovered(1)  # noqa: SLF001
    assert carte._texte.textFormat() == Qt.TextFormat.RichText  # noqa: SLF001
    assert "deuxième phrase</span>" in carte._texte.text()  # noqa: SLF001

    carte._on_hover_time(-1.0)  # noqa: SLF001
    assert carte._texte.textFormat() == Qt.TextFormat.PlainText  # noqa: SLF001
    assert carte._texte.text() == "Premier mot deuxième phrase"  # noqa: SLF001


def test_carte_audio_null_ne_devient_pas_la_chaine_none() -> None:
    """Colonne audio SQL à NULL : le chemin ne doit JAMAIS devenir la chaîne « None ».

    Sans ce garde-fou, les garde ``if self._audio_path:`` (détection de parole,
    peaks, partage) verraient une valeur truthy bidon et le partage émettrait
    un faux chemin.
    """
    carte = _EntryCard([2, "2026-12-13T00:00:00", 3.0, "Texte", "small", 512, None, []])
    assert carte._audio_path == ""  # noqa: SLF001
    assert not carte._bouton_lire.isEnabled()  # noqa: SLF001
