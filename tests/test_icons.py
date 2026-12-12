"""Tests des icônes du systray conformes aux KDE HIG (Monochrome / Status)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest
from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from dictee_whisper.ui import icons


def _rendre_image(state: str, size: int, palette: dict[str, str] | None = None) -> QImage:
    pal = palette or {"text": "#232629", "negative": "#da4453", "accent": "#3daee9"}
    svg_bytes = icons._svg_pour_rendu(state, size, pal)  # noqa: SLF001
    renderer = QSvgRenderer(QByteArray(svg_bytes))
    assert renderer.isValid()
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    renderer.render(painter)
    painter.end()
    return img


@pytest.mark.parametrize("state", icons.STATES)
@pytest.mark.parametrize("size", icons.SIZES)
def test_status_svg_valide_et_classes_kde(state: str, size: int) -> None:
    svg = icons.status_svg(state, size)
    root = ET.fromstring(svg)
    assert root.attrib["viewBox"] == f"0 0 {size} {size}"
    assert 'id="current-color-scheme"' in svg
    assert ".ColorScheme-Text" in svg
    if state in ("recording", "offline"):
        assert "ColorScheme-NegativeText" in svg
    if state == "transcribing":
        assert "ColorScheme-Highlight" in svg


@pytest.mark.parametrize("state", icons.STATES)
@pytest.mark.parametrize("size", icons.SIZES)
def test_marges_hig_strictes(state: str, size: int) -> None:
    marge = 3 if size == 22 else 2
    img = _rendre_image(state, size)
    pixels_actifs = 0
    for y in range(size):
        for x in range(size):
            alpha = qAlpha(img, x, y)
            dans_marge = x < marge or x >= size - marge or y < marge or y >= size - marge
            if dans_marge:
                assert alpha == 0, f"Marge violée ({x},{y}) pour {state}@{size}px (alpha={alpha})"
            elif alpha > 0:
                pixels_actifs += 1
    assert pixels_actifs > 0


def qAlpha(img: QImage, x: int, y: int) -> int:
    return QColor.fromRgba(img.pixel(x, y)).alpha()


def test_silhouettes_distinctes_pour_accessibilite() -> None:
    masques: dict[str, set[tuple[int, int]]] = {}
    for state in icons.STATES:
        img = _rendre_image(state, 22)
        masques[state] = {(x, y) for y in range(22) for x in range(22) if qAlpha(img, x, y) > 0}
    assert len({frozenset(m) for m in masques.values()}) == len(icons.STATES)


def test_render_status_icon_tailles_et_palette_clair_sombre() -> None:
    icone = icons.render_status_icon("idle")
    assert icone.actualSize(QSize(16, 16)) == QSize(16, 16)
    assert icone.actualSize(QSize(22, 22)) == QSize(22, 22)

    clair = _rendre_image("idle", 22, {"text": "#232629", "negative": "#da4453", "accent": "#3daee9"})
    sombre = _rendre_image("idle", 22, {"text": "#eff0f1", "negative": "#da4453", "accent": "#3daee9"})

    c_clair = QColor.fromRgba(clair.pixel(11, 8))
    c_sombre = QColor.fromRgba(sombre.pixel(11, 8))
    assert c_clair.alpha() == 255
    assert c_sombre.alpha() == 255
    assert c_clair.name() == "#232629"
    assert c_sombre.name() == "#eff0f1"


def test_tray_icon_pixmap_sni_tailles_nettes() -> None:
    icone = icons.tray_icon("idle")
    assert not icone.isNull()
    assert icone.name() == ""  # force l'envoi IconPixmap (pas IconName) sur SNI
    for taille in (16, 22, 32, 44):
        pix = icone.pixmap(QSize(taille, taille))
        assert pix.width() == taille
        assert pix.height() == taille
