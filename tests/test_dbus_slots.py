"""Audit statique des signatures @Slot du démon D-Bus — sans lancer de processus.

Verrouille les deux pièges déjà rencontrés (cf. commits 1dcd3dd et 77c894e) :
1. un type non marshallable sur D-Bus (ex. ``QObject``) → « Skipped method …
   Pointers are not supported » à chaque introspection du démon ;
2. un décorateur @Slot dont le nombre de types diverge de la signature Python
   → « no slot matched » côté client.

Analyse AST pure de ``dictee_whisper/daemon/main.py`` : ni démon, ni bus, ni Qt.
"""

from __future__ import annotations

import ast
from pathlib import Path

# Types que PySide6 sait marshallers sur D-Bus (noms acceptés dans @Slot).
_TYPES_DBUS = frozenset(
    {
        "str",
        "int",
        "uint",
        "bool",
        "float",
        "double",
        "short",
        "ushort",
        "byte",
        "long",
        "ulong",
        "qlonglong",
        "qulonglong",
        "qint32",
        "quint32",
        "qint64",
        "quint64",
        "QByteArray",
        "QStringList",
        "QVariant",
        "QVariantMap",
    }
)

_MAIN = Path(__file__).resolve().parent.parent / "dictee_whisper" / "daemon" / "main.py"


def _arbre_daemon() -> ast.ClassDef:
    """Classe Daemon du module principal du démon (celle qui est enregistrée sur le bus)."""
    arbre = ast.parse(_MAIN.read_text(encoding="utf-8"))
    daemon = next((n for n in arbre.body if isinstance(n, ast.ClassDef) and n.name == "Daemon"), None)
    assert daemon is not None, "classe Daemon introuvable dans main.py"
    return daemon


def _decors_slot(meth: ast.FunctionDef) -> list[ast.Call]:
    """Décorateurs @Slot(...) d'une méthode (appels uniquement ; @Slot nu exclu)."""
    return [d for d in meth.decorator_list if isinstance(d, ast.Call) and getattr(d.func, "id", "") == "Slot"]


def _slots_du_daemon() -> list[tuple[str, list[str], str | None, int]]:
    """Pour chaque @Slot du Démon : (nom, types positionnels, result, nb_params hors self)."""
    sortie: list[tuple[str, list[str], str | None, int]] = []
    for meth in _arbre_daemon().body:
        if not isinstance(meth, ast.FunctionDef):
            continue
        for dec in _decors_slot(meth):
            types_pos = [ast.unparse(a) for a in dec.args]
            result = next((ast.unparse(kw.value) for kw in dec.keywords if kw.arg == "result"), None)
            params = [p for p in meth.args.posonlyargs + meth.args.args if p.arg != "self"]
            sortie.append((meth.name, types_pos, result, len(params)))
    return sortie


def test_daemon_expose_un_nombre_de_slots_suffisant() -> None:
    # Garde-fou : si la classe Daemon est renommée ou découpée, l'audit ne doit
    # pas passer silencieusement sur zéro slot.
    assert len(_slots_du_daemon()) >= 15


def test_tous_types_slots_marshallables_sur_dbus() -> None:
    for nom, types_pos, result, _ in _slots_du_daemon():
        for t in types_pos:
            assert t in _TYPES_DBUS, (
                f"{nom}: type {t!r} non marshallable — un argument QObject* sur un slot exposé "
                "déclenche « Pointers are not supported » à chaque introspection"
            )
        if result is not None:
            r = result.strip("'\"")
            assert r in _TYPES_DBUS, f"{nom}: result={result!r} non marshallable sur D-Bus"


def test_signature_slot_alignee_avec_les_parametres_python() -> None:
    # Le piège 1dcd3dd : @Slot(str, int, str) sur une méthode à 4 paramètres →
    # l'introspection D-Bus annonce 3 arguments, le client échoue en « no slot
    # matched ». Le décorateur fixe la signature exposée, pas la signature Python.
    for nom, types_pos, _, nb_params in _slots_du_daemon():
        if types_pos:  # @Slot() sans types : signature inférée des annotations (cf. test suivant)
            assert len(types_pos) == nb_params, (
                f"{nom}: @Slot annonce {len(types_pos)} type(s) pour {nb_params} paramètre(s) "
                "— divergence = « no slot matched » côté client"
            )


def test_slot_sans_type_explicite_a_des_parametres_annotes() -> None:
    # @Slot() sans types : PySide6 infère la signature D-Bus des annotations
    # Python ; un paramètre non annoté rendrait l'introspection impossible.
    for meth in _arbre_daemon().body:
        if not isinstance(meth, ast.FunctionDef):
            continue
        if any(not d.args for d in _decors_slot(meth)):
            for p in meth.args.posonlyargs + meth.args.args:
                if p.arg != "self":
                    assert p.annotation is not None, (
                        f"{meth.name}: @Slot() sans types mais paramètre {p.arg!r} non annoté"
                    )
