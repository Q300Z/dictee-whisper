"""Lecture du thème système : style et palette dérivés de kdeglobals."""

from pathlib import Path

import pytest

from dictee_whisper.ui import theme


def test_system_style(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kdeglobals = tmp_path / "kdeglobals"
    monkeypatch.setattr(theme, "KDEGLOBALS", kdeglobals)

    assert theme.system_style() is None  # fichier absent
    kdeglobals.write_text("[General]\nstyle=Union\n", encoding="utf-8")
    assert theme.system_style() == "Union"
    kdeglobals.write_text("[General]\nstyle=\n", encoding="utf-8")
    assert theme.system_style() is None  # clé vide → style par défaut du système


def test_palette_repli_sans_kdeglobals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(theme, "KDEGLOBALS", tmp_path / "absent")
    palette = theme.system_palette()
    assert palette["surface"].startswith("#")
    assert palette["accent"].startswith("#")


def test_panel_palette_breeze_twilight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kdeglobals = tmp_path / "kdeglobals"
    kdeglobals.write_text(
        "[Colors:Window]\nBackgroundNormal=239,240,241\nForegroundNormal=35,38,41\nDecorationFocus=61,174,233\n",
        encoding="utf-8",
    )
    plasmarc = tmp_path / "plasmarc"
    plasmarc.write_text("[Theme]\nname=breeze-dark\n", encoding="utf-8")

    theme_dir = tmp_path / "desktoptheme"
    dark_dir = theme_dir / "breeze-dark"
    dark_dir.mkdir(parents=True)
    (dark_dir / "colors").write_text(
        "[Colors:Window]\nBackgroundNormal=32,35,38\nForegroundNormal=252,252,252\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(theme, "KDEGLOBALS", kdeglobals)
    monkeypatch.setattr(theme, "PLASMARC", plasmarc)
    monkeypatch.setattr(theme, "PLASMA_THEME_DIRS", (theme_dir,))

    pal = theme.panel_palette()
    assert pal["text"] == "#fcfcfc"
    assert pal["surface"] == "#202326"
    assert pal["accent"] == "#3daee9"  # conservé depuis kdeglobals

    # Thème "default" -> retombe sur kdeglobals.
    plasmarc.write_text("[Theme]\nname=default\n", encoding="utf-8")
    pal_defaut = theme.panel_palette()
    assert pal_defaut["text"] == "#232629"
