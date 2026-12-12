"""Configuration partagée des tests.

``QT_QPA_PLATFORM=offscreen`` est posé ici, avant tout import de PySide6, pour
que la suite tourne sans serveur X/Wayland (CI comme machine locale).
"""

import os
from collections.abc import Iterator

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="session")
def qt_app() -> Iterator[QApplication]:
    """Application Qt unique pour toute la session de tests."""
    app = QApplication.instance() or QApplication([])
    yield app
