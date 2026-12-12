# Architecture

## Vue d'ensemble

dictee-whisper est composé de trois processus Python indépendants qui
communiquent par D-Bus sur le bus de session :

```text
┌────────────────────┐   D-Bus    ┌─────────────────────┐
│ dictee-ui (tray)   │◄──────────►│ démon (whisperd)     │
│ Historique,        │            │ enregistre, transcrit,│
│ Réglages           │            │ colle, archive        │
└────────────────────┘            └─────────┬───────────┘
                                            │ layer-shell
                                   ┌────────▼───────────┐
                                   │ overlay d'enreg.   │
                                   │ (waveform, thème)  │
                                   └────────────────────┘
```

1. **Démon** (`dictee_whisper/daemon/main.py`, script `dictee-whisperd`) :
   service systemd utilisateur. Capture l'audio (sounddevice), transcrit avec
   faster-whisper, colle le texte via uinput, archive dans l'historique SQLite
   et gère l'overlay. Exporte l'interface `org.dictee.Daemon`
   (chemin `/org/dictee/Daemon`).
2. **Icône de zone** (`dictee_whisper/ui/app.py`, script `dictee-ui`) : service
   systemd utilisateur. Tray Qt, fenêtres Historique et Réglages ; se reconnecte
   automatiquement si le démon redémarre.
3. **Overlay** (`dictee_whisper/ui/overlay.py`) : fenêtre layer-shell créée par
   le démon pendant l'enregistrement — multi-écrans, sans vol de focus, shape
   d'onde pilotée par les niveaux vocaux réels, thème lu dans `kdeglobals`.

Le démon est aussi activable à la demande par D-Bus
(`~/.local/share/dbus-1/services/org.dictee.Daemon.service`) : si un appel
arrive alors que le démon est arrêté (raccourci clavier, ping du tray), le
gestionnaire du bus le relance.

## Flux de dictée

1. Déclenchement : raccourci evdev (mode *maintenir* ou *toggle*), clic sur
   l'icône, ou appel D-Bus `toggle` ;
2. `Recorder` capture le micro (16 kHz, mono) et calcule les niveaux vocaux
   (RMS) transmis à l'overlay ;
3. À l'arrêt, l'audio est transcrit par faster-whisper (modèle et langue
   configurables) ; un son d'alerte signale début et fin ;
4. Le texte est copié dans le presse-papiers puis collé dans le champ actif
   (uinput, touche `paste_key`, presse-papiers d'origine rétabli) ;
5. L'entrée (texte, chemin audio, durée, modèle) est ajoutée à l'historique.

## API D-Bus

Interface `org.dictee.Daemon`. Les méthodes dont le résultat est « JSON »
retournent une chaîne `s` sérialisée (voir CONTRIBUTING, points D-Bus).

| Méthode | Signature | Description |
|---|---|---|
| `toggle` | `()` | Bascule l'enregistrement (démarrer ou arrêter + transcrire) |
| `start` | `()` | Démarre l'enregistrement |
| `stop` | `()` | Arrête l'enregistrement et transcrit |
| `cancel` | `()` | Annule l'enregistrement en cours |
| `getState` | `() → s` | `idle`, `recording`, `transcribing`… |
| `getLevels` | `() → s` | Niveaux vocaux courants (JSON) |
| `getModel` | `() → s` | Modèle Whisper en cours |
| `getEntryCount` | `() → q` | Nombre d'entrées d'historique |
| `getHistory` | `(query, limit, order) → s` | Entrées d'historique (JSON) |
| `deleteEntry` | `(id) → b` | Supprime une entrée |
| `getConfig` | `() → s` | Configuration courante (JSON) |
| `applyConfig` | `(payload) → b` | Applique une configuration (JSON) à chaud |
| `reloadConfig` | `()` | Recharge le fichier INI |
| `getModels` | `() → s` | Modèles disponibles/installés (JSON) |
| `downloadModel` | `(name)` | Télécharge un modèle |
| `listMicrophones` | `() → s` | Micros disponibles (JSON) |
| `shutdown` | `()` | Arrête proprement le démon |

Exemple :

```bash
dbus-send --session --dest=org.dictee.Daemon /org/dictee/Daemon \
  org.dictee.Daemon.toggle
```

## Raccourci clavier (evdev)

Le démon écoute les touches directement au niveau `/dev/input/event*`
(librairie evdev), ce qui contourne les raccourcis globaux de Plasma :

- mode **hold** : appui → `start`, relâchement → `stop` ;
- mode **toggle** : chaque appui → `toggle` (le relâchement et la répétition
  automatique, `value == 2`, sont ignorés) ;
- touche unique (`KEY_F13`…`KEY_F20`) choisie dans Réglages → Raccourcis ;
- l'utilisateur doit appartenir au groupe `input`.

L'alternative kglobalaccel reste disponible : la commande `dictee toggle`
(enregistrée par `dictee setup` dans Configuration → Raccourcis).

## Stockage des données

| Contenu | Emplacement |
|---|---|
| Configuration | `~/.config/dictee-whisper/dictee.conf` |
| Historique (SQLite) | `~/.local/share/dictee-whisper/history.db` |
| Audio des transcriptions | `~/.local/share/dictee-whisper/recordings/` |
| Modèles Whisper | `~/.cache/huggingface/hub/` (cache huggingface standard) |

Tout respecte les variables `XDG_CONFIG_HOME`, `XDG_DATA_HOME` et
`XDG_RUNTIME_DIR`.

## Intégration Plasma

- **Thème** : style et palette lus dans `~/.config/kdeglobals` ; l'overlay et
  les fenêtres suivent le système (aucune couleur codée en dur, aucun CSS). La
  clé `theme` de la configuration est réservée (voir
  [docs/configuration.md](configuration.md)).
- **Tray** : icône système (StatusNotifier) — rouge en enregistrement, bleue
  en transcription, grise au repos ;
- **Overlay** : surface layer-shell KDE (`org.kde.layershell`, fournie par le
  paquet `layer-shell-qt`) positionnée par le démon ;
- **Collage** : émulation clavier via `/dev/uinput` (groupe `uinput`), qui
  fonctionne quel que soit le champ actif, sans vol de focus.