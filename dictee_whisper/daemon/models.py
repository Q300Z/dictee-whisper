"""Gestion des modèles faster-whisper : téléchargement, suivi de progression, installation locale."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("dictee.models")

# Modèle HF -> taille indicative (en Mo) pour l'affichage.
CATALOGUE: dict[str, dict[str, object]] = {
    "tiny": {"taille_mo": 75},
    "base": {"taille_mo": 142},
    "small": {"taille_mo": 465},
    "medium": {"taille_mo": 1500},
    "large-v3": {"taille_mo": 2900},
    "large-v3-turbo": {"taille_mo": 1500},
}


@dataclass(slots=True)
class ModelInfo:
    name: str
    taille_mo: int
    installe: bool
    chemin: Path | None


class ModeleManager:
    """Télécharge les modèles faster-whisper dans le cache huggingface_hub standard.

    Le démon résout ses modèles via faster-whisper, qui lit le cache HF par
    défaut : ModeleManager cible le MÊME emplacement pour que « installé »
    reflète l'état réel et qu'un téléchargement depuis l'UI soit immédiatement
    utilisable par le worker (pas de second exemplaire ailleurs).
    """

    def __init__(self) -> None:
        self._progress: dict[str, float] = {}  # nom -> 0..1
        self._lock = threading.Lock()

    def progression(self, nom: str) -> float:
        with self._lock:
            return self._progress.get(nom, -1.0)

    def installe(self, nom: str) -> bool:
        return self._modele_path(nom).exists()

    def _modele_path(self, nom: str) -> Path:
        """Répertoire du modèle dans le cache huggingface_hub (layout « models--… »)."""
        from huggingface_hub import constants

        return Path(constants.HF_HUB_CACHE) / f"models--Systran--faster-whisper-{nom}"

    def liste(self) -> list[ModelInfo]:
        out = []
        for nom, meta in CATALOGUE.items():
            p = self._modele_path(nom)
            installe = p.exists()
            out.append(
                ModelInfo(name=nom, taille_mo=int(meta["taille_mo"]), installe=installe, chemin=p if installe else None)
            )
        return out

    def telecharger(self, nom: str, on_progress: Callable[[str, float], None] | None = None) -> Path:
        """Télécharge (ou vérifie) le modèle ; on_progress(nom, fraction 0..1) optionnel."""
        repo = f"Systran/faster-whisper-{nom}"
        log.info("Téléchargement %s (%s)…", nom, repo)
        try:
            from huggingface_hub import snapshot_download

            def hook(fraction: float | None, *_args) -> None:  # noqa: ANN002
                if fraction is not None:
                    with self._lock:
                        self._progress[nom] = fraction
                    if on_progress:
                        on_progress(nom, fraction)

            chemin = snapshot_download(
                repo_id=repo,
                # cache HF par défaut (sans local_dir) : même emplacement que WhisperModel
                callback_on_new_file=hook,
            )
        except TypeError:
            # Versions récentes de huggingface_hub : pas de callback par fichier simple.
            chemin = snapshot_download(repo_id=repo)
        except Exception:
            log.exception("Échec du téléchargement de %s", nom)
            raise
        with self._lock:
            self._progress[nom] = 1.0
        if on_progress:
            on_progress(nom, 1.0)
        log.info("Modèle %s prêt dans %s", nom, chemin)
        return Path(chemin)

    def resolve(self, nom: str) -> str:
        """Chemin local du modèle s'il est installé, sinon le nom pour resolution HF."""
        p = self._modele_path(nom)
        return str(p) if p.exists() else nom
