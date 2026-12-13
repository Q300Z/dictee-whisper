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


def test_jouer_son_pw_play_absent_ne_lance_rien(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fichier présent mais pw-play inexistant : FileNotFoundError avalé, jamais bloquant."""

    def _popen_inexistant(*_a: object, **_k: object) -> None:
        msg = "pw-play : introuvable"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(paste.subprocess, "Popen", _popen_inexistant)
    monkeypatch.setattr(Path, "exists", lambda _self: True)
    paste.jouer_son("bell")  # ne doit pas lever


def test_ecrire_presse_papiers_norme_les_erreurs_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """CalledProcessError/TimeoutExpired (non-OSError) sont normalisés en OSError."""
    import subprocess

    def _run_en_echec(*_a: object, **_k: object) -> None:
        raise subprocess.CalledProcessError(returncode=1, cmd="wl-copy")

    monkeypatch.setattr(paste.subprocess, "run", _run_en_echec)
    with pytest.raises(OSError, match="wl-copy"):
        paste.ecrire_presse_papiers(b"texte")
