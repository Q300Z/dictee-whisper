#!/usr/bin/env bash
# Installateur unique, sans sudo pour l'application elle-même, compatible
# toute la famille Debian (apt) et toute la famille Arch (pacman) — et les
# autres gestionnaires de paquets courants :
#
#   1. installe PortAudio (dépendance audio de sounddevice) via le gestionnaire ;
#   2. s'appuie sur uv, qui fournit son propre CPython 3.12 si le système n'en
#      a pas (utile par exemple sur Debian 12, dont Python 3.11 est trop ancien) ;
#   3. installe dictee-whisper : depuis ce checkout s'il existe, sinon depuis la
#      dernière release GitHub (roue) ;
#   4. exécute « dictee setup » : services systemd utilisateur, activation D-Bus,
#      fichier desktop et raccourci global KDE.
#
# Usage :
#   ./install.sh                          # depuis un checkout
#   curl -fsSL <url>/install.sh | bash    # sans checkout : release GitHub
set -euo pipefail

REPO="Q300Z/dictee-whisper"
VENV_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/dictee-whisper/venv"

# --- 1. Gestionnaire de paquets + PortAudio ---------------------------------
if command -v pacman >/dev/null 2>&1; then
    PKG=pacman
elif command -v apt-get >/dev/null 2>&1; then
    PKG=apt
elif command -v dnf >/dev/null 2>&1; then
    PKG=dnf
elif command -v zypper >/dev/null 2>&1; then
    PKG=zypper
else
    PKG=
fi

if grep -q libportaudio <(ldconfig -p 2>/dev/null); then
    echo "✔ PortAudio déjà présent."
elif [[ -n "$PKG" ]]; then
    echo "ℹ Installation de PortAudio (sudo requis, une seule fois)…"
    case "$PKG" in
        pacman) sudo pacman -S --needed portaudio ;;
        apt) sudo apt-get update && sudo apt-get install -y libportaudio2 ;;
        dnf) sudo dnf install -y portaudio ;;
        zypper) sudo zypper install -y libportaudio2 ;;
    esac
else
    echo "✖ Gestionnaire de paquets inconnu et PortAudio absent." >&2
    echo "  Installez PortAudio manuellement puis relancez ce script." >&2
    exit 1
fi

# --- 1bis. Bibliothèques Qt Multimedia (lecture audio dans l'historique) ------
# PySide6 embarque FFmpeg, mais libQt6Multimedia exige VA-API et PulseAudio.
if grep -q libva-drm <(ldconfig -p 2>/dev/null) && grep -q libpulse <(ldconfig -p 2>/dev/null); then
    echo "✔ Qt Multimedia (VA-API, PulseAudio) déjà présent."
elif [[ -n "$PKG" ]]; then
    echo "ℹ Installation des bibliothèques Qt Multimedia…"
    case "$PKG" in
        pacman) sudo pacman -S --needed libva libpulse ;;
        apt) sudo apt-get install -y libva2 libva-drm2 libpulse0 ;;
        dnf) sudo dnf install -y libva pulseaudio-libs ;;
        zypper) sudo zypper install -y libva2 libpulse0 ;;
    esac
else
    echo "✖ Gestionnaire de paquets inconnu et bibliothèques Qt Multimedia absentes." >&2
    echo "  Installez-les manuellement (VA-API + PulseAudio) puis relancez ce script." >&2
    exit 1
fi

# --- 2. uv (fournit Python 3.12 si nécessaire) -------------------------------
if command -v uv >/dev/null 2>&1; then
    UV=uv
elif [[ -x "$HOME/.local/bin/uv" ]]; then
    UV="$HOME/.local/bin/uv"
else
    echo "ℹ Installation de uv (outil d'environnement Python)…"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    UV="$HOME/.local/bin/uv"
fi

# --- 3. Environnement virtuel + installation du paquet ------------------------
# BASH_SOURCE est vide quand le script est pipé dans bash (curl | bash) : pas
# de checkout local dans ce cas — installation depuis la release GitHub.
if [[ -n "${BASH_SOURCE[0]:-}" ]]; then
    CHECKOUT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
else
    CHECKOUT_DIR=""
fi

# Première installation : le venv n'existe pas encore, uv le crée (il télécharge
# son propre CPython 3.12 si le système n'en a pas — cf. requires-python).
if [[ ! -x "$VENV_DIR/bin/python" ]]; then
    echo "ℹ Création de l'environnement virtuel Python…"
    "$UV" venv --python 3.12 "$VENV_DIR"
fi

if [[ -n "$CHECKOUT_DIR" && -f "$CHECKOUT_DIR/pyproject.toml" ]]; then
    echo "ℹ Installation depuis le checkout local…"
    "$UV" pip install --python "$VENV_DIR/bin/python" --reinstall-package dictee-whisper --no-progress "$CHECKOUT_DIR"
else
    echo "ℹ Installation depuis la dernière release GitHub…"
    JSON=$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest")
    ROUE=$(python3 -c 'import json,sys; d=json.load(sys.stdin); print(next(a["browser_download_url"] for a in d["assets"] if a["name"].endswith(".whl")))' <<<"$JSON")
    "$UV" pip install --python "$VENV_DIR/bin/python" --no-progress "$ROUE"
fi

# --- 4. Configuration utilisateur --------------------------------------------
"$VENV_DIR/bin/dictee" setup

echo
echo "✔ Installé. Icône de zone visible (rouge = enregistrement)."
echo "  Raccourci : voir Configuration → Raccourcis → « Dictée vocale (Whisper) »."
echo "  Journal   : journalctl --user -u dictee-whisper -u dictee-whisper-tray -f"
echo "  Config    : $HOME/.config/dictee-whisper/dictee.conf"