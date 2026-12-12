"""Listener clavier evdev : sémantique des modes, boucle ``_run``, câblage.

``_handle_event`` reçoit des événements synthétiques (appui = value 1,
relâchement = value 0, répétition auto = value 2) ; ``_run`` est exercé
avec de faux périphériques (vrais fds de pipe, ``read()`` synthétique),
donc sans matériel. Les signaux ``started``/``stopped``/``pressed``
remplacent les callbacks directs (exécution différée vers le thread du
démon — cf. ptt.py).
"""

import contextlib
import errno
import os
import threading
import time
import types
from collections.abc import Callable
from typing import NamedTuple

import pytest
from evdev import ecodes
from PySide6.QtCore import QCoreApplication, QObject

import dictee_whisper.daemon.ptt as ptt_module
from dictee_whisper.daemon import main as main_module
from dictee_whisper.daemon.ptt import PTTListener


class FauxEvent:
    def __init__(self, value: int, code: int = ecodes.KEY_F13, type_: int = ecodes.EV_KEY) -> None:
        self.type = type_
        self.code = code
        self.value = value


class FauxInfo(NamedTuple):
    """Comme evdev.DeviceInfo : aucun champ « name » (bug v0.9.0 : ``info.name``)."""

    bustype: int
    vendor: int
    product: int
    version: int


class FauxDevice:
    """Substitut d'``evdev.InputDevice`` : fd de pipe réel + événements synthétiques."""

    def __init__(
        self,
        name: str = "Faux Keyboard USB",
        codes: tuple[int, ...] = (ecodes.KEY_F13,),
        events: list | None = None,
        read_exception: Exception | None = None,
        sur_lecture: Callable[[], None] | None = None,
    ) -> None:
        self.name = name
        self.info = FauxInfo(0x11, 0x0001, 0x0001, 0x0001)  # sans champ name
        self._codes = list(codes)
        self._events = list(events or [])
        self._read_exception = read_exception
        self._sur_lecture = sur_lecture
        self.reads = 0
        self.closed = False
        self.fd_r, self.fd_w = os.pipe()
        self.fd = self.fd_r

    def capabilities(self) -> dict[int, list[int]]:
        return {ecodes.EV_KEY: self._codes}

    def read(self) -> list:
        self.reads += 1
        if self._read_exception:
            raise self._read_exception
        events, self._events = self._events, []
        if self._sur_lecture:
            self._sur_lecture()
        return events

    def close(self) -> None:
        self.closed = True
        for fd in (self.fd_r, self.fd_w):
            with contextlib.suppress(OSError):
                os.close(fd)


def feed(listener: PTTListener, valeurs: list[int], code: int = ecodes.KEY_F13) -> None:
    for valeur in valeurs:
        listener._handle_event(FauxEvent(valeur, code=code))  # noqa: SLF001 — test interne


def ecoute(listener: PTTListener) -> dict[str, list]:
    """Collecte les signaux dans un dictionnaire (connexions directes en test)."""
    recu: dict[str, list] = {"started": [], "stopped": [], "pressed": []}
    # Signaux sans argument : le slot doit être appelable sans paramètre
    # (list.append en exigirait un — d'où les lambdas).
    listener.started.connect(lambda: recu["started"].append(True))
    listener.stopped.connect(lambda: recu["stopped"].append(True))
    listener.pressed.connect(lambda: recu["pressed"].append(True))
    return recu


def faux_evdev(monkeypatch: pytest.MonkeyPatch, devices: dict[str, FauxDevice]) -> None:
    """Remplace le module evdev de ptt.py par un namespace contrôlé."""
    monkeypatch.setattr(
        ptt_module,
        "evdev",
        types.SimpleNamespace(
            list_devices=lambda: list(devices),
            InputDevice=lambda path: devices[path],
            ecodes=ecodes,
        ),
    )


def lance_run(listener: PTTListener) -> threading.Thread:
    thread = threading.Thread(target=listener._run, name="ptt-test", daemon=True)  # noqa: SLF001
    thread.start()
    return thread


