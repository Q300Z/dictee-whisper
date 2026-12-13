"""Tests de la fenêtre d'historique (scroll infini) — hors écran, sans démon.

Le client D-Bus est remplacé par un faux qui capture les appels fetch_json et
permet de servir les réponses getHistory de façon déterministe ; aucun
processus réel n'est lancé.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from dictee_whisper.ui.history import HistoryWindow, _EntryCard

# noqa: SLF001 partout : les tests exercent volontairement les méthodes privées.


def _entree(i: int) -> list[object]:
    """Entrée getHistory valide : [id, date_iso, durée, texte, modèle, octets, audio]."""
    return [i, f"2026-01-01T08:00:{i % 60:02d}", 1.0, f"texte {i}", "small", 1024, ""]


def _purger() -> None:
    """Traite les deleteLater() pour que findChildren ne compte que les cartes vivantes."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class FauxClient:
    """Client D-Bus factice : capture les réponses getHistory sans démon."""

    class _Sig:
        def connect(self, _cb: object) -> None:
            pass

    def __init__(self) -> None:
        self.stateChanged = self._Sig()
        self.connected = self._Sig()
        self.appels: list[tuple[str, tuple[object, ...], Callable[[object], None]]] = []

    def fetch_json(self, member: str, args: tuple = (), cb: object = None) -> None:
        self.appels.append((member, args, cb))  # type: ignore[arg-type]

    def fetch_bool(self, _member: str, _args: tuple = (), _cb: object = None) -> None:
        pass

    def call(self, _member: str, _args: tuple = ()) -> None:
        pass

    def repondre(self, index: int, entrees: list[object], total: int) -> None:
        """Simule la réponse asynchrone au i-ème appel fetch_json."""
        _m, _a, cb = self.appels[index]
        cb({"entries": entrees, "total_count": total, "total_size": 0, "pending_migration": 0})


def test_scroll_infini_charges_les_pages_en_append() -> None:
    app = QApplication.instance() or QApplication([])
    """Trois pages de 100/100/50 : chaque page s'ajoute, plus rien au-delà du total."""
    client = FauxClient()
    win = HistoryWindow(client, app)
    total = 250

    # Page 1 servie par l'appel initial de refresh() (offset 0).
    assert client.appels[0][1][3] == 0
    client.repondre(0, [_entree(i) for i in range(100)], total)
    assert win._nb_affichees == 100  # noqa: SLF001
    assert len(win._page.findChildren(_EntryCard)) == 100  # noqa: SLF001
    assert "150 de plus à charger" in win._pied.text()  # noqa: SLF001

    # Page 2 (déclenchée par le scroll).
    win._charger_plus()  # noqa: SLF001
    assert client.appels[1][1][3] == 100
    client.repondre(1, [_entree(i) for i in range(100, 200)], total)
    assert win._nb_affichees == 200  # noqa: SLF001
    assert len(win._page.findChildren(_EntryCard)) == 200  # noqa: SLF001

    # Page 3 (50 restantes) : tout est chargé, le pied de page n'annonce plus rien.
    win._charger_plus()  # noqa: SLF001
    assert client.appels[2][1][3] == 200
    client.repondre(2, [_entree(i) for i in range(200, 250)], total)
    assert win._nb_affichees == 250  # noqa: SLF001
    assert len(win._page.findChildren(_EntryCard)) == 250  # noqa: SLF001
    assert "à charger" not in win._pied.text()  # noqa: SLF001

    # Scroll sans reste : aucun appel supplémentaire.
    win._on_scroll(0)  # noqa: SLF001
    assert len(client.appels) == 3  # noqa: SLF001


def test_recherche_reinitialise_la_pagination() -> None:
    app = QApplication.instance() or QApplication([])
    """Une recherche repart à l'offset 0 ; la réponse d'une page précédente
    (génération obsolète) est ignorée au lieu d'être ajoutée en double."""
    client = FauxClient()
    win = HistoryWindow(client, app)
    client.repondre(0, [_entree(i) for i in range(100)], 250)
    win._charger_plus()  # noqa: SLF001  (page 2 en attente, offset 100)

    win._search.setText("abc")  # noqa: SLF001
    win.refresh()
    assert client.appels[2][1][0] == "abc"  # noqa: SLF001
    assert client.appels[2][1][3] == 0  # noqa: SLF001

    # Réponse de la page 2 : génération obsolète → ignorée.
    client.repondre(1, [_entree(i) for i in range(100, 200)], 250)
    assert win._nb_affichees == 100  # noqa: SLF001
    assert win._chargement_plus is False  # noqa: SLF001

    # La page 1 de la recherche s'affiche à nouveau (remplace, n'ajoute pas).
    client.repondre(2, [_entree(i) for i in range(100)], 250)
    _purger()
    assert win._nb_affichees == 100  # noqa: SLF001
    assert len(win._page.findChildren(_EntryCard)) == 100  # noqa: SLF001


def test_page_suivante_vide_ne_change_rien() -> None:
    app = QApplication.instance() or QApplication([])
    """Une page vide (concurrence : quelqu'un a supprimé) n'ajoute aucune carte
    et relâche la garde anti-double-chargement."""
    client = FauxClient()
    win = HistoryWindow(client, app)
    client.repondre(0, [_entree(i) for i in range(100)], 250)
    win._charger_plus()  # noqa: SLF001
    client.repondre(1, [], 250)
    assert win._nb_affichees == 100  # noqa: SLF001
    assert win._chargement_plus is False  # noqa: SLF001
    assert len(win._page.findChildren(_EntryCard)) == 100  # noqa: SLF001


def test_reponse_inattendue_ignores() -> None:
    app = QApplication.instance() or QApplication([])
    """Une réponse malformée (chaîne au lieu d'un dictionnaire) ne casse rien."""
    client = FauxClient()
    win = HistoryWindow(client, app)
    win._on_history("n'importe quoi", win._generation)  # noqa: SLF001
    assert win._nb_affichees == 0  # noqa: SLF001
