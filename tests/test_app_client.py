"""Tests du client D-Bus (DaemonClient._fetch) — sans démon ni bus réel.

``QDBusPendingCallWatcher`` est remplacé par un faux qui capture les instances
créées par le module et permet de servir une réponse déterministe ; le bus est
remplacé après construction. Aucun processus réel n'est lancé.

Invariable vérifié partout : le callback est appelé exactement une fois, avec
le repli (None pour fetch_json, False pour fetch_bool) en cas d'échec — les
gardes appelantes (ex. _chargement_plus du scroll infini) en dépendent.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from PySide6.QtDBus import QDBusMessage
from PySide6.QtWidgets import QApplication

import dictee_whisper.ui.app as app_module
from dictee_whisper.ui.app import DaemonClient

# Watchers créés depuis le dernier reset (la classe factice s'y auto-enregistre).
_WATCHERS: list[FauxWatcher] = []


class FauxReply:
    """Réponse D-Bus factice : type et arguments servis tels quels."""

    def __init__(self, type_: QDBusMessage.MessageType, arguments: list[object]) -> None:
        self._type = type_
        self._arguments = arguments

    def type(self) -> QDBusMessage.MessageType:
        return self._type

    def arguments(self) -> list[object]:
        return self._arguments


class FauxWatcher:
    """Remplace QDBusPendingCallWatcher : capture le connect et sert une réponse."""

    def __init__(self, msg: QDBusMessage, parent: object = None) -> None:
        self.msg = msg
        self._cb: Callable[[object], None] | None = None
        self._reponse: FauxReply | None = None
        self.finished = self  # l'appelant fait watcher.finished.connect(cb)
        _WATCHERS.append(self)

    def connect(self, cb: Callable[[object], None]) -> None:
        self._cb = cb

    def reply(self) -> FauxReply | None:
        return self._reponse

    def deleteLater(self) -> None:
        pass

    def servir(self, reponse: FauxReply) -> None:
        """Déclenche le callback connecté avec la réponse, comme le ferait Qt."""
        self._reponse = reponse
        assert self._cb is not None, "finished.connect jamais appelé"
        self._cb(self)


class FauxBus:
    """Bus factice : enregistre les messages envoyés, sans connexion réelle."""

    def __init__(self) -> None:
        self.msgs: list[QDBusMessage] = []

    def asyncCall(self, msg: QDBusMessage) -> QDBusMessage:
        self.msgs.append(msg)
        return msg


def _client_factice(monkeypatch: pytest.MonkeyPatch) -> tuple[DaemonClient, FauxBus]:
    """DaemonClient avec bus et watchers factices, démon considéré « présent »."""
    _WATCHERS.clear()
    client = DaemonClient()
    bus = FauxBus()
    client._bus = bus  # noqa: SLF001 — bus réel écarté dès la construction
    client._up = True  # noqa: SLF001
    monkeypatch.setattr(app_module, "QDBusPendingCallWatcher", FauxWatcher)
    return client, bus


def _watcher() -> FauxWatcher:
    """Le dernier watcher créé par le module (l'appel en attente de réponse)."""
    assert _WATCHERS, "aucun appel asyncCall → aucun watcher créé"
    return _WATCHERS[-1]


def test_fetch_json_notifie_avec_la_reponse_decodee(monkeypatch: pytest.MonkeyPatch) -> None:
    QApplication.instance() or QApplication([])
    client, bus = _client_factice(monkeypatch)
    recus: list[object] = []
    client.fetch_json("getHistory", ("", 10, "desc", 0), recus.append)
    assert len(bus.msgs) == 1
    _watcher().servir(FauxReply(QDBusMessage.MessageType.ReplyMessage, ['{"entries": []}']))
    assert recus == [{"entries": []}]


def test_fetch_json_reponse_malformee_notifie_avec_repli(monkeypatch: pytest.MonkeyPatch) -> None:
    QApplication.instance() or QApplication([])
    client, bus = _client_factice(monkeypatch)
    recus: list[object] = []
    client.fetch_json("getHistory", (), recus.append)
    _watcher().servir(FauxReply(QDBusMessage.MessageType.ReplyMessage, ["ceci n'est pas du JSON"]))
    assert recus == [None], "le repli doit atteindre le callback (garde appelante bloquée sinon)"


def test_fetch_json_reponse_erreur_notifie_avec_repli(monkeypatch: pytest.MonkeyPatch) -> None:
    QApplication.instance() or QApplication([])
    client, bus = _client_factice(monkeypatch)
    recus: list[object] = []
    client.fetch_json("getHistory", (), recus.append)
    _watcher().servir(FauxReply(QDBusMessage.MessageType.ErrorMessage, []))
    assert recus == [None]


def test_fetch_bool_echec_notifie_false(monkeypatch: pytest.MonkeyPatch) -> None:
    QApplication.instance() or QApplication([])
    client, bus = _client_factice(monkeypatch)
    recus: list[object] = []
    client.fetch_bool("deleteEntry", (1,), recus.append)
    _watcher().servir(FauxReply(QDBusMessage.MessageType.ErrorMessage, []))
    assert recus == [False]


def test_fetch_sans_demon_notifie_le_repli_sans_appeler_le_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    QApplication.instance() or QApplication([])
    client, bus = _client_factice(monkeypatch)
    client._up = False  # noqa: SLF001
    recus: list[object] = []
    client.fetch_json("getHistory", (), recus.append)
    assert recus == [None]
    assert bus.msgs == [] and _WATCHERS == [], "aucun appel ne doit partir sans démon joignable"


def test_fetch_sans_callback_ne_fait_rien(monkeypatch: pytest.MonkeyPatch) -> None:
    QApplication.instance() or QApplication([])
    client, bus = _client_factice(monkeypatch)
    client.fetch_json("getHistory", ())  # noqa: SLF001 — callback None : retour immédiat
    assert bus.msgs == [] and _WATCHERS == []