def attends(condition: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


# -- Sémantique des modes ------------------------------------------------------ #


def test_mode_hold() -> None:
    listener = PTTListener("KEY_F13", mode="hold")
    recu = ecoute(listener)
    feed(listener, [1])
    assert len(recu["started"]) == 1 and not recu["stopped"] and not recu["pressed"]
    feed(listener, [2])  # répétition auto : ignorée
    assert len(recu["started"]) == 1
    feed(listener, [0])
    assert len(recu["stopped"]) == 1
    feed(listener, [0])  # relâchement fantôme : ignoré
    assert len(recu["stopped"]) == 1


def test_mode_hold_autre_touche_igneree() -> None:
    listener = PTTListener("KEY_F13", mode="hold")
    recu = ecoute(listener)
    feed(listener, [1, 0], code=ecodes.KEY_A)
    assert recu == {"started": [], "stopped": [], "pressed": []}


def test_mode_toggle() -> None:
    listener = PTTListener("KEY_F13", mode="toggle")
    recu = ecoute(listener)
    feed(listener, [1])  # appui 1 : bascule
    assert len(recu["pressed"]) == 1 and not recu["started"] and not recu["stopped"]
    feed(listener, [2, 2])  # maintien : répétitions ignorées
    assert len(recu["pressed"]) == 1
    feed(listener, [0])  # relâchement ignoré en toggle
    assert len(recu["pressed"]) == 1
    feed(listener, [1])  # appui 2 : bascule de nouveau
    assert len(recu["pressed"]) == 2


def test_mode_inconnu_replie_sur_hold() -> None:
    listener = PTTListener("KEY_F13", mode="n'importe quoi")
    assert listener.mode == "hold"


# -- Boucle _run (sans matériel : pipes + événements synthétiques) ------------- #


class FauxRecepteur(QObject):
    """Récepteur QObject (comme le démon) : signaux livérés en file d'attente."""

    def __init__(self) -> None:
        super().__init__()
        self.started = 0
        self.stopped = 0

    def note_started(self) -> None:
        self.started += 1

    def note_stopped(self) -> None:
        self.stopped += 1


def application() -> QCoreApplication:
    return QCoreApplication.instance() or QCoreApplication([])


def vide_la_file(app: QCoreApplication, condition: Callable[[], bool], timeout: float = 2.0) -> None:
    """Traite les événements en attente jusqu'à ``condition`` (délivrance différée)."""
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)


def test_run_hold_de_bout_en_bout(monkeypatch: pytest.MonkeyPatch) -> None:
    """list_devices → _collect_devices → boucle select → signaux → fermeture fd."""
    app = application()
    listener = PTTListener("KEY_F13", mode="hold")
    recepteur = FauxRecepteur()
    listener.started.connect(recepteur.note_started)
    listener.stopped.connect(recepteur.note_stopped)
    dev = FauxDevice(events=[FauxEvent(1), FauxEvent(0)], sur_lecture=listener._stop.set)  # noqa: SLF001
    os.write(dev.fd_w, b"\x00")  # pipe lisible : select retourne le fd
    faux_evdev(monkeypatch, {"/dev/input/event3": dev})

    thread = lance_run(listener)
    thread.join(timeout=5)
    assert not thread.is_alive()
    # Les signaux sont émis depuis le thread du listener : livraison différée
    # vers le thread du récepteur (file d'attente), vidée par processEvents.
    vide_la_file(app, lambda: recepteur.started and recepteur.stopped)
    assert recepteur.started == 1 and recepteur.stopped == 1
    assert dev.closed  # les fd sont fermés en sortant de _run


def test_signaux_livres_au_thread_du_recepteur() -> None:
    """Émission depuis un autre thread → connexion automatique → différée.

    C'est le mécanisme de sûreté inter-threads du PTT : le listener émet
    depuis son thread, le démon (QObject du thread principal) reçoit ses
    slots via la file d'attente — ses QTimer ne sont jamais touchés hors
    thread principal.
    """
    app = application()
    listener = PTTListener("KEY_F13", mode="hold")
    recepteur = FauxRecepteur()
    listener.started.connect(recepteur.note_started)
    threading.Thread(target=listener.started.emit).start()  # noqa: S608 — émission de test
    vide_la_file(app, lambda: recepteur.started == 1)
    assert recepteur.started == 1


