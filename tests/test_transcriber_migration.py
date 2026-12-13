"""Tests du moteur de transcription longs enregistrements et de la migration."""

from __future__ import annotations

import sqlite3
import types
import wave
from pathlib import Path

import numpy as np
from PySide6.QtWidgets import QApplication

from dictee_whisper.config import Config
from dictee_whisper.daemon.history import HistoryStore
from dictee_whisper.daemon.transcriber import (
    ANALYSIS_VERSION,
    VAD_PARAMETERS,
    build_fine_segments,
    load_wav_float32,
    migrate_history,
    normalize_audio,
    transcribe_audio,
)
from dictee_whisper.ui.history import HistoryWindow


def _ecrire_wav(path: Path, samples: np.ndarray, rate: int = 16000, channels: int = 1) -> None:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm.tobytes())


def test_normalize_audio() -> None:
    # Silence pur : intact.
    silence = np.zeros(1000, dtype=np.float32)
    assert np.allclose(normalize_audio(silence), 0.0)

    # Voix faible + offset DC : recentrée et amplifiée (max 10x).
    faible = np.full(1000, 0.02, dtype=np.float32)
    faible[:500] += 0.01
    norm = normalize_audio(faible)
    assert abs(float(np.mean(norm))) < 1e-5
    assert float(np.max(np.abs(norm))) > 0.04


def test_load_wav_float32(tmp_path: Path) -> None:
    # Mono 16 kHz
    t = np.linspace(0, 1, 16000, endpoint=False)
    sig = 0.5 * np.sin(2.0 * np.pi * 440.0 * t)
    p1 = tmp_path / "mono.wav"
    _ecrire_wav(p1, sig, rate=16000, channels=1)
    out1 = load_wav_float32(p1)
    assert out1.dtype == np.float32 and out1.shape == (16000,)

    # Stéréo 48 kHz → rééchantillonné à ~16000 mono
    t48 = np.linspace(0, 1, 48000, endpoint=False)
    sig48 = np.column_stack([0.5 * np.sin(2.0 * np.pi * 440.0 * t48)] * 2).reshape(-1)
    p2 = tmp_path / "stereo48.wav"
    _ecrire_wav(p2, sig48, rate=48000, channels=2)
    out2 = load_wav_float32(p2)
    assert out2.dtype == np.float32 and out2.shape == (16000,)


def test_build_fine_segments_from_words() -> None:
    words = [
        types.SimpleNamespace(start=0.1, end=0.5, word=" Bonjour"),
        types.SimpleNamespace(start=0.55, end=0.9, word=" monde."),
        types.SimpleNamespace(start=1.8, end=2.1, word=" Deuxième"),
        types.SimpleNamespace(start=2.15, end=2.5, word=" phrase."),
    ]
    seg = types.SimpleNamespace(start=0.0, end=2.6, text="Bonjour monde. Deuxième phrase.", words=words)
    fine = build_fine_segments([seg])
    assert fine == [
        {"start": 0.1, "end": 0.9, "text": "Bonjour monde."},
        {"start": 1.8, "end": 2.5, "text": "Deuxième phrase."},
    ]

    # Repli sans word_timestamps
    seg_no_words = types.SimpleNamespace(start=0.2, end=1.4, text="Texte simple", words=None)
    assert build_fine_segments([seg_no_words]) == [{"start": 0.2, "end": 1.4, "text": "Texte simple"}]


def test_transcribe_audio_parametres_longs() -> None:
    appels: list[dict[str, object]] = []

    class FauxModele:
        def transcribe(self, audio: np.ndarray, **kwargs: object) -> tuple[list[object], None]:
            appels.append(dict(kwargs))
            w = types.SimpleNamespace(start=0.1, end=0.8, word=" Test.")
            return [types.SimpleNamespace(start=0.0, end=1.0, text="Test.", words=[w])], None

    texte, segs = transcribe_audio(
        np.full(16000, 0.2, dtype=np.float32),
        model_name="small",
        lang="fr",
        model=FauxModele(),
    )
    assert texte == "Test."
    assert segs == [{"start": 0.1, "end": 0.8, "text": "Test."}]
    assert appels[0]["vad_filter"] is True
    assert appels[0]["vad_parameters"] == VAD_PARAMETERS
    assert appels[0]["word_timestamps"] is True
    assert appels[0]["hallucination_silence_threshold"] == 2.0
    assert appels[0]["condition_on_previous_text"] is False


