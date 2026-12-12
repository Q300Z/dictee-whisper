"""Tests de l'installeur KDE (kglobalshortcutsrc / .desktop) et de l'UI Réglages."""

from __future__ import annotations

import subprocess
import types
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QSize
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea

from dictee_whisper import installer
from dictee_whisper.ui.settings import SettingsWindow


class FauxClient:
    class _Signal:
        def connect(self, _cb: object) -> None:
            pass

    connected = _Signal()

    def fetch_json(self, member: str, args: tuple = (), callback: object = None) -> None:  # noqa: ARG002
        pass

    def fetch_bool(self, member: str, args: tuple = (), callback: object = None) -> None:  # noqa: ARG002
        pass

    def call(self, member: str, args: tuple = ()) -> None:  # noqa: ARG002
        pass


def test_raccourci_personnalise_et_read_kde_shortcut(tmp_path: Path) -> None:
    src = tmp_path / "kglobalshortcutsrc"

    assert installer.CODE_RACCOURCI == 0x05000023

    # Défaut Ctrl+Alt : considéré comme défaut, pas personnalisé.
    src.write_text("[services][dictee-whisper-toggle.desktop]\n_launch=Ctrl+Alt,none,Dictée\n", encoding="utf-8")
    assert installer.read_kde_shortcut(src) == "Ctrl+Alt"
    assert not installer._raccourci_personnalise(src.read_text(encoding="utf-8"))  # noqa: SLF001

    # Ancien défaut Alt+Shift+Space : migré vers Ctrl+Alt.
    src.write_text("[services][dictee-whisper-toggle.desktop]\n_launch=Alt+Shift+Space,none,Dictée\n", encoding="utf-8")
    assert installer.read_kde_shortcut(src) == "Alt+Shift+Space"
    assert not installer._raccourci_personnalise(src.read_text(encoding="utf-8"))  # noqa: SLF001

    # Choix utilisateur personnalisé : préservé.
    src.write_text("[services][dictee-whisper-toggle.desktop]\n_launch=Meta+D,none,Dictée\n", encoding="utf-8")
    assert installer.read_kde_shortcut(src) == "Meta+D"
    assert installer._raccourci_personnalise(src.read_text(encoding="utf-8"))  # noqa: SLF001


def test_settings_sans_page_raccourcis_et_preserve_cfg() -> None:
    _app = QApplication.instance() or QApplication([])
    win = SettingsWindow(FauxClient())

    onglets = [win._sidebar.item(i).text() for i in range(win._sidebar.count())]  # noqa: SLF001
    assert onglets == ["Général", "Modèles"]
    assert win._sidebar.iconSize() == QSize(22, 22)  # noqa: SLF001
    assert win._btn_raccourcis_plasma.text() == "Configurer dans Plasma…"  # noqa: SLF001

    win._on_config(
        {
            "ptt_key": "KEY_LEFTALT+KEY_SPACE",
            "cancel_key": "KEY_F24",
            "shortcut_mode": "toggle",
            "model": "small",
        }
    )
    collecte = win._collecter()
    assert collecte["ptt_key"] == "KEY_LEFTALT+KEY_SPACE"
    assert collecte["cancel_key"] == "KEY_F24"
    assert collecte["shortcut_mode"] == "toggle"


def test_settings_page_general_sans_debordement_horizontal() -> None:
    _app = QApplication.instance() or QApplication([])
    win = SettingsWindow(FauxClient())
    win.resize(780, 620)
    win.show()
    QApplication.processEvents()

    page = win._stack.widget(0)  # noqa: SLF001
    assert isinstance(page, QScrollArea)
    contenu = page.widget()
    assert contenu is not None
    assert contenu.sizeHint().width() <= page.viewport().width()

    bouton_test = next(b for b in win.findChildren(QPushButton) if b.text() == "Tester")
    top_left = bouton_test.mapTo(page.viewport(), QPoint(0, 0))
    bottom_right = bouton_test.mapTo(page.viewport(), QPoint(bouton_test.width() - 1, bouton_test.height() - 1))
    assert page.viewport().rect().contains(top_left)
    assert page.viewport().rect().contains(bottom_right)
    win.close()


def test_installer_setup_systemd_dbus_coupling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service_dir = tmp_path / "systemd"
    apps_dir = tmp_path / "apps"
    dbus_dir = tmp_path / "dbus"
    icons_dir = tmp_path / "icons"
    monkeypatch.setattr(installer, "SERVICE_DIR", service_dir)
    monkeypatch.setattr(installer, "APPS_DIR", apps_dir)
    monkeypatch.setattr(installer, "DBUS_SERVICES_DIR", dbus_dir)
    monkeypatch.setattr(installer, "ICONS_DIR", icons_dir)
    monkeypatch.setattr(installer, "CONFIG_FILE", tmp_path / "dictee.conf")
    monkeypatch.setattr(installer, "_binaire", lambda nom: f"/usr/local/bin/{nom}")
    monkeypatch.setattr(installer, "_verifier_prerequis", lambda: None)
    monkeypatch.setattr(installer, "_enregistrer_raccourci_kde", lambda: None)

    appels: list[list[str]] = []

    def faux_run(cmd: list[str], **_kw: object) -> types.SimpleNamespace:
        appels.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", faux_run)
    assert installer.setup() == 0

    unit = (service_dir / "dictee-whisper.service").read_text(encoding="utf-8")
    assert "Type=dbus" in unit
    assert "BusName=org.dictee.Daemon" in unit

    dbus_svc = (dbus_dir / "org.dictee.Daemon.service").read_text(encoding="utf-8")
    assert "SystemdService=dictee-whisper.service" in dbus_svc
    assert any("restart" in cmd for cmd in appels)

    desktop = (apps_dir / installer.DESKTOP_ID).read_text(encoding="utf-8")
    assert "X-KDE-Shortcuts=Ctrl+Alt" in desktop
    assert "Actions=Cancel;" in desktop
    assert "[Desktop Action Cancel]" in desktop

    for size in (16, 22):
        for state in ("idle", "recording", "transcribing", "offline"):
            svg_path = icons_dir / f"{size}x{size}" / "status" / f"dictee-whisper-{state}-symbolic.svg"
            assert svg_path.is_file()
            assert "current-color-scheme" in svg_path.read_text(encoding="utf-8")


def test_nettoyer_cancel_key_conflit(tmp_path: Path) -> None:
    from dictee_whisper.config import Config

    conf = tmp_path / "dictee.conf"
    cfg = Config(conf)
    cfg.set("ptt_key", "KEY_LEFTCTRL+KEY_LEFTALT")
    cfg.set("cancel_key", "KEY_LEFTCTRL")
    cfg.save()

    installer._nettoyer_cancel_key_conflit(conf)  # noqa: SLF001
    assert Config(conf).get("cancel_key") == ""

    # Un cancel_key distinct (KEY_ESC) est préservé.
    cfg2 = Config(conf)
    cfg2.set("cancel_key", "KEY_ESC")
    cfg2.save()
    installer._nettoyer_cancel_key_conflit(conf)  # noqa: SLF001
    assert Config(conf).get("cancel_key") == "KEY_ESC"