def test_run_peripherique_debranche(monkeypatch: pytest.MonkeyPatch) -> None:
    """ENODEV (hotplug) : le fd est retiré et le device fermé, la boucle survit."""
    listener = PTTListener("KEY_F13", mode="hold")
    dev = FauxDevice(read_exception=OSError(errno.ENODEV, "No such device"))
    os.write(dev.fd_w, b"\x00")
    faux_evdev(monkeypatch, {"/dev/input/event3": dev})

    thread = lance_run(listener)
    assert attends(lambda: dev.closed), "ENODEV : le périphérique doit être fermé"
    assert thread.is_alive(), "la boucle survit au débranchement (fd retiré)"
    listener._stop.set()  # noqa: SLF001
    thread.join(timeout=5)
    assert not thread.is_alive()


# -- _collect_devices : claviers d'abord, repli, regression info.name ---------- #


def test_collect_devices_claviers_puis_repli(monkeypatch: pytest.MonkeyPatch) -> None:
    clavier = FauxDevice(name="AT Translated Set 2 keyboard")
    exotique = FauxDevice(name="Boitier exotique")
    sans_touche = FauxDevice(name="Autre clavier", codes=(ecodes.KEY_A,))
    devices = {"/dev/input/event3": clavier, "/dev/input/event5": exotique, "/dev/input/event7": sans_touche}
    faux_evdev(monkeypatch, devices)

    listener = PTTListener("KEY_F13", mode="hold")
    # Clavier présent : seul lui est retenu (les autres appareils sont ignorés).
    assert listener._collect_devices() == [clavier]  # noqa: SLF001 — test interne

    # Plus aucun clavier : repli sur les autres périphériques portant la touche.
    del devices["/dev/input/event3"]
    listener2 = PTTListener("KEY_F13", mode="hold")
    assert listener2._collect_devices() == [exotique]  # noqa: SLF001 — test interne


# -- Câblage du démon ---------------------------------------------------------- #


class FauxSignal:
    def __init__(self) -> None:
        self.connectes: list = []

    def connect(self, cible: object) -> None:
        self.connectes.append(cible)


class FauxPTT:
    def __init__(self, key: str, mode: str = "hold") -> None:
        self.key = key
        self.mode = mode
        self.pressed = FauxSignal()
        self.started = FauxSignal()
        self.stopped = FauxSignal()
        self.demarre = False


class FauxConfig:
    def __init__(self, mode: str) -> None:
        self.mode = mode

    def get(self, cle: str, defaut: str | None = None) -> str | None:
        return {"ptt_key": "KEY_F13", "shortcut_mode": self.mode}.get(cle, defaut)

    def get_int(self, cle: str) -> int:
        return 300


@pytest.fixture
def daemon_simule(monkeypatch: pytest.MonkeyPatch) -> tuple[types.ModuleType, list[FauxPTT]]:
    """Daemon entièrement simulé : PTTListener/HistoryStore/ModeleManager/Recorder fakes."""
    instances: list[FauxPTT] = []

    class FauxPTTInstance(FauxPTT):
        def __init__(self, key: str, mode: str = "hold") -> None:
            super().__init__(key, mode)
            instances.append(self)

        def start(self) -> None:
            self.demarre = True

        def stop(self) -> None:
            self.demarre = False

    monkeypatch.setattr(main_module, "PTTListener", FauxPTTInstance)
    monkeypatch.setattr(main_module, "HistoryStore", lambda *a, **k: None)
    monkeypatch.setattr(main_module, "ModeleManager", lambda *a, **k: None)
    monkeypatch.setattr(main_module, "Recorder", lambda device=None: None)
    return main_module, instances


def test_cablage_daemon_toggle(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    main_module, instances = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("toggle"))
    daemon = main_module.Daemon()
    ptt = instances[-1]
    assert ptt.mode == "toggle" and ptt.demarre
    assert daemon.toggle in ptt.pressed.connectes
    assert ptt.started.connectes == [] and ptt.stopped.connectes == []


def test_cablage_daemon_hold(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    main_module, instances = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("hold"))
    daemon = main_module.Daemon()
    ptt = instances[-1]
    assert ptt.mode == "hold" and ptt.demarre
    assert daemon.start in ptt.started.connectes
    assert daemon.stop in ptt.stopped.connectes
    assert ptt.pressed.connectes == []
