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
PLASMARC = Path.home() / ".config" / "plasmarc"
PLASMA_THEME_DIRS: tuple[Path, ...] = (
    Path.home() / ".local" / "share" / "plasma" / "desktoptheme",
    Path("/usr/share/plasma/desktoptheme"),
)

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


def _lire_roles(chemin: Path, base: dict[str, str]) -> None:
    """Met à jour ``base`` avec les rôles ``[Colors:*]`` présents dans ``chemin``."""
    if not chemin.is_file():
        return
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(chemin, encoding="utf-8")
    except (OSError, configparser.Error):
        return
    for role, (section, key) in _ROLES.items():
        if parser.has_section(section):
            value = _to_hex(parser.get(section, key, fallback=""))
            if value:
                base[role] = value


def _completer_derivees(base: dict[str, str]) -> dict[str, str]:
    palette = dict(base)
    # Couleurs dérivées : une règle unique, valable clair comme sombre.
    palette["border"] = _mix(base["surface"], base["text"], 0.12)
    palette["border_strong"] = _mix(base["surface"], base["text"], 0.18)
    palette["accent_hover"] = _mix(base["accent"], "#ffffff", 0.22)
    palette["chip_hover"] = _mix(base["chip"], base["text"], 0.08)
    return palette


def system_palette() -> dict[str, str]:
    """Palette courante du système, en ``#rrggbb``.

    Clés : surface, text, accent, negative, chip (rôles lus dans kdeglobals)
    plus border, border_strong, accent_hover, chip_hover (dérivées).
    Repli silencieux sur Breeze Light si kdeglobals est absent ou illisible.
    """
    base = dict(FALLBACK)
    _lire_roles(KDEGLOBALS, base)
    return _completer_derivees(base)


def panel_palette() -> dict[str, str]:
    """Palette du panneau Plasma (gère Breeze Twilight, Dark, Light et custom).

    Part de ``system_palette()`` (et conserve notamment ``accent`` de
    ``kdeglobals``) puis applique le fichier ``colors`` du thème Plasma défini
    dans ``plasmarc`` ([Theme] name=...), s'il est différent de ``default``.
    """
    base = {k: v for k, v in system_palette().items() if k in FALLBACK}
    if PLASMARC.is_file():
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(PLASMARC, encoding="utf-8")
        except (OSError, configparser.Error):
            parser = None
        if parser is not None:
            theme_name = (parser.get("Theme", "name", fallback="") or "").strip()
            if theme_name and theme_name != "default":
                for dossier in PLASMA_THEME_DIRS:
                    colors_path = dossier / theme_name / "colors"
                    if colors_path.is_file():
                        _lire_roles(colors_path, base)
                        break
    return _completer_derivees(base)
