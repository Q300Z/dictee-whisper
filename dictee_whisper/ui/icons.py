"""Icônes du systray conformes aux KDE HIG (Monochrome, Status, Emblem, Action).

Fournit :
- des SVG autonomes 16×16 (marges 2 px) et 22×22 (marges 3 px) avec traits
  nets 1 px alignés sur la grille et bloc ``#current-color-scheme`` pour la
  recoloration dynamique par Plasma (StatusNotifierItem / KIconLoader) ;
- un rendu Qt multi-tailles / multi-DPR (1× et 2×) en repli quand le thème
  d'icônes système ne résout pas encore les icônes ``hicolor`` ;
- l'icône de fenêtre colorée (``audio-input-microphone``) distincte de l'icône
  monochrome du systray, conformément aux KDE HIG.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from dictee_whisper.ui import theme

STATES: tuple[str, ...] = ("idle", "recording", "transcribing", "offline")
SIZES: tuple[int, ...] = (16, 22)

_SVG_HEADER = (
    '<svg version="1.1" viewBox="0 0 {size} {size}" xmlns="http://www.w3.org/2000/svg">\n'
    '    <style type="text/css" id="current-color-scheme">\n'
    "        .ColorScheme-Text {{\n"
    "            color:{text};\n"
    "        }}\n"
    "        .ColorScheme-NegativeText {{\n"
    "            color:{negative};\n"
    "        }}\n"
    "        .ColorScheme-Highlight {{\n"
    "            color:{highlight};\n"
    "        }}\n"
    "    </style>\n"
)

_DEFAULT_SCHEME = {
    "text": "#232629",
    "negative": "#da4453",
    "highlight": "#3daee9",
}

# Géométries 22×22 : contenu strictement dans [3, 19] × [3, 19] (marges 3 px).
_MIC_22_CENTERED = (
    '<rect x="8" y="3" width="6" height="11" rx="3" ry="3"/>'
    '<path d="M 6 9 L 6 11 C 6 13.419003 7.717696 15.43717 10 15.900391 '
    "L 10 18 L 8 18 L 8 19 L 14 19 L 14 18 L 12 18 L 12 15.900391 "
    "C 14.282304 15.43717 16 13.419003 16 11 L 16 9 L 15 9 L 15 11 "
    'C 15 13.209139 13.209139 15 11 15 C 8.790861 15 7 13.209139 7 11 L 7 9 Z"/>'
)

_MIC_22_LEFT = (
    '<rect x="5" y="3" width="6" height="11" rx="3" ry="3"/>'
    '<path d="M 3 9 L 3 11 C 3 13.419003 4.717696 15.43717 7 15.900391 '
    "L 7 18 L 5 18 L 5 19 L 11 19 L 11 18 L 9 18 L 9 15.900391 "
    "C 11.282304 15.43717 13 13.419003 13 11 L 13 9 L 12 9 L 12 11 "
    'C 12 13.209139 10.209139 15 8 15 C 5.790861 15 4 13.209139 4 11 L 4 9 Z"/>'
)

_WAVES_22 = (
    '<path d="M 14.279297 3.828125 L 13.828125 4.720703 L 14.275391 4.947266 '
    "C 15.386546 5.508185 16.341793 6.385247 16.994141 7.445312 "
    "C 17.646489 8.505378 18 9.755292 18 11 C 18 12.244708 17.646489 13.494622 16.994141 14.554688 "
    "C 16.341793 15.614753 15.386546 16.491815 14.275391 17.052734 L 13.828125 17.279297 "
    "L 14.279297 18.171875 L 14.724609 17.947266 "
    "C 16.003957 17.301441 17.094611 16.298649 17.845703 15.078125 "
    "C 18.596795 13.857601 19 12.433115 19 11 C 19 9.566885 18.596795 8.142399 17.845703 6.921875 "
    'C 17.094611 5.701351 16.003957 4.698559 14.724609 4.052734 Z"/>'
    '<path d="M 13.21875 6.550781 L 12.78125 7.449219 '
    "C 13.440254 7.770483 14.011826 8.284546 14.400391 8.90625 "
    "C 14.788955 9.527954 15 10.266858 15 11 C 15 11.733142 14.788955 12.472047 14.400391 13.09375 "
    "C 14.011826 13.715453 13.440254 14.229517 12.78125 14.550781 L 13.21875 15.449219 "
    "C 14.049342 15.044305 14.75831 14.406626 15.248047 13.623047 "
    "C 15.737784 12.839468 16 11.924034 16 11 C 16 10.075966 15.737784 9.160532 15.248047 8.376953 "
    'C 14.75831 7.593374 14.049342 6.955695 13.21875 6.550781 Z"/>'
)

# Géométries 16×16 : contenu strictement dans [2, 14] × [2, 14] (marges 2 px).
_MIC_16_CENTERED = (
    '<rect x="6" y="2" width="4" height="8" rx="2" ry="2"/>'
    '<path d="M 4 7 L 4 8 C 4 9.8638 5.27477 11.4299 7 11.87398 '
    "L 7 13 L 6 13 L 6 14 L 10 14 L 10 13 L 9 13 L 9 11.87398 "
    "C 10.72523 11.4299 12 9.8638 12 8 L 12 7 L 11 7 L 11 8 "
    'C 11 9.656854 9.656854 11 8 11 C 6.343146 11 5 9.656854 5 8 L 5 7 Z"/>'
)

_MIC_16_LEFT = (
    '<rect x="4" y="2" width="4" height="8" rx="2" ry="2"/>'
    '<path d="M 2 7 L 2 8 C 2 9.8638 3.27477 11.4299 5 11.87398 '
    "L 5 13 L 4 13 L 4 14 L 8 14 L 8 13 L 7 13 L 7 11.87398 "
    "C 8.72523 11.4299 10 9.8638 10 8 L 10 7 L 9 7 L 9 8 "
    'C 9 9.656854 7.656854 11 6 11 C 4.343146 11 3 9.656854 3 8 L 3 7 Z"/>'
)

_WAVES_16 = (
    '<path fill="none" stroke="currentColor" stroke-width="1" stroke-linecap="butt" '
    'd="M 10.2 5.53 A 3 3 0 0 1 10.2 10.47"/>'
    '<path fill="none" stroke="currentColor" stroke-width="1" stroke-linecap="butt" '
    'd="M 11.2 4.16 A 5 5 0 0 1 11.2 11.84"/>'
)


def _normaliser_etat(state: str) -> str:
    return state if state in STATES else "idle"


def icon_name(state: str) -> str:
    """Nom freedesktop de l'icône de statut (avec suffixe ``-symbolic``)."""
    return f"dictee-whisper-{_normaliser_etat(state)}-symbolic"


