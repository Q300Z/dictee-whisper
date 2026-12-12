# Configuration

Le fichier de configuration est un INI situé à
`~/.config/dictee-whisper/dictee.conf` (respecte `XDG_CONFIG_HOME`). Il est
créé au premier lancement avec les valeurs par défaut ; la fenêtre Réglages
le modifie à chaud (le démon recharge instantanément, sans redémarrage).

Les valeurs ci-dessous correspondent aux clés acceptées ; toute clé absente
reprend sa valeur par défaut.

## Général

| Clé | Défaut | Description |
|---|---|---|
| `model` | `small` | Modèle faster-whisper : `tiny` (75 Mo), `base` (142 Mo), `small` (465 Mo), `medium` (1,5 Go), `large-v3` (2,9 Go), `large-v3-turbo` (1,5 Go). Se télécharge depuis Réglages → Modèles. |
| `lang` | `fr` | Langue de transcription. |
| `compute_type` | `int8` | Précision de calcul (`int8`, `float16`…). `int8` est le meilleur compromis vitesse/mémoire. |
| `threads` | `0` | Threads de calcul ; `0` = automatique. |
| `max_seconds` | `300` | Durée maximale d'un enregistrement (secondes). |
| `prompt` | *(vide)* | Texte d'amorçage optionnel transmis au modèle (vocabulaire attendu, par exemple). |
| `microphone` | *(vide)* | Périphérique de capture ; vide = détection automatique. La liste des micros est dans Réglages → Général. |

## Collage et presse-papiers

| Clé | Défaut | Description |
|---|---|---|
| `auto_paste` | `1` | Colle automatiquement la transcription dans le champ actif. |
| `paste_key` | `shift+insert` | Touche de collage envoyée via uinput. |
| `copy_to_clipboard` | `1` | Copie aussi la transcription dans le presse-papiers. |
| `restore_clipboard` | `1` | Rétablit le contenu d'origine du presse-papiers après le collage. |
| `trailing_space` | `1` | Ajoute un espace final après le texte collé (favorise la dictée continue). |

## Retours utilisateur

| Clé | Défaut | Description |
|---|---|---|
| `alert_sound` | `1` | Son d'alerte au début et à la fin de l'enregistrement. |
| `notify_when` | `not_focused` | Moment des notifications : `always`, `never` ou `not_focused`. Clé pour l'instant réservée : le démon émet ses notifications de progression sans condition. |
| `tray_icon` | `1` | Affiche l'icône de zone. |
| `theme` | `system` | `system`, `light` ou `dark`. Clé pour l'instant réservée : l'interface suit toujours le thème système (`kdeglobals`). |

## Raccourci clavier

| Clé | Défaut | Description |
|---|---|---|
| `ptt_key` | *(vide)* | Touche d'activation, au format evdev : `KEY_F13`… `KEY_F20`. Vide = raccourci clavier direct désactivé. |
| `shortcut_mode` | `hold` | `hold` : maintenir la touche (push-to-talk — appui enregistre, relâchement arrête et transcrit). `toggle` : appuyer une fois démarre, ré-appuyer arrête et transcrit. |

Le raccourci est écouté au niveau clavier (evdev) : l'utilisateur doit
appartenir au groupe `input`. L'alternative kglobalaccel (raccourci Plasma sur
la commande `dictee toggle`) reste disponible et indépendante.

## Exemple

```ini
[General]
model = small
lang = fr
compute_type = int8
threads = 0
paste_key = shift+insert
restore_clipboard = 1
trailing_space = 1
max_seconds = 300
prompt =
auto_paste = 1
copy_to_clipboard = 1
alert_sound = 1
notify_when = not_focused
theme = system
microphone =
ptt_key = KEY_F13
shortcut_mode = toggle
tray_icon = 1
```