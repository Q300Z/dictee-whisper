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
from PySide6.QtCore import QCoreApplication, QObject, Qt

import dictee_whisper.daemon.ptt as ptt_module
from dictee_whisper.daemon import main as main_module
from dictee_whisper.daemon.ptt import HoldWatcher, PTTListener, is_valid_key_spec, parse_key_spec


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
        self._active_keys: list[int] = []
        self.reads = 0
        self.closed = False
        self.fd_r, self.fd_w = os.pipe()
        self.fd = self.fd_r

    def capabilities(self) -> dict[int, list[int]]:
        return {ecodes.EV_KEY: self._codes}

    def active_keys(self) -> list[int]:
        return list(self._active_keys)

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
    recu: dict[str, list] = {"started": [], "stopped": [], "pressed": [], "cancelled": []}
    # Signaux sans argument : le slot doit être appelable sans paramètre
    # (list.append en exigirait un — d'où les lambdas).
    direct = Qt.ConnectionType.DirectConnection
    listener.started.connect(lambda: recu["started"].append(True), direct)
    listener.stopped.connect(lambda: recu["stopped"].append(True), direct)
    listener.pressed.connect(lambda: recu["pressed"].append(True), direct)
    listener.cancelled.connect(lambda: recu["cancelled"].append(True), direct)
    return recu


