"""Palette système : lit les couleurs actives de ``kdeglobals`` (thème Plasma).

L'overlay n'impose aucun style : il suit le thème du système en lisant les
sections ``[Colors:*]`` de ``~/.config/kdeglobals`` — ce sont les couleurs
réellement appliquées par Plasma (scheme courant, y compris les schemes
custom, avec leur accent). Les couleurs dérivées (bordures, survols) sont
des mélanges entre les rôles de base : une seule règle, lisible sur un thème
clair comme sombre, sans avoir à inventer une palette par scheme.

Repli : Breeze Light (les valeurs des maquettes ``.stitch/designs/``) si
kdeglobals est absent ou illisible.
"""

from __future__ import annotations

import configparser
from pathlib import Path

KDEGLOBALS = Path.home() / ".config" / "kdeglobals"

# Repli : Breeze Light (valeurs des maquettes Stitch).
FALLBACK: dict[str, str] = {
    "surface": "#eff0f1",  # [Colors:Window] BackgroundNormal
    "text": "#232629",  # [Colors:Window] ForegroundNormal
    "accent": "#3daee9",  # [Colors:Window] DecorationFocus (= accent système)
    "negative": "#da4453",  # [Colors:Window] ForegroundNegative
    "chip": "#e3e5e6",  # puce modèle (maquette)
}

# Rôles internes -> (section kdeglobals, clé)
_ROLES: dict[str, tuple[str, str]] = {
    "surface": ("Colors:Window", "BackgroundNormal"),
    "text": ("Colors:Window", "ForegroundNormal"),
    "accent": ("Colors:Window", "DecorationFocus"),
    "negative": ("Colors:Window", "ForegroundNegative"),
    "chip": ("Colors:Button", "BackgroundNormal"),
}

_WHITE = (255, 255, 255)


def _to_hex(raw: str) -> str | None:
    """« 239,240,241 » -> « #eff0f1 » ; None si illisible."""
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 3:
        return None
    try:
        r, g, b = (int(p) & 0xFF for p in parts)
    except ValueError:
        return None
    return f"#{r:02x}{g:02x}{b:02x}"


def _mix(c1: str, c2: str, t: float) -> str:
    """Mélange linéaire : ``t`` = fraction de c2 dans le résultat."""
    a = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
    b = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
    return "#{:02x}{:02x}{:02x}".format(*(round(x + (y - x) * t) for x, y in zip(a, b, strict=True)))


def system_style() -> str | None:
    """Valeur de ``style=`` sous ``[General]`` dans kdeglobals, sinon ``None``.

    Clé absente → Plasma applique son style par défaut (Breeze) : on renvoie
    ``None`` pour laisser Qt faire de même. Clé présente (ex. « Union ») →
    l'appelant peut l'appliquer explicitement.
    """
    if not KDEGLOBALS.is_file():
        return None
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(KDEGLOBALS, encoding="utf-8")
    except (OSError, configparser.Error):
        return None
    return parser.get("General", "style", fallback=None) or None


def system_palette() -> dict[str, str]:
    """Palette courante du système, en ``#rrggbb``.

    Clés : surface, text, accent, negative, chip (rôles lus dans kdeglobals)
    plus border, border_strong, accent_hover, chip_hover (dérivées).
    Repli silencieux sur Breeze Light si kdeglobals est absent ou illisible.
    """
    base = dict(FALLBACK)
    if KDEGLOBALS.is_file():
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(KDEGLOBALS, encoding="utf-8")
        except (OSError, configparser.Error):
            parser = None
        if parser is not None:
            for role, (section, key) in _ROLES.items():
                if parser.has_section(section):
                    value = _to_hex(parser.get(section, key, fallback=""))
                    if value:
                        base[role] = value
    palette = dict(base)
    # Couleurs dérivées : une règle unique, valable clair comme sombre.
    palette["border"] = _mix(base["surface"], base["text"], 0.12)
    palette["border_strong"] = _mix(base["surface"], base["text"], 0.18)
    palette["accent_hover"] = _mix(base["accent"], "#ffffff", 0.22)
    palette["chip_hover"] = _mix(base["chip"], base["text"], 0.08)
    return palette