def test_migrate_history_idempotent_et_force(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    wav_ok = tmp_path / "ok.wav"
    wav_sil = tmp_path / "silence.wav"
    t = np.linspace(0, 1, 16000, endpoint=False)
    _ecrire_wav(wav_ok, 0.4 * np.sin(2.0 * np.pi * 440.0 * t))
    _ecrire_wav(wav_sil, np.zeros(16000, dtype=np.float32))

    conn = sqlite3.connect(str(db))
    conn.executescript(
        f"""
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
        VALUES
            ('2026-01-01T00:00:00', '{wav_ok}', 1.0, 'vieux texte', 'small', 100),
            ('2026-01-02T00:00:00', '{tmp_path / "absent.wav"}', 1.0, 'audio supprime', 'small', 100),
            ('2026-01-03T00:00:00', '{wav_sil}', 1.0, 'ancien texte garde', 'small', 100);
        """
    )
    conn.commit()
    conn.close()

    store = HistoryStore(db)
    assert store.count_pending_migration(ANALYSIS_VERSION) == 2

    charges = [0]

    class FauxModele:
        def transcribe(self, audio: np.ndarray, **_kwargs: object) -> tuple[list[object], None]:
            if float(np.max(np.abs(audio))) < 0.01:
                return [], None
            w = types.SimpleNamespace(start=0.1, end=0.9, word=" Nouveau texte.")
            return [types.SimpleNamespace(start=0.0, end=1.0, text="Nouveau texte.", words=[w])], None

    def fabrique(_m: str, _ct: str, _th: int) -> FauxModele:
        charges[0] += 1
        return FauxModele()

    bilan1 = migrate_history(store, Config(tmp_path / "dictee.conf"), model_factory=fabrique)
    assert charges[0] == 1  # modèle chargé une seule fois
    assert bilan1 == {"total": 3, "migrated": 1, "skipped": 2, "failed": 0}
    assert store.get(1).text == "Nouveau texte."
    assert store.get(1).analysis_version == ANALYSIS_VERSION
    assert store.get(2).text == "audio supprime"
    assert store.get(3).text == "ancien texte garde"  # préservé sur silence
    assert store.count_pending_migration(ANALYSIS_VERSION) == 0

    # 2e passage sans force : no-op
    bilan2 = migrate_history(store, Config(tmp_path / "dictee.conf"), model_factory=fabrique)
    assert bilan2 == {"total": 0, "migrated": 0, "skipped": 0, "failed": 0}
    assert charges[0] == 1

    # Passage avec force=True : réanalyse tout
    bilan3 = migrate_history(store, Config(tmp_path / "dictee.conf"), force=True, model_factory=fabrique)
    assert bilan3 == {"total": 3, "migrated": 1, "skipped": 2, "failed": 0}
    assert charges[0] == 2
    store.close()


def test_history_window_bandeau_migration() -> None:
    app = QApplication.instance() or QApplication([])

    class FauxClient:
        class _Sig:
            def connect(self, _cb: object) -> None:
                pass

        stateChanged = _Sig()
        connected = _Sig()

        def fetch_json(self, _member: str, _args: tuple = (), _cb: object = None) -> None:
            pass

        def fetch_bool(self, _member: str, _args: tuple = (), _cb: object = None) -> None:
            pass

        def call(self, _member: str, _args: tuple = ()) -> None:
            pass

    win = HistoryWindow(FauxClient(), app)
    win._on_history({"entries": [], "total_count": 0, "total_size": 0, "pending_migration": 3}, win._generation)  # noqa: SLF001
    assert win._banner_migration.isHidden() is False  # noqa: SLF001
    assert "3 anciens enregistrements" in win._lbl_migration.text()  # noqa: SLF001

    win._on_history({"entries": [], "total_count": 0, "total_size": 0, "pending_migration": 0}, win._generation)  # noqa: SLF001
    assert win._banner_migration.isHidden() is True  # noqa: SLF001
