# Contribuer à dictee-whisper

Merci de votre intérêt pour ce projet ! Ce guide décrit l'environnement de
développement, les conventions de code et le processus de publication.

## Modèle de branches

| Branche | Rôle | CI |
|---|---|---|
| `main` | version de référence, déployable | lint + tests + release GitHub |
| `dev` | intégration des travaux en cours | lint + tests |

Ouvrez les demandes de fusion vers `dev` pour les travaux itératifs, et vers
`main` pour les lots stables. Une release GitHub est créée automatiquement sur
`main` quand la version de `pyproject.toml` n'a pas encore de release.

## Environnement de développement

Prérequis : [uv](https://docs.astral.sh/uv/) et PortAudio
(`libportaudio2` sous Debian/Ubuntu, `portaudio` sous Arch).

```bash
git clone https://github.com/Q300Z/dictee-whisper.git
cd dictee-whisper
uv sync --all-groups        # crée .venv et installe ruff + pytest
```

Les commandes du projet s'exécutent via uv :

```bash
uv run ruff check .         # lint
uv run ruff format .        # mise en forme
uv run pytest -q            # suite de tests
```

Pour tester l'application en conditions réelles sans l'installer globalement :

```bash
.venv/bin/python -m dictee_whisper.daemon.main    # démon (bus de session)
.venv/bin/python -m dictee_whisper.ui.app         # icône de zone
```

## Conventions de code

- **Python ≥ 3.12**, annotations de type obligatoires (ruff, règles `ANN`),
  ligne de 120 caractères ;
- docstrings et commentaires en français ;
- ruff fait foi : `ruff check` et `ruff format --check` doivent passer en CI ;
- pas de C++ ; aucun CSS (`setStyleSheet` interdit) : l'interface repose sur les
  widgets Qt natifs et le thème système. Seule exception justifiée : l'overlay
  layer-shell est en QML (module système `org.kde.layershell`, sans équivalent
  Python) — voir [docs/architecture.md](docs/architecture.md). Tout nouveau
  fichier QML doit être ajouté à `[tool.setuptools.package-data]` du
  `pyproject.toml`, sinon il est omit de la roue.

## Tests

La suite vit dans `tests/` et s'exécute sans matériel grâce à
`QT_QPA_PLATFORM=offscreen` (posé par `tests/conftest.py`) :

```bash
uv run pytest -q
```

Principes :

- tester la logique pure sans D-Bus ni micro (les événements clavier evdev sont
  simulés, le store SQLite utilise un fichier temporaire) ;
- les tests visuels des fenêtres se font par capture offscreen pendant le
  développement ; des tests d'interface automatisés via AT-SPI/Appium
  ([tutoriel KDE](https://develop.kde.org/docs/apps/tests/appium/)) sont une
  piste d'évolution bienvenue.

## Points d'attention D-Bus

Le démon exporte ses méthodes via `registerObject(…, ExportNonScriptableSlots)` :

- le décorateur `@Slot(...)` **fixe la signature D-Bus** : tout ajout de
  paramètre doit être répercuté dans le `@Slot`, sinon l'appel échoue
  silencieusement (« Could not find slot » côté démon) ;
- les données complexes (listes, dictionnaires) transitent en **chaînes JSON** :
  les types composés `QDBusArgument` ne sont pas décodables en PySide6 ;
- sur `gdbus call`, passez le JSON avec le type explicite `string:'…'`
  (`dbus-send … string:'…'`), sinon l'argument est envoyé en `a{ss}`.

## Publier une version

1. Incrémenter `version` dans `pyproject.toml` ;
2. Mettre à jour `CHANGELOG.md` ;
3. Fusionner vers `main` : la CI vérifie le code, construit la roue et la
   sdist (`uv build`) et crée la release GitHub `v<version>` avec les artefacts.