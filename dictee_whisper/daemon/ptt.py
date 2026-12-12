"""Listener clavier via evdev (nécessite une ACL sur /dev/input/event*).

KGlobalAccel ne connaît pas la notion « relâchement de touche » : le PTT est
donc écouté directement depuis les événements clavier. Le démon se réserve
``ptt_key`` (ex. « KEY_F13 » ou combinaison « KEY_LEFTALT+KEY_SPACE »), avec
deux modes (``shortcut_mode``) :

- ``hold`` (défaut) : appui → début dictée, relâchement → fin (push-to-talk) ;
- ``toggle`` : chaque appui (répétition auto ignorée) bascule la dictée —
  appui 1 démarre, appui 2 arrête et transcrit ; le relâchement est ignoré.

Une touche d'annulation optionnelle (``cancel_key``, ex. « KEY_ESC ») peut
aussi être écoutée et émet le signal ``cancelled``.

Le listener tourne dans son propre thread (``ptt-listener``). Les événements
sont annoncés par signaux Qt (``started`` / ``stopped`` / ``pressed`` /
``cancelled``) : le démon les connecte à ses slots, et Qt garantit une
exécution dans le thread du récepteur (connexion « automatique » → différée),
jamais dans le thread du listener — les QTimer et l'état du démon ne sont donc
jamais touchés depuis un thread étranger.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import selectors
import threading
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

if TYPE_CHECKING:  # pragma: no cover — seulement pour l'annotation

    class _Event:
        type: int
        code: int
        value: int


log = logging.getLogger("dictee.ptt")

VIRTUAL_DEVICE_NAME = "dictee-whisper"

try:
    import evdev
    from evdev import ecodes

    EVDEV_DISPO = True
    _TOUCHES_CLAVIER_STD: frozenset[int] = frozenset({ecodes.KEY_A, ecodes.KEY_Z, ecodes.KEY_ENTER, ecodes.KEY_SPACE})
except ImportError:  # pragma: no cover
    EVDEV_DISPO = False
    _TOUCHES_CLAVIER_STD = frozenset()


def parse_key_spec(key_spec: str) -> tuple[int, ...]:
    """Convertit une spécification evdev (« KEY_F13 » ou « KEY_LEFTALT+KEY_SPACE ») en codes."""
    if not EVDEV_DISPO:
        raise RuntimeError("evdev indisponible")
    brut = key_spec.strip()
    if not brut:
        raise ValueError("spécification de touche vide")
    tokens = [part.strip().upper() for part in brut.split("+")]
    if any(not tok for tok in tokens) or len(set(tokens)) != len(tokens):
        raise ValueError(f"spécification de touche invalide : {key_spec}")
    codes: list[int] = []
    for token in tokens:
        if not token.startswith(("KEY_", "BTN_")):
            raise ValueError(f"touche inconnue : {key_spec}")
        code = getattr(ecodes, token, None)
        if not isinstance(code, int):
            raise ValueError(f"touche inconnue : {key_spec}")
        codes.append(code)
    return tuple(codes)


def normalize_key_spec(key_spec: str) -> str:
    """Normalise une spécification valide (vide → chaîne vide)."""
    if not key_spec.strip():
        return ""
    parse_key_spec(key_spec)
    return "+".join(part.strip().upper() for part in key_spec.strip().split("+"))


def is_valid_key_spec(key_spec: str) -> bool:
    """True si ``key_spec`` est vide ou correspond à une ou plusieurs touches evdev valides."""
    if not key_spec.strip():
        return True
    if not EVDEV_DISPO:
        return False
    try:
        parse_key_spec(key_spec)
    except (ValueError, RuntimeError):
        return False
    return True


def keys_overlap_cancel(ptt_spec: str, cancel_spec: str) -> bool:
    """True si ``cancel_spec`` est un sous-ensemble de ``ptt_spec`` (collision garantie)."""
    if not EVDEV_DISPO or not ptt_spec.strip() or not cancel_spec.strip():
        return False
    try:
        return set(parse_key_spec(cancel_spec)).issubset(parse_key_spec(ptt_spec))
    except (ValueError, RuntimeError):
        return False


class PTTListener(QObject):
    """Écoute une touche ou combinaison clavier ; annonce les événements par signaux Qt.

    Signaux émis depuis le thread ``ptt-listener`` :

    - ``started`` / ``stopped`` : mode hold (appui / relâchement) ;
    - ``pressed`` : mode toggle (chaque appui) ;
    - ``cancelled`` : touche d'annulation optionnelle pressée.
    """

    started = Signal()
    stopped = Signal()
    pressed = Signal()
    cancelled = Signal()

    RESCAN_INTERVAL_S: float = 2.0

    def __init__(self, key_name: str, mode: str = "hold", cancel_key: str = "") -> None:
        super().__init__()
        if not EVDEV_DISPO:
            raise RuntimeError("evdev indisponible")
        self.key_name = normalize_key_spec(key_name)
        self.keys: tuple[int, ...] = parse_key_spec(self.key_name)
        self.key: int = self.keys[-1]
        self._key_set: frozenset[int] = frozenset(self.keys)

        self.cancel_key_name = normalize_key_spec(cancel_key) if cancel_key.strip() else ""
        self._cancel_keys: frozenset[int] = (
            frozenset(parse_key_spec(self.cancel_key_name)) if self.cancel_key_name else frozenset()
        )
        if self._cancel_keys and self._cancel_keys.issubset(self._key_set):
            log.warning(
                "cancel_key (%s) chevauche ptt_key (%s) : touche d'annulation désactivée",
                self.cancel_key_name,
                self.key_name,
            )
            self.cancel_key_name = ""
            self._cancel_keys = frozenset()
        self._watched_keys: frozenset[int] = self._key_set | self._cancel_keys

        self.mode = mode if mode in ("hold", "toggle") else "hold"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pressed_by_fd: dict[int, set[int]] = {}
        self._down = False
        self._cancel_down = False
        self._last_perm_errors = 0

        self._status_lock = threading.Lock()
        self._active = False
        self._device_count = 0
        self._permission_ok = True
        self._error = ""

    def _set_status(
        self,
        *,
        active: bool | None = None,
        devices: int | None = None,
        permission_ok: bool | None = None,
        error: str | None = None,
    ) -> None:
        with self._status_lock:
            if active is not None:
                self._active = active
            if devices is not None:
                self._device_count = devices
            if permission_ok is not None:
                self._permission_ok = permission_ok
            if error is not None:
                self._error = error

    def status(self) -> dict[str, object]:
        """Retourne l'état diagnostique courant du listener."""
        with self._status_lock:
            return {
                "active": self._active,
                "devices": self._device_count,
                "permission_ok": self._permission_ok,
                "error": self._error,
                "key": self.key_name,
                "cancel_key": self.cancel_key_name,
                "mode": self.mode,
            }

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ptt-listener", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _pressed_union(self) -> set[int]:
        union: set[int] = set()
        for codes in self._pressed_by_fd.values():
            union |= codes
        return union

    def _sync_release(self) -> None:
        pressed = self._pressed_union()
        if self._cancel_down and not self._cancel_keys.issubset(pressed):
            self._cancel_down = False
        if self._down and not self._key_set.issubset(pressed):
            self._down = False
            if self.mode == "hold":
                self.stopped.emit()

    def _release_device(self, fd: int) -> None:
        self._pressed_by_fd.pop(fd, None)
        self._sync_release()

    def _handle_event(self, event: _Event, fd: int = -1, dev: object | None = None) -> None:
        """Un événement evdev : applique la sémantique du mode courant et gère SYN_DROPPED."""
        if event.type == ecodes.EV_SYN and event.code == ecodes.SYN_DROPPED:
            if dev is not None and hasattr(dev, "active_keys"):
                try:
                    actives = set(dev.active_keys()) & self._watched_keys
                    self._pressed_by_fd[fd] = actives
                except OSError:
                    self._pressed_by_fd.pop(fd, None)
            self._sync_release()
            return

        if event.type != ecodes.EV_KEY or event.code not in self._watched_keys:
            return

        if event.value == 1:  # appui (la répétition auto arrive en value == 2 : ignorée)
            self._pressed_by_fd.setdefault(fd, set()).add(event.code)
            pressed = self._pressed_union()
            if self._key_set.issubset(pressed) and not self._down:
                self._down = True
                if self.mode == "toggle":
                    self.pressed.emit()
                else:
                    self.started.emit()
            elif self._cancel_keys and self._cancel_keys.issubset(pressed) and not self._cancel_down:
                self._cancel_down = True
                self.cancelled.emit()
        elif event.value == 0:  # relâchement
            if fd in self._pressed_by_fd:
                self._pressed_by_fd[fd].discard(event.code)
            self._sync_release()

    def _collect_devices(self, exclude_paths: set[str] | None = None) -> list:
        """Périphériques exposant la combinaison : claviers d'abord, sinon les autres.

        Exclut le clavier virtuel uinput (``dictee-whisper``) et ferme
        systématiquement les descripteurs des périphériques non retenus.
        """
        claviers: list = []
        autres: list = []
        self._last_perm_errors = 0
        for path in evdev.list_devices():
            if exclude_paths and path in exclude_paths:
                continue
            dev = None
            try:
                dev = evdev.InputDevice(path)
                if getattr(dev, "name", "") == VIRTUAL_DEVICE_NAME:
                    with contextlib.suppress(OSError):
                        dev.close()
                    continue
                caps = dev.capabilities().get(ecodes.EV_KEY, [])
                if not self._key_set.issubset(caps):
                    with contextlib.suppress(OSError):
                        dev.close()
                    continue
                est_clavier = "keyboard" in dev.name.lower() or (
                    bool(_TOUCHES_CLAVIER_STD) and _TOUCHES_CLAVIER_STD.issubset(caps)
                )
                (claviers if est_clavier else autres).append(dev)
            except PermissionError:
                self._last_perm_errors += 1
                if dev is not None:
                    with contextlib.suppress(OSError):
                        dev.close()
                continue
            except OSError:
                if dev is not None:
                    with contextlib.suppress(OSError):
                        dev.close()
                continue
        if claviers:
            for d in autres:
                with contextlib.suppress(OSError):
                    d.close()
            return claviers
        return autres

    def _device_path(self, dev: object, fallback: str) -> str:
        path = getattr(dev, "path", None)
        return path if isinstance(path, str) and path else fallback

    def _register_devices(
        self,
        sel: selectors.BaseSelector,
        devices: list,
        fds: dict[int, tuple[str, object]],
        open_paths: set[str],
    ) -> None:
        for idx, dev in enumerate(devices):
            path = self._device_path(dev, f"dev-{dev.fd}-{idx}")
            try:
                sel.register(dev.fd, selectors.EVENT_READ, data=dev)
                fds[dev.fd] = (path, dev)
                open_paths.add(path)
            except (OSError, ValueError, KeyError):
                with contextlib.suppress(OSError):
                    dev.close()

    def _run(self) -> None:
        sel = selectors.DefaultSelector()
        fds: dict[int, tuple[str, object]] = {}
        open_paths: set[str] = set()
        removed_at: dict[str, float] = {}
        try:
            devices = self._collect_devices()
            if not devices and self._last_perm_errors > 0:
                msg = "Accès refusé à /dev/input/event* (groupe input requis)"
                self._set_status(active=False, devices=0, permission_ok=False, error=msg)
                log.warning("Aucun périphérique clavier accessible pour le raccourci (%s) : %s", self.key_name, msg)
                return

            self._register_devices(sel, devices, fds, open_paths)
            if fds:
                self._set_status(active=True, devices=len(fds), permission_ok=True, error="")
                noms = ", ".join(getattr(d, "name", "?") for _, d in fds.values())
                log.info(
                    "Raccourci actif sur %d périphérique(s) [%s] via %s (mode %s)",
                    len(fds),
                    noms,
                    self.key_name,
                    self.mode,
                )
            else:
                self._set_status(active=False, devices=0, permission_ok=True, error="")
                log.info("Aucun clavier détecté pour %s ; attente de branchement (hotplug)", self.key_name)

            last_scan = time.monotonic()
            while not self._stop.is_set():
                if fds:
                    for key, _ in sel.select(timeout=0.2):
                        fd = key.fd
                        entry = fds.get(fd)
                        if entry is None:
                            continue
                        path, dev = entry
                        try:
                            for event in dev.read():
                                self._handle_event(event, fd=fd, dev=dev)
                        except OSError as exc:
                            if exc.errno in (errno.ENODEV, errno.EBADF):
                                log.warning("Périphérique débranché (%s) : retiré du listener", dev)
                                with contextlib.suppress(KeyError, ValueError):
                                    sel.unregister(fd)
                                fds.pop(fd, None)
                                open_paths.discard(path)
                                removed_at[path] = time.monotonic()
                                with contextlib.suppress(OSError):
                                    dev.close()
                                self._release_device(fd)
                                self._set_status(active=bool(fds), devices=len(fds))
                else:
                    self._stop.wait(0.2)

                now = time.monotonic()
                if now - last_scan >= self.RESCAN_INTERVAL_S:
                    last_scan = now
                    recent_removed = {p for p, ts in removed_at.items() if now - ts < self.RESCAN_INTERVAL_S}
                    for p in list(removed_at):
                        if p not in recent_removed:
                            removed_at.pop(p, None)
                    nouveaux = self._collect_devices(exclude_paths=open_paths | recent_removed)
                    if nouveaux:
                        self._register_devices(sel, nouveaux, fds, open_paths)
                        self._set_status(active=bool(fds), devices=len(fds), permission_ok=True, error="")
                        log.info("Nouveau(x) périphérique(s) clavier détecté(s) : %d actif(s)", len(fds))
        finally:
            for _, dev in fds.values():
                with contextlib.suppress(OSError):
                    dev.close()
            with contextlib.suppress(OSError):
                sel.close()
            self._pressed_by_fd.clear()
            self._down = False
            self._cancel_down = False
            self._set_status(active=False, devices=0)


