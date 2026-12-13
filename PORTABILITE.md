# Audit de portabilité — Android / Windows

> **Statut (2026-12-13) : MIS EN ATTENTE — décision utilisateur : le projet reste
> sur Linux.** Les étapes 1–3 (gardes `paste.py`, dégradation propre de l'overlay,
> détection des outils externalisée) sont déjà faites et **profitent aussi à
> Linux** (gestion d'erreurs plus robuste) ; elles restent en place. Les étapes
> 4–6 (mode autonome sans D-Bus, PTT Windows, packaging Android) sont annulées
> pour l'instant. Ce document est conservé comme référence si la question se
> reposait un jour.

Date : 2026-12-13 — périmètre : branche `dev`, après `d1e910e` (partage unifié).

## Contexte décisionnaire (source : docs KDE, /tmp/opencode/kde-docs/)

Le pipeline officiel KDE de packaging Android/Windows (Craft blueprints, Docker
`android-qt611`, templates CI GitLab, apksigner/fdroidpublisher/buildpublisher,
appstream→fastlane) est **réservé aux applications C++/Qt compilées via CMake**.
Aucun blueprint Python n'existe dans craft-blueprints-kde ; le support Android de
Qt for Python (PySide6) existe (annoncé par Qt depuis 6.5) mais **hors pipeline
KDE**. Conclusion : la route réaliste pour dictee-whisper est de **garder du
Python portable** avec des abstractions plateforme minimales, en acceptant une
exécution dégradée (Windows d'abord, Android par désactivation des fonctions
intrinsèquement Linux).

## 1. Inventaire des dépendances plateforme

### Imports durs ou optionnels (par fichier)

| Fichier | Dépendance | Dur/optionnel | Comportement hors Linux |
|---|---|---|---|
| `daemon/paste.py` | `fcntl`, `/dev/uinput` | **gardé** (depuis ce commit) | import OK ; `ClavierVirtuel()` lève `RuntimeError` explicite |
| `daemon/paste.py` | `wl-paste`/`wl-copy`, `pw-play` | détecté à l'usage | no-op / erreur explicite selon fonction |
| `daemon/ptt.py` | `evdev` | **déjà gardé** (`EVDEV_DISPO`) | import OK ; PTT indisponible, erreur à l'activation |
| `daemon/recorder.py` | `sounddevice` (PortAudio) | dur (top-level) | import OK sous Windows (WASAPI/MME) ; **impossible sous Android** |
| `daemon/transcriber.py` | `faster_whisper` | lazy (L141) | importe seulement à la 1re transcription ; portable mais lourd |
| `daemon/main.py` | `PySide6.QtDBus` | dur (top-level) | QtDBus existe sur Windows (sans bus) ; **absent sur Android** |
| `cli.py` | `PySide6.QtDBus` | dur (top-level) | idem |
| `ui/app.py` | `QSystemTrayIcon` | dur | **fonctionne** sur Windows (zone de notification) |
| `ui/overlay.py` | `org.kde.layershell` (QML) | à l'usage | import PySide6 OK ; échec au runtime hors KDE |
| `ui/partage.py` | `kdeconnect-cli`, `bluetoothctl`, `blueman-sendto`, `xdg-email` | détecté à l'usage | entrées désactivées + message d'aide si absent |
| `config.py` | chemins XDG via `expanduser` | — | `%APPDATA%`/`HOME` : fonctionne partout, mais conventions diffèrent |

### API système

- **D-Bus** (`org.dictee.Daemon`, bus de session) : cœur du démon — intrinsèquement Linux (et théoriquement FreeBSD, pas Windows/Android).
- **systemd** (unités, `systemctl --user`) : Linux uniquement ; sur Windows → planificateur de tâches ou démarrage manuel.
- **evdev / KGlobalAccel** : Linux uniquement ; le PTT matériel n'a pas d'équivalent mobile.
- **uinput** : Linux uniquement (déjà gardé).
- **KWin layer-shell** (`org.kde.layershell`) : KDE uniquement — overlay à désactiver hors KDE.
- **Tray Plasma** : `QSystemTrayIcon` standard → OK Windows ; sur Android, pas de zone de notification persistante gérable par Qt Widgets.
- **Sous-processus/outils** : `xdg-email` (Linux), `kdeconnect-cli`, `bluetoothctl`, `blueman-sendto` — tous déjà en détection à l'usage.

## 2. Cartographie des points d'entrée

| Point d'entrée | Nature | Portable ? |
|---|---|---|
| `dictee_whisper/cli.py` | client D-Bus (raccourcis kglobalaccel) | **Non** — intrinsèquement lié au démon D-Bus |
| `dictee_whisper/daemon/main.py` | démon D-Bus + PTT + transcription | **Non en l'état** — mais la transcription elle-même est portable (faster-whisper) |
| `dictee_whisper/installer.py` | setup + unités systemd | **Non** — Linux uniquement |
| `dictee_whisper/ui/app.py` | tray + fenêtres | **Partiel** — fenêtres Historique/Réglages portables (Qt Widgets), tray OK Windows, overlay non |
| `dictee_whisper/ui/overlay.py` + `overlay.qml` | overlay layer-shell | **Non** — KDE uniquement |
| `dictee_whisper/ui/history.py`, `partage.py`, `settings.py` | widgets Qt | **Oui** (outils de partage à abstraire) |

## 3. Recommandations d'abstraction minimales

Principe : **aucune réécriture, pas de sur-ingénierie**. Ajouter des gardes et
des points de bascule ; désactiver proprement ce qui est hors périmètre.

1. **Collage** (`daemon/paste.py`) — *fait (ce commit)* : `fcntl`/uinput gardés,
   erreur explicite ; `coller()` protégé dans `_on_transcribed` (le résultat est
   déjà en base, une notification avertit au lieu d'une exception Qt non gérée).
2. **Enregistrement audio** (`daemon/recorder.py`) — *moyen* : `sounddevice`
   fonctionne sur Windows (WASAPI). Sous Android, impossible → encapsuler dans un
   module `recorder` dont l'import échoue gracieusement, l'UI masque la dictée.
3. **PTT clavier** (`daemon/ptt.py`) — *moyen* : déjà gardé (evdev). Windows :
   alternative plausible = hook clavier global (pywin32/Qt) ou simple bouton dans
   le tray ; Android : bouton tactile dans l'app (pas de PTT matériel).
4. **Partage** (`ui/partage.py`) — *moyen* : abstraire les destinations derrière
   une fonction `destinations_disponibles()`/`commande(...)` ; Windows :
   `explorer.exe /select,` + partage système ; Android : intent de partage natif.
5. **Overlay** (`ui/overlay.py`) — *trivial* : désactiver si `sys.platform !=
   "linux"` ou si le QML `org.kde.layershell` échoue (déjà signalé à l'usage).
6. **Tray** (`ui/app.py`) — *trivial* : `QSystemTrayIcon` marche sur Windows ;
   sur Android, lancer directement la fenêtre principale (pas de tray).
7. **Démon/systemd** — *hors périmètre* : sur Windows/Android, pas de démon
   D-Bus. Optionfuture : mode « tout-en-un » (fenêtre + worker local, sans
   D-Bus) en réutilisant `TranscriptionWorker`.

### Explicitement hors périmètre (désactiver, ne pas porter)

D-Bus, systemd, uinput, KGlobalAccel, layer-shell QML, tray Plasma : ces briques
sont structurellement liées au bureau Linux/KDE. Sur mobile, l'app doit se
comporter comme une app Qt standalone (fenêtre + boutons), pas comme un démon.

## 4. Estimation d'effort et ordre d'attaque

Non-régression obligatoire : les 101 tests doivent rester verts à chaque étape ;
comportement Linux strictement inchangé (toutes les abstractions sont des gardes
qui préservent le chemin Linux actuel).

| # | Étape | Effort | Livrable |
|---|---|---|---|
| 1 | Gardes `paste.py` + `coller()` protégé | **trivial** | ✅ fait (ce commit) |
| 2 | Garde overlay (`layer-shell`) au démarrage | trivial | masquage propre hors KDE |
| 3 | `destinations_disponibles()` dans `partage.py` | moyen | helpers de détection réutilisables + tests |
| 4 | Mode « tout-en-un » sans D-Bus | moyen→lourd | fenêtre autonome pour Windows/Android |
| 5 | PTT Windows (hook ou bouton tray) | moyen | optionnel, après le 4 |
| 6 | Android : packaging PySide6 hors pipeline KDE (buildozer/briefcase) | lourd | POC à valider séparément ; hors périmètre immédiat |

**Ordre recommandé** : 1 → 2 → 3 (gains immédiats, risque nul), puis trancher
avec l'utilisateur entre 4 (mode standalone — le vrai prérequis Windows/Android)
et 6 (packaging Android effectif, qui sortira probablement du périmètre « KDE
packaging docs » pour passer par Briefcase/Buildozer).

## Verdict

- **Windows** : atteignable avec un effort modéré (étapes 1–4). Le cœur
  (transcription faster-whisper + UI Qt) est déjà portable ; il manque le mode
  autonome sans D-Bus et l'abstraction du partage.
- **Android** : hors du pipeline KDE (C++/Qt uniquement). Réalisable via
  Briefcase/Buildozer + PySide6 (support Qt Android 6.5+), mais uniquement en
  mode app autonome (étape 4) — le démon, le PTT matériel et l'overlay sont à
  désactiver, pas à porter.
- **Recommandation** : consolider d'abord les gardes (fait), puis le mode
  autonome ; ouvrir un POC Android seulement après validation du mode autonome
  sous Windows.
