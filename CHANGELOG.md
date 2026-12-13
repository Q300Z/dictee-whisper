# Changelog

Toutes les modifications notables de ce projet sont documentées dans ce fichier.
Le format suit [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) et le
projet adhère au [versionnement sémantique](https://semver.org/lang/fr/).

## [0.11.1] - 2026-12-14

### Corrigé

- Interface de zone : plus de core dump en boucle au lancement sous Plasma.
  `QT_PLUGIN_PATH` n'expose désormais que les catégories `styles/` et
  `platformthemes/` du système (liens symboliques dans
  `~/.local/share/dictee-whisper/qt-plugins/`) ; les plugins plateformes
  viennent exclusivement du wheel PySide6. Auparavant, les plugins
  plateformes du système (ABI Qt distincte) échouaient contre `libQt6Core`
  embarqué — undefined symbol `Qt_6_PRIVATE_API` → abort.

## [0.11.0] - 2026-12-13

### Ajouté

- Partage unifié d'enregistrements : destinations (KDE Connect, Bluetooth,
  mail, fichier) et contenu (audio, texte, les deux), avec détection
  externalisée des outils disponibles ;
- Scroll infini dans la fenêtre Historique (chargement par pages OFFSET,
  enchaînement automatique si le contenu ne remplit pas la fenêtre) ;
- Rétention configurable `conservation_jours` (Réglages → Général ; 0 =
  illimité) : purge en masse au démarrage du démon, fichiers audio compris ;
- Tests de régression des angles morts : audit statique des signatures
  `@Slot` du démon (134 tests au total), client D-Bus (chemin de repli
  `fetch_json`/`fetch_bool`), logique pure des modèles.

### Modifié

- Historique : pagination LIMIT/OFFSET et COUNT(*) poussés en SQL — plus
  aucune matérialisation de l'historique complet en mémoire ;
- Portabilité : gardes fcntl/uinput, dégradation propre de l'overlay hors
  KDE Wayland, erreurs subprocess normalisées, evdev en extra Linux ;
  décision actée : rester sur Linux (PORTABILITE.md mis en attente) ;
- CI : actions GitHub épinglées par SHA, Dependabot ajouté.

### Corrigé

- Historique : suppression de la ligne BDD avant le fichier audio (ordre
  inversé — un échec de suppression fichier laissait une entrée fantôme) ;
- Démon : annulation pendant la transcription réellement coopérative ;
- D-Bus : signature `@Slot` de `getHistory` alignée sur ses 4 paramètres
  (« no slot matched » côté client) ; plus d'exposition `QObject*` sur le
  callback interne `_on_worker_destroyed` (« Pointers are not supported »
  à chaque introspection) ;
- Client D-Bus : une réponse inexploitable transmet le repli au callback
  (None/False) au lieu de l'avaler — les gardes appelantes (scroll infini)
  ne restent plus bloquées ;
- UI : le timer d'enchaînement du scroll infini est rattaché à la fenêtre
  (annulé si elle est détruite avant le tir).

## [0.10.0] - 2026-12-13

### Ajouté

- Raccourci hybride « Ctrl+Alt » (nouveau défaut) : détection automatique
  toggle / maintien (push-to-talk) par le listener evdev du démon, indépendamment
  des raccourcis globaux de Plasma ;
- Moteur de transcription haute précision pour les longs enregistrements
  (nouveau module `transcriber`) ;
- Migration de l'historique : ré-analyse des entrées existantes (colonnes
  `segments` et `analysis_version`) ;
- Barre de niveaux audio dans la fenêtre Historique ;
- Icônes de zone conformes au KDE HIG (Monochrome/Status), avec support Plasma ;
- Couplage systemd/D-Bus : `dictee setup` arrête proprement les instances
  lancées hors systemd qui retenaient le nom D-Bus `org.dictee.Daemon`.

### Modifié

- Layout de la page Réglages ;
- Le bouton × de l'overlay reste actif pendant la transcription (collision
  annulation/bascule résolue).

### Corrigé

- Démon : le listener PTT evdev plantait au démarrage (evdev 2.0.0 : pas de
  `DeviceInfo.name`) ; callbacks non sûrs inter-threads remplacés par des signaux
  Qt ; hotplug des périphériques (ENODEV) et fuites de descripteurs gérés ;
- Installeur KDE : garde KConfig6 du raccourci global (un choix utilisateur est
  préservé, les défauts cassés réenregistrés), `kbuildsycoca6` gardé par
  `which`, diagnostic porté sur les nœuds `/dev/input/event*` ;
- `install.sh` : création du venv uv manquante à l'installation, garde
  `BASH_SOURCE` sous `curl | bash` ;
- Presse-papiers : le texte est copié après le collage, au lieu d'être effacé
  par la restauration du presse-papiers précédent ;
- Modèles Whisper : dépôt « turbo » valide et barre de progression via
  `tqdm_class` (`callback_on_new_file` n'existe pas dans huggingface_hub 2.x) ;
- `reloadConfig` recharge désormais `_max_seconds`.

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

[0.11.1]: https://github.com/Q300Z/dictee-whisper/releases/tag/v0.11.1
[0.11.0]: https://github.com/Q300Z/dictee-whisper/releases/tag/v0.11.0
[0.10.0]: https://github.com/Q300Z/dictee-whisper/releases/tag/v0.10.0
[0.9.0]: https://github.com/Q300Z/dictee-whisper/releases/tag/v0.9.0