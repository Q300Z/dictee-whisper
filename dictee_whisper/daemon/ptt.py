"""Listener clavier via evdev (nécessite une ACL sur /dev/input/event*).

Kgglobalaccel ne connaît pas la notion « relâchement de touche » : le PTT est
donc écouté directement depuis les événements clavier. Le démon se réserve
``ptt_key`` (ex. « KEY_F13 »), avec deux modes (``shortcut_mode``) :

- ``hold`` (défaut) : appui → début dictée, relâchement → fin (push-to-talk) ;
- ``toggle`` : chaque appui (répétition auto ignorée) bascule la dictée —
  appui 1 démarre, appui 2 arrête et transcrit ; le relâchement est ignoré.
"""

from __future__ import annotations

import logging
import select
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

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


class PTTListener:
    """Écoute une touche clavier ; callbacks selon ``mode`` (voir module)."""

    def __init__(
        self,
        key_name: str,
        mode: str = "hold",
        on_start: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        on_press: Callable[[], None] | None = None,
    ) -> None:
        if not EVDEV_DISPO:
            raise RuntimeError("evdev indisponible")
        self.key = getattr(ecodes, key_name, None)
        if self.key is None:
            raise ValueError(f"touche inconnue : {key_name}")
        self.mode = mode if mode in ("hold", "toggle") else "hold"
        self.on_start = on_start
        self.on_stop = on_stop
        self.on_press = on_press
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
        if event.type != evdev.ecodes.EV_KEY or event.code != self.key:
            return
        if event.value == 1:  # appui (la répétition auto arrive en value == 2 : ignorée)
            if self._down:
                return
            self._down = True
            if self.mode == "toggle":
                if self.on_press:
                    self.on_press()
            elif self.on_start:
                self.on_start()
        elif event.value == 0:  # relâchement
            if not self._down:
                return
            self._down = False
            if self.mode == "hold" and self.on_stop:
                self.on_stop()

    def _run(self) -> None:
        devices = []
        try:
            for path in evdev.list_devices():
                try:
                    dev = evdev.InputDevice(path)
                    caps = dev.capabilities().get(evdev.ecodes.EV_KEY, [])
                    if self.key in caps and dev.info.name.lower().find("keyboard") >= 0 or self.key in caps:
                        devices.append(dev)
                except (OSError, PermissionError):
                    continue
            if not devices:
                log.warning("Aucun périphérique clavier accessible pour le raccourci (%s)", self.key)
                return
            log.info("Raccourci actif sur %d périphérique(s) via %s (mode %s)", len(devices), self.key, self.mode)
            fds = {dev.fd: dev for dev in devices}
            while not self._stop.is_set():
                readable, _, _ = select.select(list(fds), [], [], 0.2)
                for fd in readable:
                    dev = fds[fd]
                    try:
                        for event in dev.read():
                            self._handle_event(event)
                    except (OSError, BlockingIOError):
                        continue
        except Exception:
            log.exception("Erreur du listener clavier")
