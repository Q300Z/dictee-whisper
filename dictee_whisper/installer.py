"""Installation sans sudo, sans dépôt : `dictee setup`.

Écrit les fichiers utilisateur (services systemd, activation D-Bus, fichier
desktop), enregistre le raccourci global KDE et démarre les services. Les
chemins des exécutables sont résolus depuis l'installation courante (pipx,
venv, pip --user), donc rien n'est lié à un répertoire de sources.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from dictee_whisper.config import CONFIG_FILE, xdg_config_home, xdg_data_home

log = logging.getLogger("dictee.setup")

SERVICE_DIR = xdg_config_home() / "systemd" / "user"
APPS_DIR = xdg_data_home() / "applications"
DBUS_SERVICES_DIR = xdg_data_home() / "dbus-1" / "services"
ICONS_DIR = xdg_data_home() / "icons" / "hicolor"
DESKTOP_ID = "dictee-whisper-toggle.desktop"

# Ctrl+Alt, encodage QKeySequence("Ctrl+Alt")[0].toCombined()
# (Qt.ControlModifier=0x04000000 | Qt.Key_Alt=0x01000023).
CODE_RACCOURCI = 83886115  # 0x05000023
RACCOURCI_DEFAUT = "Ctrl+Alt"
RACCOURCI_DEFAUT_PORTABLE = "Ctrl+Alt"  # forme PortableText écrite par KConfig6


def _binaire(nom: str) -> str:
    """Chemin absolu d'un script console installé (venv courant prioritaire, puis PATH)."""
    local = Path(sys.executable).parent / nom
    if local.exists():
        return str(local)
    trouve = shutil.which(nom)
    if trouve:
        return trouve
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
    # Le répertoire /dev/input est toujours traversable (0755) : c'est le
    # nœud /dev/input/event* qui demande l'ACL « input ». On teste donc un
    # nœud réel, pas le répertoire.
    noeuds = sorted(Path("/dev/input").glob("event*"))
    if not any(os.access(noeud, os.R_OK) for noeud in noeuds):
        log.warning(
            "/dev/input inaccessible en lecture : le raccourci clavier direct evdev "
            "(modes « maintenir » et « toggle ») sera inactif. "
            "Corrigez avec : sudo usermod -aG input $USER (puis reconnectez la session)."
        )
    try:
        import ctypes.util

        if ctypes.util.find_library("portaudio") is None:
            log.warning("PortAudio introuvable : installez-le (Debian/Ubuntu : libportaudio2 ; Arch : portaudio).")
    except Exception:  # noqa: BLE001 — simple sonde
        pass


def _extraire_action_kde(texte: str, action: str) -> str:
    """Extrait la séquence ``action`` de ``[services][dictee-whisper-toggle.desktop]``."""
    motif = re.compile(r"\[services\]\[" + re.escape(DESKTOP_ID) + r"\][^\n]*\n((?:[^\[\n][^\n]*\n?)+)")
    match = motif.search(texte)
    if not match:
        return ""
    for ligne in match.group(1).splitlines():
        cle, _, valeur = ligne.partition("=")
        if cle.strip() == action:
            sequence = valeur.split(",")[0].strip()
            return "" if sequence.lower() == "none" else sequence
    return ""


def _extraire_sequence_kde(texte: str) -> str:
    """Extrait la séquence ``_launch`` de ``[services][dictee-whisper-toggle.desktop]``."""
    return _extraire_action_kde(texte, "_launch")


def read_kde_shortcut(shortcut_src: Path | None = None) -> str:
    """Lit le raccourci global KDE actif pour dictee-whisper (vide si absent)."""
    chemin = shortcut_src or (xdg_config_home() / "kglobalshortcutsrc")
    if not chemin.is_file():
        return ""
    try:
        return _extraire_sequence_kde(chemin.read_text(encoding="utf-8"))
    except OSError:
        return ""


def _raccourci_personnalise(texte: str) -> bool:
    """True si kglobalshortcutsrc définit un raccourci utilisateur pour notre
    composant, différent des valeurs par défaut posées par l'installeur.

    Format KConfig6 : section ``[services][dictee-whisper-toggle.desktop]``
    avec la clé ``_launch=<séquence>,…``. Les valeurs déjà écrites par
    l'installeur (le défaut ``Ctrl+Alt``, ou l'ancien défaut
    ``Alt+Shift+Space`` / ``Alt+Shift+Espace``) sont réenregistrées — ainsi un
    choix utilisateur personnalisé est préservé.
    """
    sequence = _extraire_sequence_kde(texte)
    return sequence not in ("", RACCOURCI_DEFAUT, RACCOURCI_DEFAUT_PORTABLE, "Alt+Shift+Space", "Alt+Shift+Espace")


