# dictee-whisper

Dictée vocale locale pour **KDE Plasma 6 (Wayland)** : un raccourci clavier — ou un
clic sur l'icône de la zone de notification — lance l'écoute du micro ; le texte est
transcrit par [faster-whisper](https://github.com/SYSTRAN/faster-whisper) sur votre
machine, puis collé dans le champ actif.

[![CI](https://github.com/Q300Z/dictee-whisper/actions/workflows/ci.yml/badge.svg)](https://github.com/Q300Z/dictee-whisper/actions/workflows/ci.yml)
[![Licence : GPL-3.0-or-later](https://img.shields.io/badge/licence-GPL--3.0--or--later-blue.svg)](LICENSE)

> **Aucune donnée ne quitte votre ordinateur** : la transcription utilise des modèles
> Whisper exécutés localement. L'interface suit le thème système (style et couleurs
> lus dans `kdeglobals`) — zéro CSS, zéro QML, widgets Qt natifs.

## Fonctionnalités

- **Dictée instantanée** : appui sur le raccourci → l'enregistrement démarre →
  nouvelle pression (ou relâchement, selon le mode) → transcription et collage dans
  le champ actif.
- **Raccourcis Plasma natifs (deux modes automatiques)** : configurés dans
  *Configuration du système → Clavier → Raccourcis → « Dictée vocale (Whisper) »*
  (accessible depuis *Réglages → Général → Configurer dans Plasma…*), avec
  actions **Basculer la dictée** (`dictee toggle`) et **Annuler la dictée**
  (`dictee cancel`). `Ctrl+Alt` par défaut :
  - *Appui court (toggle)* : un appui démarre, un second appui arrête et transcrit ;
  - *Appui maintenu (push-to-talk)* : maintenir la touche pendant la dictée, le
    relâchement arrête et transcrit.
- **Mode avancé `evdev`** ([docs/configuration.md](docs/configuration.md)) :
  écoute directe au niveau clavier configurable dans `dictee.conf` (`ptt_key`,
  `shortcut_mode = hold | toggle`, `cancel_key`), utile notamment pour le
  push-to-talk (*Maintenir la touche*).
- **Icône de zone** : rouge pendant l'enregistrement, bleue pendant la
  transcription, grise au repos ; clic pour basculer la dictée.
- **Overlay d'enregistrement** : fenêtre layer-shell au thème système, multi-écrans,
  avec une forme d'onde pilotée par les niveaux vocaux réels — sans jamais voler le
  focus clavier.
- **Historique** : chaque transcription est archivée (SQLite) avec son audio ;
  recherche plein texte, tri, copie, lecture, export `.txt` / `.wav` / `.zip`,
  suppression. Partage unifié (bouton « Partager ») : audio, transcription ou
  les deux, vers un appareil KDE Connect, un appareil Bluetooth, le client
  mail ou un fichier.
- **Réglages** : langue, modèle Whisper (téléchargement depuis l'interface),
  microphone, durée maximale, collage automatique, son d'alerte, notifications,
  accès direct aux raccourcis Plasma.
- **Interface D-Bus** : le démon expose `org.dictee.Daemon` sur le bus de session ;
  tout programme peut piloter la dictée (`toggle`, `start`, `stop`, `getState`, …).

## Architecture

```tree
dictee-whisper/
├── dictee_whisper/
│   ├── cli.py              # client « dictee » : toggle, status… via D-Bus
│   ├── config.py           # configuration INI (~/.config/dictee-whisper/)
│   ├── installer.py        # « dictee setup » : services systemd, D-Bus, desktop
│   ├── daemon/
│   │   ├── main.py         # démon D-Bus org.dictee.Daemon (QObject + @Slot)
│   │   ├── recorder.py     # capture micro + niveaux vocaux (sounddevice)
│   │   ├── ptt.py          # listener clavier evdev (modes hold / toggle)
│   │   ├── paste.py        # collage uinput + rétablissement du presse-papiers
│   │   ├── history.py      # historique SQLite + exports
│   │   └── models.py       # téléchargement des modèles faster-whisper
│   └── ui/
│       ├── app.py          # icône de zone (system tray) + client D-Bus
│       ├── overlay.py      # overlay d'enregistrement (layer-shell, Plasma 6)
│       ├── history.py      # fenêtre Historique
│       ├── settings.py     # fenêtre Réglages
│       └── theme.py        # lecture du thème système (kdeglobals)
├── tests/                  # suite pytest (offscreen, sans matériel)
├── docs/                   # architecture, configuration, API D-Bus
└── .github/workflows/      # CI (lint + tests) et release GitHub
```

Trois processus indépendants, communicant par D-Bus :

1. **démon** (`dictee-whisperd`) — service systemd utilisateur ; enregistre,
   transcrit, colle, archive ; se relance à la demande via l'activation D-Bus ;
2. **icône de zone** (`dictee-ui`) — tray et fenêtres Historique/Réglages ;
3. **overlay** — fenêtre layer-shell créée par le démon pendant l'enregistrement.

Détails complets dans [docs/architecture.md](docs/architecture.md).

## Prérequis

- KDE Plasma 6 en session Wayland (le overlay utilise le protocole layer-shell) ;
- Python ≥ 3.12 ;
- PortAudio : `libportaudio2` (Debian/Ubuntu) ou `portaudio` (Arch) ;
- Groupes optionnels : `input` (raccourci evdev) et `uinput` (collage automatique) :

```bash
sudo usermod -aG input,uinput $USER   # puis reconnectez la session
```

Les modèles Whisper sont téléchargés à la première utilisation dans le cache
huggingface standard (`~/.cache/huggingface/hub`) ; le modèle `small` (~460 Mo)
convient à la plupart des machines.

## Installation

### Depuis une release (recommandé)

Avec [pipx](https://pipx.pypa.io/) (déjà présent sur Arch : `pacman -S pipx`) :

```bash
pipx install "https://github.com/Q300Z/dictee-whisper/releases/latest/download/dictee_whisper-<version>-py3-none-any.whl"
dictee setup
```

Ou avec le script d'installation, qui gère PortAudio, uv et Python 3.12 même sur
une distribution dont le Python système est trop ancien (par exemple Debian 12) :

```bash
curl -fsSL https://raw.githubusercontent.com/Q300Z/dictee-whisper/main/install.sh | bash
```

Les deux méthodes installent pour l'utilisateur courant, **sans sudo** (hors
PortAudio et groupes), et activent :

- les services systemd utilisateur `dictee-whisper` (démon) et
  `dictee-whisper-tray` (icône de zone) ;
- l'activation D-Bus `org.dictee.Daemon` (le démon démarre aussi à la demande) ;
- le raccourci global KDE par défaut (`Ctrl+Alt`, modifiable dans
  Configuration → Raccourcis → « Dictée vocale (Whisper) »).

### Depuis les sources (développement)

```bash
git clone https://github.com/Q300Z/dictee-whisper.git
cd dictee-whisper
uv sync --all-groups
./install.sh          # installe depuis le checkout et configure la session
```

Voir [CONTRIBUTING.md](CONTRIBUTING.md) pour l'environnement de développement.

## Utilisation

| Action | Comment |
|---|---|
| Démarrer / arrêter la dictée | Raccourci clavier, ou clic sur l'icône de zone |
| Annuler l'enregistrement | Raccourci « Annuler » ou `dictee cancel` |
| Configurer | Menu de l'icône → Réglages |
| Consulter l'historique | Menu de l'icône → Historique |
| État courant | `dictee status` |

Commandes du démon via D-Bus : `dictee toggle`, `start`, `stop`, `cancel`,
`status` — utilisables dans des scripts ou des raccourcis personnalisés.
Pour réanalyser d'anciens enregistrements avec la segmentation précise :
`dictee migrate` (ou `dictee migrate --force`).

## Configuration

Fichier : `~/.config/dictee-whisper/dictee.conf` (INI, modifiable à chaud depuis
les Réglages). Principales clés : `model`, `lang`, `microphone`, `max_seconds`,
`conservation_jours`, `ptt_key`, `shortcut_mode`, `auto_paste`, `paste_key`. Détail complet dans
[docs/configuration.md](docs/configuration.md).

## Développement

```bash
uv sync --all-groups        # environnement de développement (ruff, pytest)
uv run ruff check .         # lint
uv run ruff format .        # mise en forme
uv run pytest -q            # tests (QT_QPA_PLATFORM=offscreen, sans matériel)
```

- **Branches** : `main` (référence, déclenche lint + tests + release) et `dev`
  (intégration, lint + tests seulement).
- **CI** : GitHub Actions — [.github/workflows/ci.yml](.github/workflows/ci.yml)
  (lint + tests sur chaque push/PR vers `main` et `dev`) et
  [.github/workflows/release.yml](.github/workflows/release.yml) (sur `main` :
  lint, tests, puis construction et publication de la release GitHub).
- **Releases** : poussez une modification de version dans `pyproject.toml` sur
  `main` ; la CI construit la roue et la sdist et crée la release GitHub
  `v<version>` si elle n'existe pas encore.

## Documentation

- [docs/architecture.md](docs/architecture.md) — composants, API D-Bus, flux de données ;
- [docs/configuration.md](docs/configuration.md) — toutes les clés de configuration ;
- [CONTRIBUTING.md](CONTRIBUTING.md) — contribuer au projet ;
- [CHANGELOG.md](CHANGELOG.md) — historique des versions.

## Licence

GPL-3.0-or-later — voir [LICENSE](LICENSE).