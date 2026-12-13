"""Application de surface dictee-whisper : icône de tray + fenêtres Historique et Réglages.

L'icône de zone est visible en permanence et passe au rouge pendant
l'enregistrement, au bleu pendant la transcription. Le menu permet de basculer
la dictée, d'ouvrir l'historique et les réglages, et de quitter. Le démon
tourne à côté (service systemd, D-Bus org.dictee.Daemon).

Le démon n'expose pas ses signaux sur le bus (les signaux PySide6 sont émis
sous une interface dérivée du nom Python — bug connu) : le tray interroge
getState() périodiquement (500 ms) pour suivre l'état.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal, Slot
from PySide6.QtDBus import QDBusConnection, QDBusMessage, QDBusPendingCallWatcher
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from dictee_whisper.config import DATA_DIR, DBUS_INTERFACE, DBUS_OBJECT, DBUS_SERVICE
from dictee_whisper.ui import icons, theme
from dictee_whisper.ui.history import HistoryWindow
from dictee_whisper.ui.overlay import OverlayWindow
from dictee_whisper.ui.settings import SettingsWindow

log = logging.getLogger("dictee.ui")

LIBELLES = {
    "idle": "Dictée Whisper — en attente",
    "recording": "Dictée Whisper — enregistrement…",
    "transcribing": "Dictée Whisper — transcription…",
    "offline": "Dictée Whisper — démon déconnecté",
}


class DaemonClient(QObject):
    """Connexion au démon : appels D-Bus asynchrones, état par polling de getState().

    Pas de QDBusInterface : son constructeur fait une introspection bloquante
    (QTBUG-14485, cf. doc KDE « Accessing D-Bus interfaces ») — ici uniquement
    des appels asynchrones (asyncCall + QDBusPendingCallWatcher).
    """

    stateChanged = Signal(str)
    daemonLost = Signal()
    connected = Signal()
    modelChanged = Signal(str)
    levelsChanged = Signal(list)

    POLL_MS = 500
    LEVEL_POLL_MS = 50  # même cadence que les blocs RMS du recorder (50 ms)

    def __init__(self) -> None:
        super().__init__()
        self._bus = QDBusConnection.sessionBus()
        self._up = False
        self._state = "idle"
        self._poll = QTimer(self)
        self._poll.setInterval(self.POLL_MS)
        self._poll.timeout.connect(self._poll_state)
        # Polling rapide des niveaux audio, uniquement pendant l'enregistrement.
        self._poll_levels = QTimer(self)
        self._poll_levels.setInterval(self.LEVEL_POLL_MS)
        self._poll_levels.timeout.connect(self._poll_levels_tick)

    @property
    def state(self) -> str:
        return self._state

    def ping(self) -> None:
        """Sonde le démon de façon asynchrone ; émet connected() ou daemonLost()."""
        watcher = QDBusPendingCallWatcher(self._bus.asyncCall(self._method_call("getState")), self)
        watcher.finished.connect(self._on_ping_reply)

    @staticmethod
    def _method_call(member: str, args: tuple[object, ...] = ()) -> QDBusMessage:
        msg = QDBusMessage.createMethodCall(DBUS_SERVICE, DBUS_OBJECT, DBUS_INTERFACE, member)
        if args:
            msg.setArguments(list(args))  # signature inférée par Qt à l'envoi
        return msg

    @Slot(QDBusPendingCallWatcher)
    def _on_ping_reply(self, watcher: QDBusPendingCallWatcher) -> None:
        reply = watcher.reply()
        watcher.deleteLater()
        if reply.type() == QDBusMessage.MessageType.ReplyMessage and reply.arguments():
            self._up = True
            self._set_state(str(reply.arguments()[0]))
            self._poll.start()
            log.info("Connecté au démon (état : %s)", self._state)
            self.connected.emit()
        else:
            self._mark_lost("Démon injoignable à la sonde ; nouvel essai dans 5 s")

    def _mark_lost(self, reason: str) -> None:
        """Signale la perte du démon une seule fois (transition up→down).

        Les appels en vol peuvent échouer en masse quand le démon meurt :
        sans ce garde, chaque réponse d'erreur déclencherait un log + un
        daemonLost (spam du journal).
        """
        if not self._up:
            return
        self._up = False
        self._poll.stop()
        self._poll_levels.stop()
        log.warning(reason)
        self.daemonLost.emit()

    def _poll_state(self) -> None:
        if self._up:
            watcher = QDBusPendingCallWatcher(self._bus.asyncCall(self._method_call("getState")), self)
            watcher.finished.connect(self._on_state_reply)

    @Slot(QDBusPendingCallWatcher)
    def _on_state_reply(self, watcher: QDBusPendingCallWatcher) -> None:
        reply = watcher.reply()
        watcher.deleteLater()
        if reply.type() != QDBusMessage.MessageType.ReplyMessage or not reply.arguments():
            self._mark_lost("Polling getState en échec : démon injoignable")
            return
        self._set_state(str(reply.arguments()[0]))

    def _set_state(self, value: str) -> None:
        if value != self._state:
            self._state = value
            # Les niveaux audio ne sont utiles qu'enregistrement en cours.
            if value == "recording":
                self._poll_levels.start()
            else:
                self._poll_levels.stop()
            self.stateChanged.emit(value)

    def _poll_levels_tick(self) -> None:
        if self._up:
            watcher = QDBusPendingCallWatcher(self._bus.asyncCall(self._method_call("getLevels")), self)
            watcher.finished.connect(self._on_levels_reply)

    @Slot(QDBusPendingCallWatcher)
    def _on_levels_reply(self, watcher: QDBusPendingCallWatcher) -> None:
        reply = watcher.reply()
        watcher.deleteLater()
        # Échec silencieux : la perte du démon est détectée par le polling d'état.
        if reply.type() != QDBusMessage.MessageType.ReplyMessage or not reply.arguments():
            return
        try:
            levels = [float(x) for x in json.loads(str(reply.arguments()[0]))]
        except (TypeError, ValueError):
            # Réponse inattendue (ancien démon « av », corruption) : on ignore.
            return
        self.levelsChanged.emit(levels)

    def toggle(self) -> None:
        if not self._up:
            log.warning("Démon injoignable : toggle ignoré")
            self.daemonLost.emit()
            return
        if not self._bus.send(self._method_call("toggle")):
            log.error("Échec d'envoi du toggle sur le bus")
            self.daemonLost.emit()

    def call(self, member: str, args: tuple[object, ...] = ()) -> None:
        """Envoie un appel sans réponse attendue (stop, cancel, downloadModel…) ; même garde que toggle()."""
        if not self._up:
            log.warning("Démon injoignable : %s ignoré", member)
            self.daemonLost.emit()
            return
        if not self._bus.send(self._method_call(member, args)):
            log.error("Échec d'envoi de %s sur le bus", member)
            self.daemonLost.emit()

    # -- Appels génériques avec réponse (fenêtres Historique / Réglages) -------- #
    # Le démon renvoie ses résultats complexes en chaîne JSON (type « s ») :
    # PySide6 ne décode pas les types D-Bus composites côté client (cf. piège
    # getLevels dans NOTES.md — « QVariantList » côté slot n'est pas exploitable).
    def fetch_json(
        self,
        member: str,
        args: tuple[object, ...] = (),
        callback: Callable[[object], None] | None = None,
    ) -> None:
        """Appel asynchrone : callback(objet décodé) ou None en cas d'échec — jamais d'exception."""
        self._fetch(member, args, callback, json.loads, None)

    def fetch_bool(
        self,
        member: str,
        args: tuple[object, ...] = (),
        callback: Callable[[bool], None] | None = None,
    ) -> None:
        """Appel asynchrone à réponse booléenne (deleteEntry, applyConfig…) ; False en cas d'échec."""
        self._fetch(member, args, callback, bool, False)

    def _fetch(
        self,
        member: str,
        args: tuple[object, ...],
        callback: Callable[[object], None] | None,
        parse: Callable[[object], object],
        fallback: object,
    ) -> None:
        if callback is None:
            return
        if not self._up:
            callback(fallback)
            return
        watcher = QDBusPendingCallWatcher(self._bus.asyncCall(self._method_call(member, args)), self)
        watcher.finished.connect(lambda w: self._on_fetch_reply(w, member, callback, parse, fallback))

    def _on_fetch_reply(
        self,
        watcher: QDBusPendingCallWatcher,
        member: str,
        callback: Callable[[object], None],
        parse: Callable[[object], object],
        fallback: object,
    ) -> None:
        reply = watcher.reply()
        watcher.deleteLater()
        raw: object = None
        if reply.type() == QDBusMessage.MessageType.ReplyMessage and reply.arguments():
            raw = reply.arguments()[0]
        if raw is None:
            callback(fallback)
            return
        try:
            valeur = parse(raw)
        except (TypeError, ValueError):
            # Réponse inexploitable : le callback reçoit le repli (promesse de
            # fetch_json/fetch_bool) — sinon une garde appelante (ex.
            # _chargement_plus du scroll infini) resterait bloquée à jamais.
            log.warning("Réponse inattendue à %s : %r", member, raw)
            valeur = fallback
        try:
            callback(valeur)
        except (TypeError, ValueError):
            log.exception("Erreur du callback sur %s", member)
            callback(fallback)

    def fetch_model(self) -> None:
        """Récupère le nom du modèle (puce de l'overlay) de façon asynchrone."""
        watcher = QDBusPendingCallWatcher(self._bus.asyncCall(self._method_call("getModel")), self)
        watcher.finished.connect(self._on_model_reply)

    @Slot(QDBusPendingCallWatcher)
    def _on_model_reply(self, watcher: QDBusPendingCallWatcher) -> None:
        reply = watcher.reply()
        watcher.deleteLater()
        if reply.type() == QDBusMessage.MessageType.ReplyMessage and reply.arguments():
            self.modelChanged.emit(str(reply.arguments()[0]))


