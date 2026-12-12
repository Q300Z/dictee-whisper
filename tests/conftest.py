"""Configuration partagée des tests.

``QT_QPA_PLATFORM=offscreen`` est posé ici, avant tout import de PySide6, pour
que la suite tourne sans serveur X/Wayland (CI comme machine locale).

``sounddevice`` initialise PortAudio dès son import et échoue sur une machine
sans serveur audio (runners CI). S'il est indisponible, on le remplace par un
bouchon qui échoue explicitement si un test tentait réellement d'y accéder :
la suite reste exécutée sans matériel, comme annoncé dans CONTRIBUTING.
"""

import os
import sys
import types
from collections.abc import Iterator

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import sounddevice  # noqa: F401
except Exception:  # pas de serveur audio (CI) ou PortAudio absent

    def _audio_indisponible(nom: str) -> None:
        if nom.startswith("__"):
            # Convention Python : un attribut inconnu lève AttributeError (ainsi
            # hasattr() renvoie False ; l'introspection de PySide6/shiboken, qui
            # inspecte chaque module importé, ne doit pas être perturbée).
            msg = f"sounddevice : attribut « {nom} » inconnu."
            raise AttributeError(msg)
        msg = f"sounddevice indisponible (aucun serveur audio) : accès à « {nom} » interdit en test."
        raise RuntimeError(msg)

    _bouchon = types.ModuleType("sounddevice")
    _bouchon.__getattr__ = _audio_indisponible  # PEP 562 : tout accès à l'API échoue bruyamment
    sys.modules["sounddevice"] = _bouchon

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def qt_app() -> Iterator[QApplication]:
    """Application Qt unique pour toute la session de tests."""
    app = QApplication.instance() or QApplication([])
    yield app
