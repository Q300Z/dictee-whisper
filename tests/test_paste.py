"""Gardes de portabilité de ``daemon.paste`` (Windows/Android sans fcntl/uinput).

Le module doit rester importable sur toute plateforme : seules les facettes
Linux (uinput, wl-paste/wl-copy, pw-play) lèvent une erreur explicite à l'usage.
"""

from pathlib import Path

import pytest

from dictee_whisper.daemon import paste


def test_module_importable_sans_dependance_fcntl() -> None:
    # Sur Linux fcntl est présent ; la garde est vérifiée indirectement via le
    # test suivant. On s'assorte au moins que l'API publique est intacte.
    assert hasattr(paste, "ClavierVirtuel")
    assert hasattr(paste, "coller")
    assert hasattr(paste, "jouer_son")


def test_clavier_virtuel_indisponible_erreur_explicite(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sans uinput (plateforme non-Linux) : RuntimeError clair, pas d'ImportError."""
    monkeypatch.setattr(paste, "UINPUT_DISPO", False)
    monkeypatch.setattr(paste, "fcntl", None)  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="uinput"):
        paste.ClavierVirtuel()


def test_jouer_son_ne_lance_rien_si_fichier_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """jouer_son ne lève jamais et ne lance aucun processus si le son est absent."""
    appeles: list[object] = []
    monkeypatch.setattr(paste.subprocess, "Popen", lambda *a, **k: appeles.append(a))
    monkeypatch.setattr(Path, "exists", lambda _self: False)
    paste.jouer_son("bell")
    assert appeles == []
