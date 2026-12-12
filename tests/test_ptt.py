"""Sémantique du listener clavier evdev : modes « hold » et « toggle ».

Les événements sont simulés (``_handle_event`` est testable sans matériel) :
appui = value 1, relâchement = value 0, répétition auto = value 2.
"""

import inspect

from evdev import ecodes

from dictee_whisper.daemon.main import Daemon
from dictee_whisper.daemon.ptt import PTTListener


class FauxEvent:
    def __init__(self, value: int, code: int = ecodes.KEY_F13, type_: int = ecodes.EV_KEY) -> None:
        self.type = type_
        self.code = code
        self.value = value


def make(mode: str, appels: list[str]) -> PTTListener:
    if mode == "toggle":
        return PTTListener("KEY_F13", mode=mode, on_press=lambda: appels.append("press"))
    return PTTListener(
        "KEY_F13",
        mode=mode,
        on_start=lambda: appels.append("start"),
        on_stop=lambda: appels.append("stop"),
    )


def feed(listener: PTTListener, valeurs: list[int], code: int = ecodes.KEY_F13) -> None:
    for valeur in valeurs:
        listener._handle_event(FauxEvent(valeur, code=code))  # noqa: SLF001 — test interne


def test_mode_hold() -> None:
    appels: list[str] = []
    listener = make("hold", appels)
    feed(listener, [1])
    assert appels == ["start"]
    feed(listener, [2])  # répétition auto : ignorée
    assert appels == ["start"]
    feed(listener, [0])
    assert appels == ["start", "stop"]
    feed(listener, [0])  # relâchement fantôme : ignoré
    assert appels == ["start", "stop"]


def test_mode_hold_autre_touche_igneree() -> None:
    appels: list[str] = []
    listener = make("hold", appels)
    feed(listener, [1, 0], code=ecodes.KEY_A)
    assert appels == []


def test_mode_toggle() -> None:
    appels: list[str] = []
    listener = make("toggle", appels)
    feed(listener, [1])  # appui 1 : démarre
    assert appels == ["press"]
    feed(listener, [2, 2])  # maintien : répétitions ignorées
    assert appels == ["press"]
    feed(listener, [0])  # relâchement ignoré en toggle
    assert appels == ["press"]
    feed(listener, [1])  # appui 2 : bascule (arrête et transcrit)
    assert appels == ["press", "press"]
    feed(listener, [0, 1])  # cycle suivant
    assert appels == ["press", "press", "press"]


def test_mode_inconnu_replie_sur_hold() -> None:
    listener = PTTListener("KEY_F13", mode="n'importe quoi")
    assert listener.mode == "hold"


def test_cablage_daemon() -> None:
    """Le démon branche toggle sur start/stop et toggle sur self.toggle."""
    source = inspect.getsource(Daemon._start_ptt)  # noqa: SLF001 — test interne
    assert "on_press=self.toggle" in source
    assert "on_start=self.start, on_stop=self.stop" in source
