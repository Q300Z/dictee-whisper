"""Presse-papiers Wayland + clavier virtuel uinput (extraction de dictee.py).

Ce module est importable sur toute plateforme (Windows/Android compris) : les
facettes Linux-spécifiques (fcntl, /dev/uinput, wl-paste/wl-copy, pw-play) sont
détectées à l'usage et lèvent une erreur explicite si indisponibles, afin que
l'import de ``daemon.main`` ou de ``ui.settings`` ne casse jamais.
"""

from __future__ import annotations

import logging
import os
import struct
import subprocess
import time
from pathlib import Path

try:  # fcntl + /dev/uinput : noyau Linux uniquement
    import fcntl

    UINPUT_DISPO = True
except ImportError:  # pragma: no cover — Windows/macOS/Android
    fcntl = None  # type: ignore[assignment]
    UINPUT_DISPO = False

log = logging.getLogger("dictee.paste")

# --- Constantes uinput (identiques à l'ancien dictee.py) ---
EV_SYN, EV_KEY, SYN_REPORT = 0x00, 0x01, 0x00
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_DEV_SETUP = 0x405C5503
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502

CODES_TOUCHES = {
    "ctrl": 29,
    "shift": 42,
    "alt": 56,
    "insert": 110,
    "v": 47,
}


class ClavierVirtuel:
    """Périphérique clavier minimal créé via uinput (Linux uniquement)."""

    def __init__(self) -> None:
        if not UINPUT_DISPO or fcntl is None:
            msg = "Clavier virtuel uinput indisponible sur cette plateforme (Linux requis)."
            raise RuntimeError(msg)
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        for code in set(CODES_TOUCHES.values()):
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
        setup = struct.pack("HHHH80sI", 0x06, 0x1234, 0x5678, 1, b"dictee-whisper", 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        time.sleep(0.5)

    def _evenement(self, type_: int, code: int, valeur: int) -> None:
        os.write(self.fd, struct.pack("llHHi", 0, 0, type_, code, valeur))

    def combinaison(self, touches: str) -> None:
        codes = [CODES_TOUCHES[t.strip()] for t in touches.split("+")]
        for code in codes:
            self._evenement(EV_KEY, code, 1)
            self._evenement(EV_SYN, SYN_REPORT, 0)
            time.sleep(0.01)
        for code in reversed(codes):
            self._evenement(EV_KEY, code, 0)
            self._evenement(EV_SYN, SYN_REPORT, 0)
            time.sleep(0.01)

    def fermer(self) -> None:
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        finally:
            os.close(self.fd)


def lire_presse_papiers() -> bytes | None:
    try:
        types = subprocess.run(["wl-paste", "--list-types"], capture_output=True, text=True, timeout=2).stdout
        if "text/plain" not in types:
            return None
        return subprocess.run(
            ["wl-paste", "--no-newline", "--type", "text/plain"], capture_output=True, timeout=2
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return None


def ecrire_presse_papiers(donnees: bytes, primaire: bool = False) -> None:
    cmd = ["wl-copy", "--type", "text/plain;charset=utf-8"]
    if primaire:
        cmd.append("--primary")
    try:
        subprocess.run(cmd, input=donnees, timeout=3, check=True)  # noqa: S603
    except subprocess.SubprocessError as exc:
        # CalledProcessError et TimeoutExpired ne sont PAS des OSError : on les
        # normalise pour que tous les appelants n'aient qu'un « except OSError »
        # (cf. garde de _on_transcribed côté démon).
        msg = f"wl-copy a échoué : {exc}"
        raise OSError(msg) from exc


def coller(texte: str, *, touche: str = "shift+insert", restaurer: bool = True, espace_final: bool = True) -> None:
    """Copie le texte puis simule la touche de collage via uinput."""
    if espace_final and not texte.endswith((" ", "\n")):
        texte += " "
    ancien = lire_presse_papiers() if restaurer else None
    donnees = texte.encode("utf-8")
    ecrire_presse_papiers(donnees)
    ecrire_presse_papiers(donnees, primaire=True)
    time.sleep(0.15)
    clavier = ClavierVirtuel()
    try:
        clavier.combinaison(touche)
    finally:
        clavier.fermer()
    if ancien is not None:
        time.sleep(0.5)
        ecrire_presse_papiers(ancien)


def jouer_son(nom: str) -> None:
    fichier = Path("/usr/share/sounds/freedesktop/stereo") / f"{nom}.oga"
    if fichier.exists():
        try:
            subprocess.Popen(["pw-play", str(fichier)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            log.debug("pw-play indisponible : son de fin non joué")  # jamais bloquant
