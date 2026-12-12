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

# Dépôt HF par modèle, hors convention « Systran/faster-whisper-<nom> ».
# « large-v3-turbo » : Systran/faster-whisper-large-v3-turbo renvoie 401
# (introuvable/privé, vérifié sur l'API HF). On retient le dépôt que
# faster-whisper résout LUI-MÊME pour « large-v3-turbo » (alias public,
# redirige vers dropbox-dash/…, 200 vérifié) : c'est lui que télécharge
# WhisperModel, d'où un cache identique et « installe » fidèle à la réalité.
DEPOTS: dict[str, str] = {
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}


def depot_du_modele(nom: str) -> str:
    """Identifiant HF du dépôt (« propriétaire/nom ») pour un nom de modèle."""
    return DEPOTS.get(nom, f"Systran/faster-whisper-{nom}")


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
        """Répertoire du modèle dans le cache huggingface_hub (layout « models--… »).

        Dérivé du dépôt réel (``depot_du_modele``) : le layout HF est
        « models--<propriétaire>--<nom> », identique à celui que crée le
        téléchargement via faster-whisper pour le même dépôt.
        """
        from huggingface_hub import constants

        depot = depot_du_modele(nom)
        proprietaire, nom_depot = depot.split("/", 1)
        return Path(constants.HF_HUB_CACHE) / f"models--{proprietaire}--{nom_depot}"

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
        repo = depot_du_modele(nom)
        log.info("Téléchargement %s (%s)…", nom, repo)
        try:
            from huggingface_hub import snapshot_download

            chemin = snapshot_download(
                repo_id=repo,
                # cache HF par défaut (sans local_dir) : même emplacement que WhisperModel.
                # Les versions récentes de huggingface_hub n'ont plus de callback par
                # fichier (``callback_on_new_file`` n'existe pas → TypeError) : le
                # mécanisme supporté est ``tqdm_class``, une classe tqdm instanciée
                # sur les barres d'octets cumulés ; notre sous-classe relaie la
                # fraction vers ``_progress``/``on_progress``.
                tqdm_class=self._fabrique_tqdm(nom, on_progress),
            )
        except Exception:
            log.exception("Échec du téléchargement de %s", nom)
            raise
        with self._lock:
            self._progress[nom] = 1.0
        if on_progress:
            on_progress(nom, 1.0)
        log.info("Modèle %s prêt dans %s", nom, chemin)
        return Path(chemin)

    def _fabrique_tqdm(self, nom: str, on_progress: Callable[[str, float], None] | None) -> type:
        """Classe tqdm transmettant la progression du téléchargement (fraction 0..1).

        ``snapshot_download`` instancie ``tqdm_class`` sur ses barres (octets
        transférés cumulés vs. taille totale des fichiers) ; chaque ``update``
        relaie la fraction calculée. Suivi du maximum : les barres successives
        (transfert, reconstruction, fichiers) ne doivent jamais faire reculer
        l'affichage.
        """
        from tqdm import tqdm

        manager = self
        etat = {"fraction": 0.0}

        class ProgressionTqdm(tqdm):
            def update(self, n: float = 1) -> None:
                super().update(n)
                total = self.total or 0
                if not total or on_progress is None:
                    return
                fraction = min(1.0, (self.n or 0.0) / total)
                if fraction <= etat["fraction"]:
                    return
                etat["fraction"] = fraction
                with manager._lock:
                    manager._progress[nom] = fraction
                on_progress(nom, fraction)

        return ProgressionTqdm

    def resolve(self, nom: str) -> str:
        """Chemin local du modèle s'il est installé, sinon le nom pour resolution HF."""
        p = self._modele_path(nom)
        return str(p) if p.exists() else nom
