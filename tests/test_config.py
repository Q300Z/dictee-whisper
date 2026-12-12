"""Configuration INI : valeurs par défaut, lecture, cycle écriture/relecture."""

from pathlib import Path

from dictee_whisper.config import DEFAULTS, Config


def test_defauts_raccourcis() -> None:
    assert DEFAULTS["shortcut_mode"] == "hold"  # rétrocompat PTT d'origine
    assert DEFAULTS["ptt_key"] == ""
    assert DEFAULTS["cancel_key"] == ""


def test_cycle_ecriture_lecture(tmp_path: Path) -> None:
    chemin = tmp_path / "sous_dossier" / "dictee.conf"
    cfg = Config(chemin)
    cfg.set("model", "medium")
    cfg.set("shortcut_mode", "toggle")
    cfg.set("prompt", "TVA 20% incluse")
    cfg.save()

    relu = Config(chemin)
    assert relu.get("model") == "medium"
    assert relu.get("shortcut_mode") == "toggle"
    assert relu.get("prompt") == "TVA 20% incluse"


def test_compat_section_general(tmp_path: Path) -> None:
    chemin = tmp_path / "dictee.conf"
    chemin.write_text("[General]\nptt_key = KEY_F13\nshortcut_mode = toggle\n", encoding="utf-8")
    cfg = Config(chemin)
    assert cfg.get("ptt_key") == "KEY_F13"
    assert cfg.get("shortcut_mode") == "toggle"
    cfg.save()
    assert "[General]" not in chemin.read_text(encoding="utf-8")


def test_lecture_repli(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "inexistant.conf")
    assert cfg.get("cle_inconnue") == ""
    assert cfg.get_bool("notify_when") is False  # « not_focused » n'est pas booléen vrai
    assert cfg.get_int("max_seconds") == 300