class TrayApp(QObject):
    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self.app = app
        self.client = DaemonClient()
        # Overlay layer-shell : KDE Wayland uniquement. Hors KDE (Windows,
        # Android, X11 sans layer-shell-qt) le QML échoue à se charger — on
        # dégrade proprement (pas d'overlay) au lieu de planter le tray.
        self.overlay: OverlayWindow | None = None
        try:
            self.overlay = OverlayWindow()
            self.overlay.stopRequested.connect(lambda: self.client.call("stop"))
            self.overlay.cancelRequested.connect(lambda: self.client.call("cancel"))
            self.client.modelChanged.connect(self.overlay.set_model)
            self.client.levelsChanged.connect(self.overlay.set_levels)
        except RuntimeError as exc:
            log.warning("Overlay indisponible (hors KDE Wayland ?) : %s", exc)

        # Fenêtres, créées à la demande puis conservées dans des attributs :
        # référence Python obligatoire (une QWidget PySide6 sans référence est
        # détruite dès la fin du slot qui l'a créée — cf. piège tray_app).
        self._history_window: HistoryWindow | None = None
        self._settings_window: SettingsWindow | None = None

        self._state = "idle"

        self.menu = QMenu()
        self.act_toggle = self.menu.addAction(
            icons.monochrome_icon("audio-input-microphone-symbolic", "audio-input-microphone"),
            "Dicter",
        )
        self.act_toggle.triggered.connect(self.client.toggle)
        self.menu.addSeparator()
        self.act_history = self.menu.addAction(QIcon.fromTheme("view-history"), "Historique…")
        self.act_history.triggered.connect(self._open_history)
        self.act_settings = self.menu.addAction(QIcon.fromTheme("configure"), "Réglages…")
        self.act_settings.triggered.connect(self._open_settings)
        self.menu.addSeparator()
        self.act_quit = self.menu.addAction(QIcon.fromTheme("application-exit"), "Quitter")
        self.act_quit.triggered.connect(app.quit)

        self.tray = QSystemTrayIcon(self._icone("idle"), app)
        self.tray.setToolTip(LIBELLES["idle"])
        self.tray.setContextMenu(self.menu)
        self.tray.setVisible(True)
        self.tray.activated.connect(self._on_activated)

        # Surveiller kdeglobals et plasmarc : si le thème Plasma change à chaud,
        # recharger l'icône du systray avec la nouvelle palette du panneau.
        self._theme_watcher = QFileSystemWatcher(self)
        for chemin in (theme.KDEGLOBALS, theme.PLASMARC):
            if chemin.is_file():
                self._theme_watcher.addPath(str(chemin))
        self._theme_watcher.fileChanged.connect(self._on_theme_changed)

        self.client.stateChanged.connect(self._on_state)
        self.client.connected.connect(self._on_connected)
        self.client.daemonLost.connect(self._on_daemon_lost)

        # Sonde le démon ; tant qu'il est injoignable, nouvel essai toutes les 5 s.
        self._retry = QTimer(self)
        self._retry.setInterval(5000)
        self._retry.timeout.connect(self.client.ping)
        self.client.ping()

    def _on_connected(self) -> None:
        self._retry.stop()
        self.client.fetch_model()
        self._on_state(self.client.state)

    def _on_daemon_lost(self) -> None:
        log.warning("Démon injoignable ; nouvel essai dans 5 s")
        self._state = "offline"
        self.tray.setIcon(self._icone("offline"))
        self.tray.setToolTip(LIBELLES["offline"])
        if self.overlay is not None:
            self.overlay.set_state("idle")
        self._retry.start()

    def _on_theme_changed(self, path: str) -> None:
        self.tray.setIcon(self._icone(self._state))
        if path not in self._theme_watcher.files():
            self._theme_watcher.addPath(path)

    @Slot(str)
    def _on_state(self, state: str) -> None:
        self._state = state
        self.tray.setIcon(self._icone(state))
        self.tray.setToolTip(LIBELLES.get(state, "Dictée Whisper"))
        if state == "recording":
            self.act_toggle.setText("Arrêter la dictée")
            self.act_toggle.setIcon(QIcon.fromTheme("media-playback-stop"))
        else:
            self.act_toggle.setText("Dicter")
            self.act_toggle.setIcon(icons.monochrome_icon("audio-input-microphone-symbolic", "audio-input-microphone"))
        if self.overlay is not None:
            self.overlay.set_state(state)

    def _icone(self, state: str) -> QIcon:
        return icons.tray_icon(state)

    @Slot(QSystemTrayIcon.ActivationReason)
    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # Clic gauche : bascule la dictée (comportement attendu d'un toggle).
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.client.toggle()

    def _open_history(self) -> None:
        if self._history_window is None:
            self._history_window = HistoryWindow(self.client, self.app, open_settings=self._open_settings)
            self._history_window.setWindowIcon(icons.window_icon())
        self._history_window.show()
        self._history_window.raise_()
        self._history_window.activateWindow()

    def _open_settings(self) -> None:
        if self._settings_window is None:
            self._settings_window = SettingsWindow(self.client)
            self._settings_window.setWindowIcon(icons.window_icon())
            # Modèle changé dans les Réglages → resynchroniser la puce de l'overlay.
            self._settings_window.configApplied.connect(self.client.fetch_model)
        self._settings_window.show()
        self._settings_window.raise_()
        self._settings_window.activateWindow()


