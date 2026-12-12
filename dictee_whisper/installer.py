"""Installation sans sudo, sans dépôt : `dictee setup`.

Écrit les fichiers utilisateur (services systemd, activation D-Bus, fichier
desktop), enregistre le raccourci global KDE et démarre les services. Les
chemins des exécutables sont résolus depuis l'installation courante (pipx,
venv, pip --user), donc rien n'est lié à un répertoire de sources.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("dictee.setup")

SERVICE_DIR = Path.home() / ".config" / "systemd" / "user"
APPS_DIR = Path.home() / ".local" / "share" / "applications"
DBUS_SERVICES_DIR = Path.home() / ".local" / "share" / "dbus-1" / "services"
DESKTOP_ID = "dictee-whisper-toggle.desktop"


def _binaire(nom: str) -> str:
    """Chemin absolu d'un script console installé (pipx, venv ou pip)."""
    trouve = shutil.which(nom)
    if trouve:
        return trouve
    local = Path(sys.executable).parent / nom
    if local.exists():
        return str(local)
    msg = f"Commande « {nom} » introuvable — l'installation de dictee-whisper est-elle complète ?"
    raise SystemExit(msg)


def _ecrire(chemin: Path, contenu: str) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_text(contenu, encoding="utf-8")
    log.info("Écrit %s", chemin)


def _verifier_prerequis() -> None:
    """Avertissements non bloquants sur les permissions système optionnelles."""
    if not os.access("/dev/uinput", os.W_OK):
        log.warning(
            "/dev/uinput non accessible en écriture : le collage automatique peut échouer. "
            "Corrigez avec : sudo usermod -aG uinput $USER (puis reconnectez la session)."
        )
    if not os.access("/dev/input", os.R_OK | os.X_OK):
        log.warning(
            "/dev/input non lisible : le raccourci « maintenir la touche » (evdev) sera inactif. "
            "Corrigez avec : sudo usermod -aG input $USER (puis reconnectez la session)."
        )
    try:
        import ctypes.util

        if ctypes.util.find_library("portaudio") is None:
            log.warning("PortAudio introuvable : installez-le (Debian/Ubuntu : libportaudio2 ; Arch : portaudio).")
    except Exception:  # noqa: BLE001 — simple sonde
        pass


def _enregistrer_raccourci_kde() -> None:
    """Enregistre la commande auprès de kglobalaccel (sans écraser un choix utilisateur)."""
    if not shutil.which("gdbus"):
        return
    shortcut_src = Path.home() / ".config" / "kglobalshortcutsrc"
    if shortcut_src.is_file() and f"[services]{DESKTOP_ID}" in shortcut_src.read_text(encoding="utf-8"):
        log.info("Raccourci existant conservé (défini par l'utilisateur).")
        return
    subprocess.run(["kbuildsycoca6"], capture_output=True, check=False)  # noqa: S603
    action = f"['{DESKTOP_ID}','_launch','Dictée vocale (Whisper)','Dictée vocale (Whisper)']"
    gdbus = ["gdbus", "call", "--session", "--dest", "org.kde.kglobalaccel", "--object-path", "/kglobalaccel"]
    code_qt = 0x01000023  # Alt seul (défaut, modifiable dans Configuration → Raccourcis)
    for methode, args in (
        ("org.kde.KGlobalAccel.doRegister", [action]),
        ("org.kde.KGlobalAccel.setShortcut", [action, f"[{code_qt}]", "4"]),
        ("org.kde.KGlobalAccel.setForeignShortcut", [action, f"[{code_qt}]"]),
    ):
        subprocess.run([*gdbus, "--method", methode, *args], capture_output=True, check=False)  # noqa: S603
    log.info("Raccourci par défaut : Alt (modifiable dans Configuration → Raccourcis).")


def setup() -> int:
    """Installe les services utilisateur et démarre la dictée."""
    whisperd = _binaire("dictee-whisperd")
    dictee_ui = _binaire("dictee-ui")
    dictee_cli = _binaire("dictee")

    _verifier_prerequis()

    _ecrire(
        SERVICE_DIR / "dictee-whisper.service",
        f"""[Unit]
Description=Dictée vocale Whisper (démon D-Bus)
PartOf=graphical-session.target
After=graphical-session.target pipewire.service

[Service]
ExecStart={whisperd}
Restart=on-failure
RestartSec=5
Nice=5

[Install]
WantedBy=graphical-session.target
""",
    )
    _ecrire(
        SERVICE_DIR / "dictee-whisper-tray.service",
        f"""[Unit]
Description=Dictée vocale Whisper (icône de zone)
PartOf=graphical-session.target
After=graphical-session.target dictee-whisper.service

[Service]
ExecStart={dictee_ui}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=graphical-session.target
""",
    )

    # Activation D-Bus (doc KDE « D-Bus autostart services ») : si le démon n'est pas
    # sur le bus quand un appel arrive (raccourci, ping du tray), le gestionnaire du
    # bus le lance à la demande. Filet de sécurité du service systemd.
    _ecrire(
        DBUS_SERVICES_DIR / "org.dictee.Daemon.service",
        f"""[D-BUS Service]
Name=org.dictee.Daemon
Exec={whisperd}
""",
    )

    _ecrire(
        APPS_DIR / DESKTOP_ID,
        f"""[Desktop Entry]
Type=Application
Name=Dictée vocale (Whisper)
Comment=Démarrer / arrêter la dictée dans le champ texte actif
Icon=audio-input-microphone
Exec={dictee_cli} toggle
NoDisplay=true
StartupNotify=false
X-KDE-GlobalAccel-CommandShortcut=true
""",
    )

    _enregistrer_raccourci_kde()

    try:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)  # noqa: S603
        subprocess.run(  # noqa: S603
            ["systemctl", "--user", "enable", "--now", "dictee-whisper.service", "dictee-whisper-tray.service"],
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        log.warning("systemd --user indisponible : démarrez le démon manuellement (%s).", whisperd)
        return 1

    log.info("Installé. Icône de zone visible (rouge = enregistrement).")
    log.info("Configuration : %s", Path.home() / ".config" / "dictee-whisper" / "dictee.conf")
    return 0
