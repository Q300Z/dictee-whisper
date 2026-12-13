"""Tests de la logique pure de daemon/models.py — sans réseau ni cache HF réel.

Le cache huggingface_hub est isolé dans tmp_path : aucun modèle présent sur la
machine hôte n'influence les tests. Le téléchargement lui-même (réseau) n'est
pas exercé.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dictee_whisper.daemon.models import CATALOGUE, ModeleManager, ModelInfo, depot_du_modele


def test_depot_par_defaut_convention_systran() -> None:
    assert depot_du_modele("small") == "Systran/faster-whisper-small"
    assert depot_du_modele("large-v3") == "Systran/faster-whisper-large-v3"


def test_depot_surcharge_pour_large_v3_turbo() -> None:
    # Le dépôt Systran de « large-v3-turbo » renvoie 401 ; on retient l'alias
    # que faster-whisper résout lui-même (cf. commentaire dans DEPOTS).
    assert depot_du_modele("large-v3-turbo") == "mobiuslabsgmbh/faster-whisper-large-v3-turbo"


@pytest.fixture()
def cache_hf_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Cache huggingface_hub isolé : aucun modèle de la machine hôte n'est vu."""
    import huggingface_hub.constants

    monkeypatch.setattr(huggingface_hub.constants, "HF_HUB_CACHE", str(tmp_path))
    return tmp_path


def test_progression_par_defaut_negatif() -> None:
    assert ModeleManager().progression("inexistant") == -1.0


def test_modeles_non_installes_avec_cache_vide(cache_hf_tmp: Path) -> None:
    mgr = ModeleManager()
    assert not mgr.installe("small")
    assert mgr.resolve("small") == "small"  # non installé : le nom sert de résolution HF
    liste = mgr.liste()
    assert [m.name for m in liste] == list(CATALOGUE)
    assert all(isinstance(m, ModelInfo) for m in liste)
    assert all(not m.installe and m.chemin is None for m in liste)
    assert all(m.taille_mo > 0 for m in liste)


def test_modele_installe_detecte_via_layout_hf(cache_hf_tmp: Path) -> None:
    # Layout HF « models--<propriétaire>--<nom> », identique à celui que crée
    # le téléchargement via faster-whisper (même dépôt résolu).
    (cache_hf_tmp / "models--Systran--faster-whisper-base").mkdir()
    mgr = ModeleManager()
    assert mgr.installe("base")
    assert mgr.resolve("base").endswith("models--Systran--faster-whisper-base")
    info = next(m for m in mgr.liste() if m.name == "base")
    assert info.installe and info.chemin is not None and info.chemin.exists()


def test_progression_tqdm_relaie_sans_recul(cache_hf_tmp: Path) -> None:
    mgr = ModeleManager()
    recus: list[tuple[str, float]] = []
    fabrique = mgr._fabrique_tqdm("tiny", lambda nom, frac: recus.append((nom, frac)))  # noqa: SLF001
    bar = fabrique(total=100)
    bar.update(50)
    assert recus == [("tiny", 0.5)]
    assert mgr.progression("tiny") == 0.5
    # Barres successives de snapshot_download (total qui change) : jamais de recul.
    bar.total = 200
    bar.update(0)
    assert recus == [("tiny", 0.5)], "une fraction qui recule ne doit pas être relayée"