def _expose_system_qt_plugins(system_dir: str) -> None:
    """Rend visibles au processus les catégories Qt système non critiques.

    QT_PLUGIN_PATH étant exploré avant le répertoire de plugins embarqué dans
    PySide6, exposer directement system_dir ferait charger en priorité les
    plugins plateformes du système (ABI Qt système) contre les libs Qt
    embarquées dans le wheel : undefined symbol « Qt_6_PRIVATE_API » → aucun
    plugin plateforme initialisable → abort. On ne crée donc des liens que
    pour styles/ (absent du wheel : Breeze/Union/Oxygen) et platformthemes/
    (fournit le thème KDE Plasma, absent du wheel) ; ces catégories n'utilisent
    que l'API publique et leur échec est non fatal. platforms/ reste fourni
    exclusivement par le wheel.
    """
    target = DATA_DIR / "qt-plugins"
    try:
        target.mkdir(parents=True, exist_ok=True)
        for category in ("styles", "platformthemes"):
            src = Path(system_dir) / category
            if not src.is_dir():
                continue
            dst = target / category
            if dst.is_symlink():
                dst.unlink()
            elif not dst.exists():
                dst.symlink_to(src)
        os.environ["QT_PLUGIN_PATH"] = os.pathsep.join(
            p for p in (str(target), os.environ.get("QT_PLUGIN_PATH", "")) if p
        )
    except OSError as exc:
        log.warning("Plugins Qt système non exposés (%s) : styles intégrés", exc)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # Sur Plasma, forcer le thème plateforme KDE (style + palette système) même si
    # l'unité systemd ne hérite pas des variables de session ; sans effet ailleurs.
    if "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", ""):
        os.environ.setdefault("QT_QPA_PLATFORMTHEME", "kde")
        # PySide6 n'embarque aucun style : sans ceci l'app ne voit que les
        # styles intégrés (Fusion/Windows) et ignore Breeze/Union/Oxygen du
        # système. On n'expose que styles/ et platformthemes/ (voir
        # _expose_system_qt_plugins) pour ne pas court-circuiter les plugins
        # plateformes du wheel avec ceux, ABI-incompatibles, du système.
        for plugin_dir in (
            "/usr/lib/qt6/plugins",
            "/usr/lib64/qt6/plugins",
            "/usr/lib/x86_64-linux-gnu/qt6/plugins",
        ):
            if os.path.isdir(plugin_dir):
                _expose_system_qt_plugins(plugin_dir)
                break
        # Suivre explicitement le style choisi dans les réglages système
        # (kdeglobals [General]style=, ex. « Union ») ; clé absente → laisser le
        # thème KDE appliquer le style par défaut de Plasma (Breeze).
        style = theme.system_style()
        if style:
            os.environ.setdefault("QT_STYLE_OVERRIDE", style)
        log.info("Style système : %s", style or "(défaut Plasma)")
    app = QApplication(sys.argv)
    # Les fenêtres Historique/Réglages sont masquées (et conservées) à la fermeture :
    # sans ceci, Qt considérerait « dernière fenêtre fermée » = quit → le tray et la
    # dictée mourraient à la fermeture d'une fenêtre, et systemd (Restart=on-failure)
    # ne relancerait pas un exit propre.
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("dictee-whisper")
    app.setApplicationDisplayName("Dictée Whisper")
    app.setDesktopFileName("dictee-whisper")
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.error("Aucun service de zone de notification disponible")
        return 1
    # IMPORTANT : garder une référence. Un QObject PySide6 sans parent est
    # détruit dès que le wrapper Python disparaît — sans cette variable,
    # TrayApp (client D-Bus, timers, menu) serait supprimé immédiatement
    # après __init__ ; seule l'icône survivrait (parent = app), inerte.
    tray_app = TrayApp(app)  # noqa: F841 — la référence est le but : voir commentaire
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
