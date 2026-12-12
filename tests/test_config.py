"""Configuration INI : valeurs par défaut, lecture, cycle écriture/relecture."""

from pathlib import Path

from dictee_whisper.config import DEFAULTS, Config


def test_defauts_raccourcis() -> None:
    assert DEFAULTS["shortcut_mode"] == "hold"  # rétrocompat PTT d'origine
    assert DEFAULTS["ptt_key"] == ""


def test_cycle_ecriture_lecture(tmp_path: Path) -> None:
    chemin = tmp_path / "dictee.conf"
    cfg = Config(chemin)
    cfg.set("model", "medium")
    cfg.set("shortcut_mode", "toggle")
    cfg.save()

    relu = Config(chemin)
    assert relu.get("model") == "medium"
    assert relu.get("shortcut_mode") == "toggle"


def test_lecture_repli(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "inexistant.conf")
    assert cfg.get("cle_inconnue") == ""
    assert cfg.get_bool("notify_when") is False  # « not_focused » n'est pas booléen vrai
    assert cfg.get_int("max_seconds") == 300
