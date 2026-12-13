"""Interruption coopérative de la transcription (annulation pendant TRANSCRIBING)."""

from collections.abc import Iterator
from pathlib import Path

import numpy as np

from dictee_whisper.daemon.main import TranscriptionWorker
from dictee_whisper.daemon.transcriber import transcribe_audio

AUDIO = np.array([0.1, -0.1, 0.2, -0.2], dtype=np.float32)


class FauxSegment:
    """Segment factice sans mots : build_fine_segments retombe sur .text."""

    def __init__(self, texte: str) -> None:
        self.text = texte
        self.words: list[object] = []
        self.start = 0.0
        self.end = 1.0


class FauxModele:
    """Modèle factice comptant les segments réellement décodés (générateur paresseux)."""

    def __init__(self, nb: int = 5) -> None:
        self.nb = nb
        self.consommes = 0

    def transcribe(self, audio: object, **kwargs: object) -> tuple[object, object]:
        def segments() -> Iterator[FauxSegment]:
            for _ in range(self.nb):
                self.consommes += 1
                yield FauxSegment(f"seg{self.consommes}")

        return segments(), object()


def test_sans_arret_tous_les_segments_sont_decodes() -> None:
    modele = FauxModele(nb=5)
    texte, fine = transcribe_audio(AUDIO, model_name="faux", model=modele)
    assert modele.consommes == 5
    assert len(fine) == 5
    assert texte == "seg1 seg2 seg3 seg4 seg5"


def test_arret_totale_au_premier_segment() -> None:
    modele = FauxModele(nb=5)
    _texte, fine = transcribe_audio(AUDIO, model_name="faux", model=modele, should_stop=lambda: True)
    assert modele.consommes == 1  # le décodage du segment suivant n'a jamais lieu
    assert len(fine) == 1


def test_arret_apres_deux_segments() -> None:
    modele = FauxModele(nb=5)
    _texte, fine = transcribe_audio(AUDIO, model_name="faux", model=modele, should_stop=lambda: modele.consommes >= 2)
    assert modele.consommes == 2
    assert len(fine) == 2


def test_worker_annule_avant_lancement_libere_le_fichier(tmp_path: Path) -> None:
    wav = tmp_path / "dictee.wav"
    wav.write_bytes(b"RIFF")
    worker = TranscriptionWorker(
        np.zeros(160, dtype=np.float32),
        model_name="faux",
        lang="fr",
        prompt=None,
        duration=1.0,
        audio_path=wav,
    )
    worker.cancelled = True
    worker.run()  # appel direct : ce chemin n'a pas besoin d'être dans un thread
    assert not wav.exists()