def status_svg(state: str, size: int = 22) -> str:
    """Retourne le SVG conforme KDE HIG (taille 16 ou 22) pour ``state``."""
    if size not in SIZES:
        msg = f"Taille SVG non prise en charge : {size} (attendu : {SIZES})"
        raise ValueError(msg)
    etat = _normaliser_etat(state)
    header = _SVG_HEADER.format(size=size, **_DEFAULT_SCHEME)

    if size == 22:
        if etat == "idle":
            body = f'    <g class="ColorScheme-Text" fill="currentColor">{_MIC_22_CENTERED}</g>\n'
        elif etat == "recording":
            body = (
                f'    <g class="ColorScheme-Text" fill="currentColor">{_MIC_22_LEFT}</g>\n'
                '    <circle cx="16" cy="6" r="3" class="ColorScheme-NegativeText" fill="currentColor"/>\n'
            )
        elif etat == "transcribing":
            body = (
                f'    <g class="ColorScheme-Text" fill="currentColor">{_MIC_22_LEFT}</g>\n'
                f'    <g class="ColorScheme-Highlight" fill="currentColor">{_WAVES_22}</g>\n'
            )
        else:  # offline
            body = (
                f'    <g class="ColorScheme-Text" fill="currentColor" opacity="0.45">{_MIC_22_CENTERED}</g>\n'
                '    <path class="ColorScheme-NegativeText" fill="currentColor" '
                'd="M 3.707 3 L 3 3.707 L 18.293 19 L 19 18.293 Z"/>\n'
            )
    else:  # 16
        if etat == "idle":
            body = f'    <g class="ColorScheme-Text" fill="currentColor">{_MIC_16_CENTERED}</g>\n'
        elif etat == "recording":
            body = (
                f'    <g class="ColorScheme-Text" fill="currentColor">{_MIC_16_LEFT}</g>\n'
                '    <circle cx="12" cy="4" r="2" class="ColorScheme-NegativeText" fill="currentColor"/>\n'
            )
        elif etat == "transcribing":
            body = (
                f'    <g class="ColorScheme-Text" fill="currentColor">{_MIC_16_LEFT}</g>\n'
                f'    <g class="ColorScheme-Highlight" stroke="currentColor">{_WAVES_16}</g>\n'
            )
        else:  # offline
            body = (
                f'    <g class="ColorScheme-Text" fill="currentColor" opacity="0.45">{_MIC_16_CENTERED}</g>\n'
                '    <path class="ColorScheme-NegativeText" fill="currentColor" '
                'd="M 2.707 2 L 2 2.707 L 13.293 14 L 14 13.293 Z"/>\n'
            )

    return header + body + "</svg>\n"


