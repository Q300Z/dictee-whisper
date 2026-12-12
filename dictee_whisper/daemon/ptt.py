"""Listener clavier via evdev (nécessite une ACL sur /dev/input/event*).

Kgglobalaccel ne connaît pas la notion « relâchement de touche » : le PTT est
donc écouté directement depuis les événements clavier. Le démon se réserve
``ptt_key`` (ex. « KEY_F13 »), avec deux modes (``shortcut_mode``) :

- ``hold`` (défaut) : appui → début dictée, relâchement → fin (push-to-talk) ;
- ``toggle`` : chaque appui (répétition auto ignorée) bascule la dictée —
  appui 1 démarre, appui 2 arrête et transcrit ; le relâchement est ignoré.

Le listener tourne dans son propre thread (``ptt-listener``). Les événements
sont annoncés par signaux Qt (``started`` / ``stopped`` / ``pressed``) : le
démon les connecte à ses slots, et Qt garantit une exécution dans le thread
du récepteur (connexion « automatique » → différée), jamais dans le thread
du listener — les QTimer et l'état du démon ne sont donc jamais touchés
depuis un thread étranger.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import select
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

if TYPE_CHECKING:  # pragma: no cover — seulement pour l'annotation

    class _Event:
        type: int
        code: int
        value: int


log = logging.getLogger("dictee.ptt")

try:
    import evdev
    from evdev import ecodes

    EVDEV_DISPO = True
except ImportError:  # pragma: no cover
    EVDEV_DISPO = False


class PTTListener(QObject):
    """Écoute une touche clavier ; annonce les événements par signaux Qt.

    Signaux émis depuis le thread ``ptt-listener`` :

    - ``started`` / ``stopped`` : mode hold (appui / relâchement) ;
    - ``pressed`` : mode toggle (chaque appui).
    """

    started = Signal()
    stopped = Signal()
    pressed = Signal()

    def __init__(self, key_name: str, mode: str = "hold") -> None:
        super().__init__()
        if not EVDEV_DISPO:
            raise RuntimeError("evdev indisponible")
        self.key = getattr(ecodes, key_name, None)
        if self.key is None:
            raise ValueError(f"touche inconnue : {key_name}")
        self.mode = mode if mode in ("hold", "toggle") else "hold"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._down = False

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ptt-listener", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _handle_event(self, event: _Event) -> None:
        """Un événement EV_KEY : applique la sémantique du mode courant."""
        if event.type != ecodes.EV_KEY or event.code != self.key:
            return
        if event.value == 1:  # appui (la répétition auto arrive en value == 2 : ignorée)
            if self._down:
                return
            self._down = True
            if self.mode == "toggle":
                self.pressed.emit()
            else:
                self.started.emit()
        elif event.value == 0:  # relâchement
            if not self._down:
                return
            self._down = False
            if self.mode == "hold":
                self.stopped.emit()

    def _collect_devices(self) -> list:
        """Périphériques exposant la touche : claviers d'abord, sinon les autres.

        ``name`` est un attribut direct de ``evdev.InputDevice`` ; ``info`` est
        un DeviceInfo (NamedTuple sans champ « name ») — lire ``info.name``
        lève un AttributeError (bug v0.9.0).
        """
        claviers: list = []
        autres: list = []
        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
                caps = dev.capabilities().get(ecodes.EV_KEY, [])
                if self.key not in caps:
                    continue
                (claviers if "keyboard" in dev.name.lower() else autres).append(dev)
            except (OSError, PermissionError):
                continue
        return claviers or autres

    def _run(self) -> None:
        devices = self._collect_devices()
        if not devices:
            log.warning("Aucun périphérique clavier accessible pour le raccourci (%s)", self.key)
            return
        log.info("Raccourci actif sur %d périphérique(s) via %s (mode %s)", len(devices), self.key, self.mode)
        fds = {dev.fd: dev for dev in devices}
        try:
            while not self._stop.is_set():
                readable, _, _ = select.select(list(fds), [], [], 0.2)
                for fd in readable:
                    dev = fds.get(fd)
                    if dev is None:
                        continue
                    try:
                        for event in dev.read():
                            self._handle_event(event)
                    except OSError as exc:
                        if exc.errno == errno.ENODEV:  # hotplug : périphérique débranché
                            log.warning("Périphérique débranché (%s) : retiré du listener", dev)
                            fds.pop(fd, None)
                            with contextlib.suppress(OSError):
                                dev.close()
                        # EAGAIN/EWOULDBLOCK et erreurs transitoires : la boucle repart.
        finally:
            for dev in fds.values():
                with contextlib.suppress(OSError):
                    dev.close()
