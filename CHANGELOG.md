# Changelog

Toutes les modifications notables de ce projet sont documentées dans ce fichier.
Le format suit [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) et le
projet adhère au [versionnement sémantique](https://semver.org/lang/fr/).

## [0.9.0] - 2026-12-12

Première version préparée pour le déploiement public.

### Ajouté

- Emballage Python complet (PEP 621, setuptools) : métadonnées, classifiers,
  scripts console `dictee`, `dictee-whisperd`, `dictee-ui` ; licence
  GPL-3.0-or-later ;
- commande `dictee setup` : installation pour l'utilisateur courant sans sudo ni
  dépôt — services systemd utilisateur, activation D-Bus `org.dictee.Daemon`,
  fichier desktop et raccourci global KDE ;
- script d'installation `install.sh` multi-distributions : détecte apt (famille
  Debian), pacman (famille Arch), dnf et zypper ; s'appuie sur uv, qui fournit
  CPython 3.12 même si le Python du système est trop ancien ;
- intégration continue GitHub Actions : lint (ruff) + tests (pytest) sur chaque
  push/PR vers `main` et `dev` ; sur `main`, lint + tests + construction de la
  roue et de la sdist + création d'une release GitHub ;
- suite de tests pytest (configuration, historique SQLite, sémantique des modes
  de raccourci, thème système) exécutée sans matériel en mode offscreen ;
- documentation : README, CONTRIBUTING, docs/architecture.md,
  docs/configuration.md.

### Modifié

- Réglages → Raccourcis unifiés : mode « toggle » (appuyer une fois pour
  démarrer, ré-appuyer pour arrêter et transcrire) ou « maintenir » (push-to-talk),
  touche F13–F20, écoutée via evdev côté démon — indépendant des raccourcis
  globaux de Plasma ; nouvelle clé de configuration `shortcut_mode` ;
- `_start_ptt()` du démon est devenu la source unique de création du listener
  clavier, avec reprise à chaud via `reloadConfig`.

## [0.8.2] - 2026-12-12

### Ajouté

- Modes d'activation du raccourci clavier : « toggle » et « maintenir » ;
  logique evdev testable sans matériel (`_handle_event`).

### Modifié

- Page Réglages → Raccourcis restructurée en un groupe unique (mode + touche).

## [0.8.1] - 2026-12-12

### Ajouté

- Historique : panneau de détail extensible inline, tri par date (asc/desc),
  export .txt / .wav / .zip, partage d'un enregistrement via KDE Connect.

## [0.8.0] - 2026-12-12

### Ajouté

- Fenêtre Historique : archivage SQLite des transcriptions avec leur audio,
  recherche plein texte, copie, lecture, suppression ;
- Fenêtre Réglages : général, raccourcis, modèles Whisper avec téléchargement
  depuis l'interface.

## [0.7.0] - 2026-12-12

### Ajouté

- Services systemd utilisateur pour le démon et l'icône de zone, avec
  reconnexion automatique.

### Corrigé

- Niveaux vocaux transmissibles en D-Bus : passage par JSON (les `QDBusArgument`
  composés ne sont pas décodables en PySide6).

## [0.6.0] - 2026-12-12

### Ajouté

- Overlay au thème système (style et palette lus dans `kdeglobals`) ;
- forme d'onde pilotée par les niveaux vocaux réels.

## [0.5.0] - 2026-12-12

### Ajouté

- Overlay d'enregistrement layer-shell : multi-écrans, sans vol de focus
  clavier.

## [0.2.0] - 2026-12

### Ajouté

- Refactorisation en package Python (`dictee_whisper`) avec scripts console ;
  démon D-Bus `org.dictee.Daemon`, icône de zone, transcription faster-whisper
  locale, collage uinput, presse-papiers rétabli après collage.

> Les versions antérieures (mono-fichier `dictee.py`) sont archivées hors
> dépôt public.

[0.9.0]: https://github.com/Q300Z/dictee-whisper/releases/tag/v0.9.0