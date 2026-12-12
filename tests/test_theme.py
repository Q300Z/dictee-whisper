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