def _is_keyboard_key(code: int) -> bool:
    """True si ``code`` correspond à une touche clavier (exclut BTN_* souris)."""
    if not EVDEV_DISPO:
        return False
    nom = ecodes.KEY.get(code)
    if isinstance(nom, str):
        return nom.startswith("KEY_")
    if isinstance(nom, (tuple, list)):
        return any(isinstance(n, str) and n.startswith("KEY_") for n in nom)
    return False


class HoldWatcher:
    """Suit les touches clavier maintenues au démarrage d'un ``toggle`` pour détecter le relâchement."""

    def __init__(self, entries: list[tuple[object, frozenset[int]]]) -> None:
        self._entries = entries

    @classmethod
    def capture_held_keys(cls) -> HoldWatcher | None:
        """Capture les touches clavier actuellement enfoncées sur les claviers physiques."""
        if not EVDEV_DISPO:
            return None
        entries: list[tuple[object, frozenset[int]]] = []
        for path in evdev.list_devices():
            dev = None
            try:
                dev = evdev.InputDevice(path)
                if getattr(dev, "name", "") == VIRTUAL_DEVICE_NAME:
                    with contextlib.suppress(OSError):
                        dev.close()
                    continue
                caps = dev.capabilities().get(ecodes.EV_KEY, [])
                est_clavier = "keyboard" in dev.name.lower() or (
                    bool(_TOUCHES_CLAVIER_STD) and _TOUCHES_CLAVIER_STD.issubset(caps)
                )
                if not est_clavier:
                    with contextlib.suppress(OSError):
                        dev.close()
                    continue
                pressed = frozenset(c for c in dev.active_keys() if _is_keyboard_key(c))
                if pressed:
                    entries.append((dev, pressed))
                else:
                    with contextlib.suppress(OSError):
                        dev.close()
            except (OSError, PermissionError):
                if dev is not None:
                    with contextlib.suppress(OSError):
                        dev.close()
        return cls(entries) if entries else None

    def still_held(self) -> bool:
        """True si au moins un clavier maintient encore toutes ses touches capturées."""
        for dev, keys in self._entries:
            try:
                if keys.issubset(dev.active_keys()):  # type: ignore[attr-defined]
                    return True
            except OSError:
                continue
        return False

    def close(self) -> None:
        """Ferme les descripteurs de périphériques suivis."""
        for dev, _ in self._entries:
            with contextlib.suppress(OSError):
                dev.close()  # type: ignore[attr-defined]
        self._entries.clear()