def faux_evdev(monkeypatch: pytest.MonkeyPatch, devices: dict[str, FauxDevice]) -> None:
    """Remplace le module evdev de ptt.py par un namespace contrôlé."""

    def _open(path: str) -> FauxDevice:
        dev = devices[path]
        dev.path = path
        return dev

    monkeypatch.setattr(
        ptt_module,
        "evdev",
        types.SimpleNamespace(
            list_devices=lambda: list(devices),
            InputDevice=_open,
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
    assert recu == {"started": [], "stopped": [], "pressed": [], "cancelled": []}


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
    def __init__(self, key: str, mode: str = "hold", cancel_key: str = "") -> None:
        self.key = key
        self.mode = mode
        self.cancel_key = cancel_key
        self.pressed = FauxSignal()
        self.started = FauxSignal()
        self.stopped = FauxSignal()
        self.cancelled = FauxSignal()
        self.demarre = False

    def status(self) -> dict[str, object]:
        return {
            "active": self.demarre,
            "devices": 1 if self.demarre else 0,
            "permission_ok": True,
            "error": "",
            "key": self.key,
            "cancel_key": self.cancel_key,
            "mode": self.mode,
        }


class FauxConfig:
    def __init__(self, mode: str, *, ptt_key: str = "KEY_F13", cancel_key: str = "") -> None:
        self.mode = mode
        self.ptt_key = ptt_key
        self.cancel_key = cancel_key

    def get(self, cle: str, defaut: str | None = None) -> str | None:
        valeurs = {"ptt_key": self.ptt_key, "cancel_key": self.cancel_key, "shortcut_mode": self.mode}
        return valeurs.get(cle, defaut)

    def get_int(self, cle: str) -> int:
        return 300

    def get_bool(self, cle: str) -> bool:
        return False

    def as_dict(self) -> dict[str, str]:
        return {"ptt_key": self.ptt_key, "cancel_key": self.cancel_key, "shortcut_mode": self.mode}


@pytest.fixture
def daemon_simule(monkeypatch: pytest.MonkeyPatch) -> tuple[types.ModuleType, list[FauxPTT]]:
    """Daemon entièrement simulé : PTTListener/HistoryStore/ModeleManager/Recorder fakes."""
    instances: list[FauxPTT] = []

    class FauxPTTInstance(FauxPTT):
        def __init__(self, key: str, mode: str = "hold", cancel_key: str = "") -> None:
            super().__init__(key, mode, cancel_key=cancel_key)
            instances.append(self)

        def start(self) -> None:
            self.demarre = True

        def stop(self) -> None:
            self.demarre = False

    class FauxRecorder:
        running = False

        def __init__(self, device: str | None = None) -> None:
            self.device = device

        def start(self) -> None:
            self.running = True

        def stop(self) -> None:
            self.running = False

        def duration(self) -> float:
            return 0.1

        def frames_array(self) -> object:
            return types.SimpleNamespace(size=0)

    monkeypatch.setattr(main_module, "PTTListener", FauxPTTInstance)
    monkeypatch.setattr(main_module, "HistoryStore", lambda *a, **k: None)
    monkeypatch.setattr(main_module, "ModeleManager", lambda *a, **k: None)
    monkeypatch.setattr(main_module, "Recorder", FauxRecorder)
    monkeypatch.setattr(main_module, "ensure_dirs", lambda: None)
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


def test_cablage_daemon_cancel(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    main_module, instances = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("hold", cancel_key="KEY_ESC"))
    daemon = main_module.Daemon()
    ptt = instances[-1]
    assert ptt.cancel_key == "KEY_ESC"
    assert daemon.cancel in ptt.cancelled.connectes


# -- Validation, combinaisons, annulation, FD hygiene, SYN_DROPPED, hotplug -- #


def test_validation_key_spec() -> None:
    assert parse_key_spec("KEY_F13") == (ecodes.KEY_F13,)
    assert parse_key_spec("key_leftalt + key_space") == (ecodes.KEY_LEFTALT, ecodes.KEY_SPACE)
    assert is_valid_key_spec("")
    assert is_valid_key_spec("KEY_LEFTALT+KEY_LEFTSHIFT+KEY_SPACE")
    for bad in ("EV_KEY", "REL_X", "keys", "KEY_A+KEY_A", "KEY_A+"):
        assert not is_valid_key_spec(bad)
        with pytest.raises(ValueError):
            parse_key_spec(bad)


def test_combinaison_hold_et_toggle() -> None:
    listener = PTTListener("KEY_LEFTALT+KEY_SPACE", mode="hold")
    recu = ecoute(listener)
    feed(listener, [1], code=ecodes.KEY_LEFTALT)
    assert recu["started"] == []  # appui partiel ignoré
    feed(listener, [1], code=ecodes.KEY_SPACE)
    assert len(recu["started"]) == 1
    feed(listener, [2], code=ecodes.KEY_SPACE)
    assert len(recu["started"]) == 1
    feed(listener, [0], code=ecodes.KEY_SPACE)
    assert len(recu["stopped"]) == 1
    feed(listener, [0], code=ecodes.KEY_LEFTALT)
    assert len(recu["stopped"]) == 1

    t_listener = PTTListener("KEY_LEFTALT+KEY_SPACE", mode="toggle")
    t_recu = ecoute(t_listener)
    feed(t_listener, [1], code=ecodes.KEY_LEFTALT)
    feed(t_listener, [1], code=ecodes.KEY_SPACE)
    assert len(t_recu["pressed"]) == 1
    feed(t_listener, [0], code=ecodes.KEY_SPACE)
    feed(t_listener, [0], code=ecodes.KEY_LEFTALT)
    assert len(t_recu["pressed"]) == 1


def test_cancel_key_signal() -> None:
    listener = PTTListener("KEY_F13", mode="hold", cancel_key="KEY_ESC")
    recu = ecoute(listener)
    feed(listener, [1], code=ecodes.KEY_ESC)
    feed(listener, [2], code=ecodes.KEY_ESC)
    assert len(recu["cancelled"]) == 1
    feed(listener, [0], code=ecodes.KEY_ESC)
    feed(listener, [1], code=ecodes.KEY_ESC)
    assert len(recu["cancelled"]) == 2


def test_collect_devices_exclut_clavier_virtuel_et_ferme_rejetes(monkeypatch: pytest.MonkeyPatch) -> None:
    virtuel = FauxDevice(name="dictee-whisper")
    clavier = FauxDevice(name="AT Translated Set 2 keyboard")
    exotique = FauxDevice(name="Boitier exotique")
    sans_touche = FauxDevice(name="Autre clavier", codes=(ecodes.KEY_A,))
    faux_evdev(
        monkeypatch,
        {
            "/dev/input/event1": virtuel,
            "/dev/input/event2": clavier,
            "/dev/input/event3": exotique,
            "/dev/input/event4": sans_touche,
        },
    )
    listener = PTTListener("KEY_F13", mode="hold")
    assert listener._collect_devices() == [clavier]  # noqa: SLF001
    assert virtuel.closed
    assert sans_touche.closed
    assert exotique.closed


def test_enodev_pendant_hold_emet_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    listener = PTTListener("KEY_F13", mode="hold")
    recu = ecoute(listener)
    dev = FauxDevice(events=[FauxEvent(1)])
    os.write(dev.fd_w, b"\x00")
    faux_evdev(monkeypatch, {"/dev/input/event3": dev})

    thread = lance_run(listener)
    assert attends(lambda: len(recu["started"]) == 1)
    dev._read_exception = OSError(errno.ENODEV, "No such device")  # noqa: SLF001
    os.write(dev.fd_w, b"\x00")
    assert attends(lambda: dev.closed and len(recu["stopped"]) == 1)
    listener._stop.set()  # noqa: SLF001
    thread.join(timeout=5)


def test_syn_dropped_resynchronise_hold() -> None:
    listener = PTTListener("KEY_F13", mode="hold")
    recu = ecoute(listener)
    dev = FauxDevice()
    listener._handle_event(FauxEvent(1), fd=dev.fd, dev=dev)  # noqa: SLF001
    assert len(recu["started"]) == 1
    dev._active_keys = []  # touche relâchée pendant la perte d'événements  # noqa: SLF001
    listener._handle_event(FauxEvent(0, code=ecodes.SYN_DROPPED, type_=ecodes.EV_SYN), fd=dev.fd, dev=dev)  # noqa: SLF001
    assert len(recu["stopped"]) == 1


def test_hotplug_detecte_nouveau_clavier(monkeypatch: pytest.MonkeyPatch) -> None:
    devices: dict[str, FauxDevice] = {}
    faux_evdev(monkeypatch, devices)
    listener = PTTListener("KEY_F13", mode="hold")
    listener.RESCAN_INTERVAL_S = 0.05
    recu = ecoute(listener)

    thread = lance_run(listener)
    clavier = FauxDevice(events=[FauxEvent(1), FauxEvent(0)], sur_lecture=listener._stop.set)  # noqa: SLF001
    os.write(clavier.fd_w, b"\x00")
    devices["/dev/input/event9"] = clavier

    thread.join(timeout=5)
    assert not thread.is_alive()
    assert len(recu["started"]) == 1 and len(recu["stopped"]) == 1


def test_daemon_lock_screen_validation_cancel_et_statut(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    main_module, _ = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("hold"))
    daemon = main_module.Daemon()

    # Session verrouillée : start() est ignoré.
    monkeypatch.setattr(daemon, "_is_session_locked", lambda: True)
    daemon.start()
    assert daemon.state is main_module.State.IDLE

    # Enregistrement trop court (< 0.25 s) : stop() repasse en IDLE sans transcrire.
    monkeypatch.setattr(daemon, "_is_session_locked", lambda: False)
    daemon.start()
    assert daemon.state is main_module.State.RECORDING
    daemon.stop()
    assert daemon.state is main_module.State.IDLE

    # cancel() fonctionne aussi en TRANSCRIBING.
    worker = main_module.TranscriptionWorker(None, "small", "fr", None)
    daemon._worker = worker  # noqa: SLF001
    daemon._set_state(main_module.State.TRANSCRIBING)  # noqa: SLF001
    daemon.cancel()
    assert daemon.state is main_module.State.IDLE
    assert worker.cancelled is True

    # Validation applyConfig.
    assert daemon.applyConfig(json.dumps({"ptt_key": "EV_KEY"})) is False
    assert daemon.applyConfig(json.dumps({"cancel_key": "REL_X"})) is False
    assert daemon.applyConfig(json.dumps({"shortcut_mode": "invalid"})) is False

    # getShortcutStatus retourne un JSON valide.
    statut = json.loads(daemon.getShortcutStatus())
    assert statut["backend"] == "evdev"
    assert statut["key"] == "KEY_F13"
    assert statut["active"] is True


def test_collect_devices_garde_vrai_clavier_sans_mot_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    souris = FauxDevice(name="Gaming Mouse Keyboard", codes=(ecodes.KEY_LEFTCTRL, ecodes.KEY_LEFTALT))
    keychron = FauxDevice(
        name="Keychron K8 Pro",
        codes=(
            ecodes.KEY_A,
            ecodes.KEY_Z,
            ecodes.KEY_ENTER,
            ecodes.KEY_SPACE,
            ecodes.KEY_LEFTCTRL,
            ecodes.KEY_LEFTALT,
        ),
    )
    faux_evdev(monkeypatch, {"/dev/input/event2": souris, "/dev/input/event4": keychron})
    listener = PTTListener("KEY_LEFTCTRL+KEY_LEFTALT", mode="toggle")
    retenus = listener._collect_devices()  # noqa: SLF001
    assert souris in retenus and keychron in retenus
    assert not keychron.closed


def test_combinaison_ctrl_alt_toggle() -> None:
    listener = PTTListener("KEY_LEFTCTRL+KEY_LEFTALT", mode="toggle")
    recu = ecoute(listener)
    feed(listener, [1], code=ecodes.KEY_LEFTCTRL)
    assert recu["pressed"] == []
    feed(listener, [1], code=ecodes.KEY_LEFTALT)
    assert len(recu["pressed"]) == 1
    feed(listener, [0], code=ecodes.KEY_LEFTALT)
    feed(listener, [0], code=ecodes.KEY_LEFTCTRL)
    assert len(recu["pressed"]) == 1
    feed(listener, [1], code=ecodes.KEY_LEFTCTRL)
    feed(listener, [1], code=ecodes.KEY_LEFTALT)
    assert len(recu["pressed"]) == 2


def test_daemon_toggle_anti_rebond(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    main_module, _ = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("hold", ptt_key=""))
    daemon = main_module.Daemon()
    monkeypatch.setattr(daemon, "_is_session_locked", lambda: False)
    monkeypatch.setattr(main_module.HoldWatcher, "capture_held_keys", classmethod(lambda cls: None))

    horloge = [100.0]
    monkeypatch.setattr(main_module.time, "monotonic", lambda: horloge[0])

    # Premier toggle : démarre l'enregistrement.
    daemon.toggle()
    assert daemon.state is main_module.State.RECORDING

    # Rafale d'auto-repeat (< 400 ms) : ignorée, l'enregistrement continue.
    for dt in (0.05, 0.05, 0.05, 0.05):
        horloge[0] += dt
        daemon.toggle()
        assert daemon.state is main_module.State.RECORDING

    # Appui réel après la fenêtre anti-rebond : arrête l'enregistrement.
    horloge[0] += 0.5
    daemon.toggle()
    assert daemon.state is main_module.State.IDLE


def test_hold_watcher_capture_et_relachement(monkeypatch: pytest.MonkeyPatch) -> None:
    virtuel = FauxDevice(name="dictee-whisper")
    virtuel._active_keys = [ecodes.KEY_LEFTCTRL]  # noqa: SLF001
    souris = FauxDevice(name="Logitech Mouse", codes=(ecodes.BTN_LEFT,))
    souris._active_keys = [ecodes.BTN_LEFT]  # noqa: SLF001
    clavier = FauxDevice(
        name="Keychron K8",
        codes=(ecodes.KEY_A, ecodes.KEY_Z, ecodes.KEY_ENTER, ecodes.KEY_SPACE, ecodes.KEY_LEFTCTRL, ecodes.KEY_LEFTALT),
    )
    clavier._active_keys = [ecodes.KEY_LEFTCTRL, ecodes.KEY_LEFTALT, ecodes.BTN_LEFT]  # noqa: SLF001
    faux_evdev(
        monkeypatch,
        {"/dev/input/event1": virtuel, "/dev/input/event2": souris, "/dev/input/event3": clavier},
    )

    watcher = HoldWatcher.capture_held_keys()
    assert watcher is not None
    assert virtuel.closed and souris.closed and not clavier.closed
    assert watcher.still_held() is True

    # Relâchement d'une seule touche de la combinaison → plus maintenu.
    clavier._active_keys = [ecodes.KEY_LEFTCTRL]  # noqa: SLF001
    assert watcher.still_held() is False

    watcher.close()
    assert clavier.closed


def test_daemon_toggle_hybride_appui_court(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    main_module, _ = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("hold", ptt_key=""))
    daemon = main_module.Daemon()
    monkeypatch.setattr(daemon, "_is_session_locked", lambda: False)

    horloge = [100.0]
    monkeypatch.setattr(main_module.time, "monotonic", lambda: horloge[0])

    held = [True]

    class FauxWatcher:
        def still_held(self) -> bool:
            return held[0]

        def close(self) -> None:
            pass

    monkeypatch.setattr(main_module.HoldWatcher, "capture_held_keys", classmethod(lambda cls: FauxWatcher()))

    daemon.toggle()
    assert daemon.state is main_module.State.RECORDING

    # Relâchement rapide (< HOLD_THRESHOLD_S) : reste en enregistrement (mode toggle).
    horloge[0] += 0.15
    held[0] = False
    daemon._poll_hold_release()  # noqa: SLF001
    assert daemon.state is main_module.State.RECORDING

    # 2e appui sur le raccourci : termine l'enregistrement.
    horloge[0] += 2.0
    daemon.toggle()
    assert daemon.state is main_module.State.IDLE


def test_daemon_toggle_hybride_maintien_et_relachement(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    main_module, _ = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("hold", ptt_key=""))
    daemon = main_module.Daemon()
    monkeypatch.setattr(daemon, "_is_session_locked", lambda: False)

    horloge = [100.0]
    monkeypatch.setattr(main_module.time, "monotonic", lambda: horloge[0])

    held = [True]

    class FauxWatcher:
        def still_held(self) -> bool:
            return held[0]

        def close(self) -> None:
            pass

    monkeypatch.setattr(main_module.HoldWatcher, "capture_held_keys", classmethod(lambda cls: FauxWatcher()))

    daemon.toggle()
    assert daemon.state is main_module.State.RECORDING

    # Répétitions auto kglobalaccel à 0.6s et 1.2s : ignorées car touches maintenues.
    horloge[0] += 0.6
    daemon.toggle()
    horloge[0] += 0.6
    daemon.toggle()
    assert daemon.state is main_module.State.RECORDING

    # Relâchement après maintien (>= HOLD_THRESHOLD_S) : arrête l'enregistrement.
    horloge[0] += 0.3
    held[0] = False
    daemon._poll_hold_release()  # noqa: SLF001
    assert daemon.state is main_module.State.IDLE

    # Un toggle d'auto-repeat encore en vol 100 ms plus tard est absorbé sans redémarrer.
    horloge[0] += 0.1
    daemon.toggle()
    assert daemon.state is main_module.State.IDLE


def test_daemon_toggle_repli_fin_repetition_sans_evdev(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    main_module, _ = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("hold", ptt_key=""))
    daemon = main_module.Daemon()
    monkeypatch.setattr(daemon, "_is_session_locked", lambda: False)
    monkeypatch.setattr(main_module.HoldWatcher, "capture_held_keys", classmethod(lambda cls: None))

    horloge = [100.0]
    monkeypatch.setattr(main_module.time, "monotonic", lambda: horloge[0])

    daemon.toggle()
    assert daemon.state is main_module.State.RECORDING
    horloge[0] += 0.05
    daemon.toggle()
    assert daemon._repeat_release_timer.isActive()  # noqa: SLF001

    daemon._on_repeat_released()  # noqa: SLF001
    assert daemon.state is main_module.State.IDLE


def test_cancel_key_chevauchant_ptt_key_desactivee() -> None:
    for cancel_spec in ("KEY_LEFTCTRL", "KEY_LEFTCTRL+KEY_LEFTALT"):
        listener = PTTListener("KEY_LEFTCTRL+KEY_LEFTALT", mode="toggle", cancel_key=cancel_spec)
        assert listener.cancel_key_name == ""
        recu = ecoute(listener)
        feed(listener, [1], code=ecodes.KEY_LEFTCTRL)
        feed(listener, [1], code=ecodes.KEY_LEFTALT)
        assert len(recu["pressed"]) == 1
        assert recu["cancelled"] == []


def test_daemon_cancel_bloque_toggle_immediat_et_apply_refuse_conflit(
    daemon_simule: tuple[types.ModuleType, list[FauxPTT]], monkeypatch: pytest.MonkeyPatch
) -> None:
    main_module, _ = daemon_simule
    monkeypatch.setattr(main_module, "Config", lambda: FauxConfig("hold", ptt_key="KEY_LEFTCTRL+KEY_LEFTALT"))
    daemon = main_module.Daemon()
    monkeypatch.setattr(daemon, "_is_session_locked", lambda: False)
    monkeypatch.setattr(main_module.HoldWatcher, "capture_held_keys", classmethod(lambda cls: None))

    horloge = [200.0]
    monkeypatch.setattr(main_module.time, "monotonic", lambda: horloge[0])

    daemon.start()
    assert daemon.state is main_module.State.RECORDING
    daemon.cancel()
    assert daemon.state is main_module.State.IDLE

    # Un toggle dans la fenêtre anti-rebond juste après cancel() est ignoré.
    horloge[0] += 0.05
    daemon.toggle()
    assert daemon.state is main_module.State.IDLE

    # Au-delà de TOGGLE_DEBOUNCE_S, toggle() redémarre normalement.
    horloge[0] += main_module.Daemon.TOGGLE_DEBOUNCE_S + 0.05
    daemon.toggle()
    assert daemon.state is main_module.State.RECORDING

    # applyConfig refuse un cancel_key chevauchant ptt_key.
    import json

    assert not daemon.applyConfig(json.dumps({"ptt_key": "KEY_LEFTCTRL+KEY_LEFTALT", "cancel_key": "KEY_LEFTCTRL"}))