def _installer_icones() -> None:
    """Installe les icônes SVG symboliques du systray dans le thème hicolor."""
    from dictee_whisper.ui.icons import SIZES, STATES, icon_name, status_svg

    for size in SIZES:
        status_dir = ICONS_DIR / f"{size}x{size}" / "status"
        for state in STATES:
            _ecrire(status_dir / f"{icon_name(state)}.svg", status_svg(state, size))

    if shutil.which("gtk-update-icon-cache") and (ICONS_DIR / "index.theme").is_file():
        subprocess.run(  # noqa: S603
            ["gtk-update-icon-cache", "-f", "-t", str(ICONS_DIR)],
            capture_output=True,
            check=False,
        )


def _nettoyer_cancel_key_conflit(config_path: Path | None = None) -> None:
    """Efface ``cancel_key`` dans dictee.conf s'il chevauche ``ptt_key``."""
    chemin = config_path or CONFIG_FILE
    if not chemin.is_file():
        return
    from dictee_whisper.config import Config
    from dictee_whisper.daemon.ptt import keys_overlap_cancel

    cfg = Config(chemin)
    ptt_key = cfg.get("ptt_key")
    cancel_key = cfg.get("cancel_key")
    if ptt_key and cancel_key and keys_overlap_cancel(ptt_key, cancel_key):
        log.warning(
            "Conflit dans %s : cancel_key (%s) chevauche ptt_key (%s) — cancel_key réinitialisée.",
            chemin,
            cancel_key,
            ptt_key,
        )
        cfg.set("cancel_key", "")
        cfg.save()


def _enregistrer_raccourci_kde() -> None:
    """Enregistre la commande auprès de kglobalaccel (sans écraser un choix utilisateur)."""
    if not shutil.which("gdbus"):
        return
    shortcut_src = xdg_config_home() / "kglobalshortcutsrc"
    if shortcut_src.is_file():
        texte = shortcut_src.read_text(encoding="utf-8")
        launch_seq = _extraire_action_kde(texte, "_launch")
        cancel_seq = _extraire_action_kde(texte, "Cancel")
        if cancel_seq and launch_seq and cancel_seq == launch_seq:
            log.warning(
                "Conflit Plasma : « Annuler la dictée » utilise le même raccourci (%s) que « Dictée vocale ». "
                "Dissociez-le dans Configuration → Clavier → Raccourcis.",
                cancel_seq,
            )
        if _raccourci_personnalise(texte):
            log.info("Raccourci existant conservé (défini par l'utilisateur).")
            return
    if shutil.which("kbuildsycoca6"):  # régénère le cache des services (.desktop frais)
        subprocess.run(["kbuildsycoca6"], capture_output=True, check=False)  # noqa: S603
    action = f"['{DESKTOP_ID}','_launch','Dictée vocale (Whisper)','Dictée vocale (Whisper)']"
    gdbus = ["gdbus", "call", "--session", "--dest", "org.kde.kglobalaccel", "--object-path", "/kglobalaccel"]
    echecs = 0
    for methode, args in (
        ("org.kde.KGlobalAccel.doRegister", [action]),
        ("org.kde.KGlobalAccel.setShortcut", [action, f"[{CODE_RACCOURCI}]", "4"]),
        ("org.kde.KGlobalAccel.setForeignShortcut", [action, f"[{CODE_RACCOURCI}]"]),
    ):
        res = subprocess.run([*gdbus, "--method", methode, *args], capture_output=True, text=True, check=False)  # noqa: S603
        if res.returncode != 0:
            echecs += 1
            log.warning("kglobalaccel %s a échoué (%s)", methode, res.stderr.strip() or f"code {res.returncode}")
    if echecs == 0:
        log.info("Raccourci par défaut : %s (modifiable dans Configuration → Raccourcis).", RACCOURCI_DEFAUT)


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
Type=dbus
BusName=org.dictee.Daemon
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
SystemdService=dictee-whisper.service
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
X-KDE-Shortcuts={RACCOURCI_DEFAUT_PORTABLE}
Actions=Cancel;

[Desktop Action Cancel]
Name=Annuler la dictée
Icon=dialog-cancel
Exec={dictee_cli} cancel
""",
    )

    _nettoyer_cancel_key_conflit()
    _installer_icones()
    _enregistrer_raccourci_kde()

    try:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)  # noqa: S603
        # Nettoyer une éventuelle ancienne instance lancée hors systemd via activation D-Bus.
        subprocess.run(  # noqa: S603
            ["systemctl", "--user", "stop", "dbus-*org.dictee.Daemon*.service"],
            capture_output=True,
            check=False,
        )
        subprocess.run(  # noqa: S603
            ["systemctl", "--user", "enable", "dictee-whisper.service", "dictee-whisper-tray.service"],
            check=True,
        )
        subprocess.run(  # noqa: S603
            ["systemctl", "--user", "restart", "dictee-whisper.service", "dictee-whisper-tray.service"],
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        log.warning("systemd --user indisponible : démarrez le démon manuellement (%s).", whisperd)
        return 1

    log.info("Installé. Icône de zone visible (rouge = enregistrement).")
    log.info("Configuration : %s", CONFIG_FILE)
    return 0
