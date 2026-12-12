"""Contrôleur de l'overlay d'enregistrement (fenêtre QML flottante, v0.3).

Fenêtre QtQuick sans bordure, toujours au-dessus, qui ne vole pas le focus
(DESIGN.md : « the recording overlay is an application window, never an
OS-style OSD »). Pilotée par l'état du démon : ``set_state()`` est appelé à
chaque transition de ``DaemonClient.stateChanged`` ; elle affiche la barre
 pendant l'enregistrement et la transcription, la masque à l'arrêt.

Charges inconditionnées : la fenêtre ne prend JAMAIS le focus clavier
(désactivation explicite ci-dessous) ; le démon colle le texte via uinput
dans la fenêtre qui avait le focus avant l'enregistrement.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine

from dictee_whisper.ui import theme

log = logging.getLogger("dictee.ui.overlay")

_QML = Path(__file__).with_name("overlay.qml")

# Propriétés QML du root alimentées par la palette système.
_THEME_PROPS = {
    "surfaceColor": "surface",
    "textColor": "text",
    "accentColor": "accent",
    "negativeColor": "negative",
    "chipColor": "chip",
    "borderColor": "border",
    "borderStrongColor": "border_strong",
    "accentHoverColor": "accent_hover",
    "chipHoverColor": "chip_hover",
}


class OverlayWindow(QObject):
    """Fenêtre QML + minuteur ; expose ``stopRequested`` / ``cancelRequested``."""

    stopRequested = Signal()
    cancelRequested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine = QQmlApplicationEngine(self)
        # org.kde.layershell est fourni par le Qt système (paquet layer-shell-qt),
        # hors du bundle QML embarqué de PySide6 : on ajoute son chemin d'import
        # pour que le module soit résolu. Sans lui, le QML ne charge pas sous
        # Wayland (inutile sous X11, où les propriétés attached sont ignorées).
        for _qml_path in ("/usr/lib/qt6/qml", "/usr/lib/x86_64-linux-gnu/qt6/qml"):
            if Path(_qml_path).is_dir():
                self._engine.addImportPath(_qml_path)
        self._engine.load(QUrl.fromLocalFile(str(_QML)))
        if not self._engine.rootObjects():
            raise RuntimeError(f"Impossible de charger {_QML}")
        self._root = self._engine.rootObjects()[0]
        self._root.stopRequested.connect(self.stopRequested)
        self._root.cancelRequested.connect(self.cancelRequested)
        # La fenêtre ne doit jamais prendre le focus clavier.
        self._root.setFlag(Qt.WindowDoesNotAcceptFocus, True)
        self._elapsed = 0
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._on_tick)
        # Palette système : lue au démarrage puis rechargée à chaud si le
        # thème change pendant que l'overlay est vivant.
        self._apply_theme()
        self._watcher = QFileSystemWatcher(self)
        self._watcher.addPath(str(theme.KDEGLOBALS))
        self._watcher.fileChanged.connect(self._on_theme_changed)

    def _apply_theme(self) -> None:
        palette = theme.system_palette()
        for prop, key in _THEME_PROPS.items():
            self._root.setProperty(prop, QColor(palette[key]))

    def _on_theme_changed(self, path: str) -> None:
        # KConfig réécrit parfois kdeglobals par renommage atomique : le
        # descripteur surveillé devient obsolète, on se réabonne.
        log.info("Thème système modifié (%s) : palette rechargée", path)
        self._apply_theme()
        if path not in self._watcher.files():
            self._watcher.addPath(path)

    def set_levels(self, levels: list[float]) -> None:
        """Niveaux RMS réels (deque du démon) -> barres du waveform."""
        self._root.setProperty("levels", levels)

    def set_model(self, name: str) -> None:
        # setProperty() est obligatoire : ``self._root.mode = ...`` ne créerait
        # qu'un attribut Python du wrapper QWindow, sans effet sur le QML.
        self._root.setProperty("modelName", name)

    def set_state(self, state: str) -> None:
        if state == "recording":
            self._elapsed = 0
            self._root.setProperty("timerText", "00:00")
            self._tick.start()
            self._show()
        elif state == "transcribing":
            self._tick.stop()
            self._show()
        else:
            self._tick.stop()
            self._root.hide()
        self._root.setProperty("mode", state)

    def _show(self) -> None:
        # `width()` est une méthode (QWindow) : appel explicite obligatoire.
        screen = QGuiApplication.primaryScreen().geometry()
        largeur = int(self._root.width())
        self._root.setX(max(0, (screen.width() - largeur) // 2))
        self._root.setY(80)
        self._root.show()

    def _on_tick(self) -> None:
        self._elapsed += 1
        minutes, seconds = divmod(self._elapsed, 60)
        self._root.setProperty("timerText", f"{minutes:02d}:{seconds:02d}")
