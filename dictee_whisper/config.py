"""Chemins XDG et configuration de dictee-whisper.

Configuration : ~/.config/dictee-whisper/dictee.conf (INI, style KConfig).
Données       : ~/.local/share/dictee-whisper/{history.db,recordings/}
Cache         : ~/.cache/dictee-whisper/ (modèles si HF_HOME non défini)
Runtime       : $XDG_RUNTIME_DIR/dictee-whisper/
"""

from __future__ import annotations

import configparser
import os
import tempfile
from pathlib import Path

APP_NAME = "dictee-whisper"
APP_ID = "org.dictee.DicteeWhisper"

DBUS_SERVICE = "org.dictee.Daemon"
DBUS_OBJECT = "/org/dictee/Daemon"
DBUS_INTERFACE = "org.dictee.Daemon"


def xdg_config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))


def xdg_data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))


def xdg_runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR", tempfile.gettempdir()))


CONFIG_DIR = xdg_config_home() / APP_NAME
CONFIG_FILE = CONFIG_DIR / "dictee.conf"
DATA_DIR = xdg_data_home() / APP_NAME
HISTORY_DB = DATA_DIR / "history.db"
RECORDINGS_DIR = DATA_DIR / "recordings"
RUNTIME_DIR = xdg_runtime_dir() / APP_NAME
SOCKET_FILE = RUNTIME_DIR / "client.sock"  # conservé pour compatibilité


def ensure_dirs() -> None:
    # Les modèles faster-whisper sont téléchargés dans le cache huggingface_hub
    # standard (~/.cache/huggingface/hub) — voir daemon/models.py.
    for d in (CONFIG_DIR, DATA_DIR, RECORDINGS_DIR, RUNTIME_DIR):
        d.mkdir(parents=True, exist_ok=True)


# Valeurs par défaut (alignées sur l'ancien dictee.env).
DEFAULTS: dict[str, str] = {
    "model": "small",
    "lang": "fr",
    "compute_type": "int8",
    "threads": "0",
    "paste_key": "shift+insert",
    "restore_clipboard": "1",
    "trailing_space": "1",
    "max_seconds": "300",
    "prompt": "",
    # Refonte v0.2
    "auto_paste": "1",
    "copy_to_clipboard": "1",
    "alert_sound": "1",
    "notify_when": "not_focused",  # always | never | not_focused
    "theme": "system",  # system | light | dark
    "microphone": "",  # vide = détection automatique
    "ptt_key": "",  # ex. "KEY_F13" ou "KEY_LEFTALT+KEY_SPACE" ; vide = désactivé
    "cancel_key": "",  # ex. "KEY_ESC" ; vide = désactivé
    "shortcut_mode": "hold",  # hold (maintenir, PTT) | toggle (appuyer / ré-appuyer)
    "tray_icon": "1",
    "conservation_jours": "0",  # rétention historique au démarrage du démon ; 0 = illimité
}


class Config:
    """Configuration lisible/inscriptible (fichier INI simple)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or CONFIG_FILE
        self._parser = configparser.ConfigParser(default_section="main", interpolation=None)
        self._parser["main"] = dict(DEFAULTS)
        if self.path.exists():
            self._parser.read(self.path, encoding="utf-8")
            if self._parser.has_section("General"):
                for key, value in self._parser.items("General"):
                    self._parser["main"][key] = value
                self._parser.remove_section("General")

    # -- Lecture ---------------------------------------------------------- #
    def get(self, key: str, fallback: str | None = None) -> str:
        return self._parser.get("main", key, fallback=DEFAULTS.get(key, fallback or ""))

    def get_bool(self, key: str) -> bool:
        return self.get(key).strip().lower() in {"1", "true", "yes", "on"}

    def get_int(self, key: str) -> int:
        try:
            return int(self.get(key))
        except ValueError:
            return int(DEFAULTS.get(key, "0"))

    # -- Écriture --------------------------------------------------------- #
    def set(self, key: str, value: str) -> None:
        self._parser.set("main", key, str(value))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self.path.parent,
                delete=False,
                prefix=".dictee.conf.",
            ) as fh:
                tmp_path = Path(fh.name)
                self._parser.write(fh)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise

    def as_dict(self) -> dict[str, str]:
        return dict(self._parser["main"])