def _svg_pour_rendu(state: str, size: int, palette: dict[str, str]) -> bytes:
    """Résout ``currentColor`` et ``.ColorScheme-*`` pour ``QSvgRenderer`` (SVG Tiny 1.2)."""
    svg = status_svg(state, size)
    couleurs = {
        "ColorScheme-Text": palette.get("text", _DEFAULT_SCHEME["text"]),
        "ColorScheme-NegativeText": palette.get("negative", _DEFAULT_SCHEME["negative"]),
        "ColorScheme-Highlight": palette.get("accent", _DEFAULT_SCHEME["highlight"]),
    }

    def _remplacer(match: re.Match[str]) -> str:
        balise = match.group(0)
        classe = match.group(1)
        couleur = couleurs.get(classe, couleurs["ColorScheme-Text"])
        return balise.replace("currentColor", couleur)

    # Remplace currentColor dans chaque balise ouvrante portant class="ColorScheme-*".
    svg_resolu = re.sub(
        r'<[^>]*class="(ColorScheme-(?:Text|NegativeText|Highlight))"[^>]*>',
        _remplacer,
        svg,
    )
    # Les sous-éléments (ex. _WAVES_16) héritent du groupe ; on résout les
    # éventuels currentColor restants sur les enfants directs du groupe Highlight.
    svg_resolu = svg_resolu.replace('stroke="currentColor"', f'stroke="{couleurs["ColorScheme-Highlight"]}"')
    svg_resolu = svg_resolu.replace("currentColor", couleurs["ColorScheme-Text"])
    return svg_resolu.encode("utf-8")


def render_status_icon(state: str, palette: dict[str, str] | None = None) -> QIcon:
    """Rasterise l'icône SVG en 16, 22, 32 et 44 px (dpr 1.0 pour SNI IconPixmap)."""
    pal = palette or theme.system_palette()
    icone = QIcon()
    for base_size in SIZES:
        renderer = QSvgRenderer(QByteArray(_svg_pour_rendu(state, base_size, pal)))
        for scale in (1, 2):
            px_size = base_size * scale
            pix = QPixmap(px_size, px_size)
            pix.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pix)
            renderer.render(painter)
            painter.end()
            icone.addPixmap(pix)
    return icone


def tray_icon(state: str) -> QIcon:
    """Retourne l'icône du systray rendue avec la palette du panneau Plasma."""
    return render_status_icon(state, palette=theme.panel_palette())


def monochrome_icon(name: str, fallback: str = "") -> QIcon:
    """Retourne une icône monochrome du thème système avec repli optionnel."""
    icone = QIcon.fromTheme(name)
    if not icone.isNull():
        return icone
    if fallback:
        return QIcon.fromTheme(fallback)
    return QIcon()


def window_icon() -> QIcon:
    """Icône monochrome pour les fenêtres de l'application."""
    icone = monochrome_icon("audio-input-microphone-symbolic", "audio-input-microphone")
    if not icone.isNull():
        return icone
    return render_status_icon("idle")
