"""Fenêtre « Réglages » : Général / Modèles (maquette settings-v2).

Barre latérale + pages + « Appliquer », rendu natif délégué au thème système
(aucun CSS). « Appliquer » envoie TOUTE la configuration au démon
(``applyConfig``, JSON) : le démon valide les clés, sauvegarde dictee.conf et
recharge au vif (périphérique micro, modèle…).

Note : le combo « Thème » de la maquette n'est PAS implémenté — la clé de
config « theme » n'est consommée nulle part et l'overlay suit déjà le thème
système (kdeglobals) ; l'exposer serait un placebo. Les raccourcis globaux sont
configurés directement dans le panneau de configuration de KDE Plasma.
"""

from __future__ import annotations

import contextlib
import json
import logging
import shutil

from PySide6.QtCore import QProcess, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QIcon, QShowEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from dictee_whisper.daemon.paste import jouer_son
from dictee_whisper.ui import icons

log = logging.getLogger("dictee.ui.settings")

_LANGUES = [
    ("Auto (détection)", ""),
    ("Français", "fr"),
    ("English", "en"),
    ("Deutsch", "de"),
    ("Español", "es"),
    ("Italiano", "it"),
    ("Português", "pt"),
    ("Nederlands", "nl"),
    ("Русский", "ru"),
    ("日本語", "ja"),
    ("中文 (mandarin)", "zh"),
]

_NOTIFICATIONS = [
    ("Si la fenêtre n'est pas au premier plan", "not_focused"),
    ("Toujours", "always"),
    ("Jamais", "never"),
]


def _remplir_combo(combo: QComboBox, choix: list[tuple[str, str]]) -> None:
    combo.clear()
    for label, valeur in choix:
        combo.addItem(label, valeur)


def _index_valeur(combo: QComboBox, valeur: str) -> int:
    """Index de ``valeur`` dans le combo, ou 0 (premier item = repli sûr)."""
    idx = combo.findData(valeur)
    return idx if idx >= 0 else 0


class SettingsWindow(QWidget):
    """Fenêtre de configuration (non modale ; conservée par le tray)."""

    configApplied = Signal()  # émis après applyConfig réussi (le tray resynchronise le modèle)

    def __init__(self, client: object, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._cfg: dict[str, str] = {}  # dernière config connue (base de « Appliquer »)
        self._model = "small"  # modèle actif sélectionné dans la page Modèles
        self._downloading: set[str] = set()  # noms en cours de téléchargement (poll 1 s)
        self._lignes_modeles: dict[str, QWidget] = {}
        self._modeles_data: list | None = None  # dernière réponse getModels (re-rendu après apply)
        self._keep_status_once = False
        # Exclusivité des radios : chaque ligne a son propre QFrame parent, donc sans
        # groupe QButtonGroup chaque radio formerait son propre groupe (2 cochés = faux).
        self._groupe_modeles = QButtonGroup(self)

        self.setWindowTitle("Réglages")
        self.resize(820, 620)
        self.setMinimumWidth(680)

        self._poll_downloads = QTimer(self)
        self._poll_downloads.setInterval(1000)
        self._poll_downloads.timeout.connect(self._actualiser_modeles)

        self._build_ui()
        client.connected.connect(self.charger)  # type: ignore[union-attr]
        self.charger()

    # -- Construction --------------------------------------------------------- #
    def _build_ui(self) -> None:
        racine = QVBoxLayout(self)
        racine.setContentsMargins(12, 12, 12, 10)
        racine.setSpacing(10)

        haut = QHBoxLayout()
        haut.setSpacing(12)

        # Barre latérale.
        self._sidebar = QListWidget()
        self._sidebar.setFixedWidth(170)
        self._sidebar.setIconSize(QSize(22, 22))
        self._sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for texte, icone in (
            ("Général", icons.monochrome_icon("settings-configure", "preferences-system-symbolic")),
            ("Modèles", icons.monochrome_icon("applications-system-symbolic", "preferences-other")),
        ):
            item = QListWidgetItem(icone, texte)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._sidebar.addItem(item)
        # (connexion à _stack faite plus bas : _stack n'existe pas encore)
        haut.addWidget(self._sidebar)

        # Pages.
        self._stack = QStackedWidget()
        self._sidebar.currentRowChanged.connect(self._stack.setCurrentIndex)
        self._stack.addWidget(self._page_general())
        self._stack.addWidget(self._page_modeles())
        self._sidebar.setCurrentRow(0)
        haut.addWidget(self._stack, 1)
        racine.addLayout(haut, 1)

        # Barre du bas : statut + actions.
        bas = QHBoxLayout()
        self._statut = QLabel()
        bas.addWidget(self._statut, 1)
        bouton_reset = QPushButton("Réinitialiser")
        bouton_reset.setToolTip("Revenir aux réglages enregistrés (annule les modifications non appliquées)")
        bouton_reset.clicked.connect(self.charger)
        bas.addWidget(bouton_reset)
        bouton_appliquer = QPushButton("Appliquer")
        bouton_appliquer.setDefault(True)
        bouton_appliquer.clicked.connect(self._appliquer)
        bas.addWidget(bouton_appliquer)
        racine.addLayout(bas)

    # -- Page Général ---------------------------------------------------------- #
    def _page_general(self) -> QWidget:
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        contenu = QWidget()
        v = QVBoxLayout(contenu)
        v.setContentsMargins(4, 4, 12, 4)
        v.setSpacing(10)

        intro = QLabel("Configuration audio, comportement des notifications et du collage.")
        intro.setWordWrap(True)
        v.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)

        # Périphérique d'entrée (+ bouton refresh).
        ligne_micro = QHBoxLayout()
        ligne_micro.setContentsMargins(0, 0, 0, 0)
        ligne_micro.setSpacing(6)
        self._micro = QComboBox()
        self._micro.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._micro.setMinimumContentsLength(20)
        self._micro.addItem("Détection automatique (défaut)", "")
        ligne_micro.addWidget(self._micro, 1)
        bouton_refresh = QToolButton()
        bouton_refresh.setIcon(QIcon.fromTheme("view-refresh"))
        bouton_refresh.setToolTip("Actualiser la liste des périphériques")
        bouton_refresh.setAccessibleName("Actualiser la liste des périphériques")
        bouton_refresh.setAutoRaise(True)
        bouton_refresh.setMinimumSize(24, 24)
        bouton_refresh.clicked.connect(self._charger_micros)
        ligne_micro.addWidget(bouton_refresh)
        widget_micro = QWidget()
        widget_micro.setLayout(ligne_micro)
        form.addRow("Périphérique d'entrée :", widget_micro)

        # Langue.
        self._langue = QComboBox()
        _remplir_combo(self._langue, _LANGUES)
        form.addRow("Langue de reconnaissance :", self._langue)

        # Durée maximale.
        self._spin_duree = QSpinBox()
        self._spin_duree.setRange(10, 3600)
        self._spin_duree.setSingleStep(10)
        self._spin_duree.setSuffix(" s")
        self._spin_duree.setToolTip("Arrêt automatique de l'enregistrement au-delà de cette durée")
        form.addRow("Durée maximale :", self._spin_duree)

        # Rétention de l'historique (appliquée au démarrage du démon).
        self._spin_conservation = QSpinBox()
        self._spin_conservation.setRange(0, 3650)
        self._spin_conservation.setToolTip(
            "Durée de conservation des dictées (texte et fichier audio), appliquée\n"
            "au démarrage du démon. 0 = conservation illimitée."
        )
        form.addRow("Conservation :", self._spin_conservation)

        # Son d'alerte + test.
        ligne_son = QHBoxLayout()
        ligne_son.setContentsMargins(0, 0, 0, 0)
        ligne_son.setSpacing(8)
        self._chk_alerte = QCheckBox("Son d'alerte (début / fin)")
        ligne_son.addWidget(self._chk_alerte)
        bouton_test = QPushButton(icons.monochrome_icon("audio-volume-high-symbolic", "media-playback-start"), "Tester")
        bouton_test.setToolTip("Jouer le son de fin de dictée")
        bouton_test.clicked.connect(lambda: jouer_son("device-removed"))
        ligne_son.addWidget(bouton_test)
        ligne_son.addStretch(1)
        widget_son = QWidget()
        widget_son.setLayout(ligne_son)
        form.addRow("Notifications && sons :", widget_son)

        # Notification.
        self._notification = QComboBox()
        _remplir_combo(self._notification, _NOTIFICATIONS)
        form.addRow("Afficher une notification :", self._notification)

        # Presse-papiers / collage automatique.
        self._chk_presse_papiers = QCheckBox("Copier dans le presse-papiers")
        form.addRow("", self._chk_presse_papiers)
        self._chk_collage = QCheckBox("Coller automatiquement dans la fenêtre active")
        form.addRow("", self._chk_collage)

        self._btn_raccourcis_plasma = QPushButton(QIcon.fromTheme("configure-shortcuts"), "Configurer dans Plasma…")
        self._btn_raccourcis_plasma.setToolTip(
            "Ouvrir les raccourcis globaux de KDE Plasma (section « Dictée vocale (Whisper) »)"
        )
        self._btn_raccourcis_plasma.clicked.connect(self._ouvrir_raccourcis_plasma)
        form.addRow("Raccourcis clavier :", self._btn_raccourcis_plasma)

        v.addLayout(form)
        v.addStretch(1)
        page.setWidget(contenu)
        return page

    def _ouvrir_raccourcis_plasma(self) -> None:
        for cmd in ("kcmshell6", "systemsettings"):
            binaire = shutil.which(cmd)
            if binaire and QProcess.startDetached(binaire, ["kcm_keys"]):
                return
        QMessageBox.information(
            self,
            "Raccourcis clavier",
            "Ouvrez Configuration du système → Clavier → Raccourcis → « Dictée vocale (Whisper) ».",
        )

    # -- Page Modèles ---------------------------------------------------------- #
    def _page_modeles(self) -> QWidget:
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        contenu = QWidget()
        v = QVBoxLayout(contenu)
        v.setContentsMargins(4, 4, 12, 4)
        v.setSpacing(8)

        intro = QLabel("Modèles locaux faster-whisper pour la reconnaissance vocale hors ligne.")
        intro.setWordWrap(True)
        v.addWidget(intro)

        actif = QLabel("Modèle actif : sélectionnez un modèle installé (les autres se téléchargent).")
        actif.setWordWrap(True)
        v.addWidget(actif)

        self._modeles_box = QVBoxLayout()
        self._modeles_box.setSpacing(6)
        v.addLayout(self._modeles_box)
        v.addStretch(1)
        page.setWidget(contenu)
        return page

    # -- Chargement ------------------------------------------------------------ #
    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self.charger()

    def charger(self, *, keep_status: bool = False) -> None:
        """Recharge toute l'interface depuis le démon (config + micros + modèles)."""
        self._keep_status_once = keep_status
        self._client.fetch_json("getConfig", (), self._on_config)  # type: ignore[union-attr]
        self._charger_micros()
        self._actualiser_modeles()

    @Slot(object)
    def _on_config(self, data: object) -> None:
        if not isinstance(data, dict):
            log.warning("Réponse getConfig inattendue : %r", data)
            return
        self._cfg = {str(k): str(v) for k, v in data.items()}
        cfg = self._cfg

        self._micro.setCurrentIndex(_index_valeur(self._micro, cfg.get("microphone", "")))
        self._langue.setCurrentIndex(_index_valeur(self._langue, cfg.get("lang", "fr")))
        with contextlib.suppress(ValueError):
            self._spin_duree.setValue(int(cfg.get("max_seconds", "300")))
        with contextlib.suppress(ValueError):
            self._spin_conservation.setValue(int(cfg.get("conservation_jours", "0")))
        self._chk_alerte.setChecked(cfg.get("alert_sound", "1") == "1")
        self._notification.setCurrentIndex(_index_valeur(self._notification, cfg.get("notify_when", "not_focused")))
        self._chk_presse_papiers.setChecked(cfg.get("copy_to_clipboard", "1") == "1")
        self._chk_collage.setChecked(cfg.get("auto_paste", "1") == "1")
        self._model = cfg.get("model", "small")
        # Race getConfig/getModels : si les modèles sont déjà affichés, les
        # re-rendre pour que la radio coché reflète le vrai modèle actif.
        if self._modeles_data is not None:
            self._afficher_modeles(self._modeles_data)
        if not self._keep_status_once:
            self._statut.setText("")
        self._keep_status_once = False

    def _charger_micros(self) -> None:
        self._client.fetch_json("listMicrophones", (), self._on_mics)  # type: ignore[union-attr]

    @Slot(object)
    def _on_mics(self, data: object) -> None:
        if not isinstance(data, list):
            return
        actuel = self._micro.currentData() or self._cfg.get("microphone", "")
        self._micro.clear()
        self._micro.addItem("Détection automatique (défaut)", "")
        for device in data:
            if isinstance(device, dict) and device.get("name"):
                self._micro.addItem(str(device["name"]), str(device["name"]))
        if isinstance(actuel, str) and actuel:
            idx = self._micro.findData(actuel)
            if idx >= 0:
                self._micro.setCurrentIndex(idx)
            else:
                # Périphérique configuré mais absent de la liste (débranché) : on le conserve.
                self._micro.addItem(f"{actuel} (actuel, introuvable)", actuel)
                self._micro.setCurrentIndex(self._micro.count() - 1)

    def _actualiser_modeles(self) -> None:
        self._client.fetch_json("getModels", (), self._on_modeles)  # type: ignore[union-attr]

    @Slot(object)
    def _on_modeles(self, data: object) -> None:
        if not isinstance(data, list):
            return
        # Arrêter le polling dès que tous les téléchargements en vol sont terminés.
        for nom in list(self._downloading):
            for modele in data:
                if isinstance(modele, dict) and modele.get("name") == nom and modele.get("installe"):
                    self._downloading.discard(nom)
        if not self._downloading:
            self._poll_downloads.stop()

        self._modeles_data = data
        self._afficher_modeles(data)

    def _afficher_modeles(self, data: list) -> None:
        """(Re)construit les lignes modèles (simple et suffisant : ≤ 6 modèles).

        Appelée aussi depuis ``_on_config`` pour corriger la race getConfig /
        getModels : sans ça, les radios pourraient rester cochées sur l'ancien
        modèle tant qu'un refresh n'intervient pas.
        """
        # Reconstruction des lignes.
        while self._modeles_box.count():
            item = self._modeles_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._lignes_modeles.clear()
        for modele in data:
            if isinstance(modele, dict) and modele.get("name"):
                self._modeles_box.addWidget(self._ligne_modele(modele))

    def _ligne_modele(self, modele: dict) -> QWidget:
        nom = str(modele["name"])
        installe = bool(modele.get("installe"))
        taille = int(modele.get("taille_mo", 0))
        progression = float(modele.get("progression", -1))

        ligne = QFrame()
        ligne.setFrameShape(QFrame.Shape.StyledPanel)
        h = QHBoxLayout(ligne)
        h.setContentsMargins(10, 8, 10, 8)
        h.setSpacing(10)

        radio = QRadioButton(nom)
        radio.setToolTip("Définir comme modèle actif")
        radio.setEnabled(installe)
        radio.setChecked(nom == self._model)
        self._groupe_modeles.addButton(radio)  # exclusivité réelle entre les lignes

        def activer(actif: bool, nom_courant: str = nom) -> None:
            if actif:
                self._model = nom_courant

        radio.toggled.connect(activer)
        h.addWidget(radio)
        h.addWidget(QLabel(f"{taille} Mo"))
        h.addStretch(1)

        if installe:
            statut = QLabel("Installé")
            h.addWidget(statut)
        elif 0.0 <= progression < 1.0:
            en_cours = QLabel(f"Téléchargement… {int(progression * 100)} %")
            h.addWidget(en_cours)
        else:
            bouton = QPushButton("Télécharger")
            bouton.clicked.connect(lambda _, n=nom: self._telecharger(n))
            h.addWidget(bouton)
        return ligne

    def _telecharger(self, nom: str) -> None:
        self._downloading.add(nom)
        self._poll_downloads.start()
        self._client.call("downloadModel", (nom,))  # type: ignore[union-attr, attr-defined]
        self._actualiser_modeles()

    # -- Application ------------------------------------------------------------ #
    def _collecter(self) -> dict[str, str]:
        """Toute la configuration éditée (base = config connue ; clés validées côté démon)."""
        data = dict(self._cfg)
        data.update(
            {
                "microphone": str(self._micro.currentData() or ""),
                "lang": str(self._langue.currentData() or ""),
                "max_seconds": str(self._spin_duree.value()),
                "conservation_jours": str(self._spin_conservation.value()),
                "alert_sound": "1" if self._chk_alerte.isChecked() else "0",
                "notify_when": str(self._notification.currentData()),
                "copy_to_clipboard": "1" if self._chk_presse_papiers.isChecked() else "0",
                "auto_paste": "1" if self._chk_collage.isChecked() else "0",
                "model": self._model,
            }
        )
        return data

    def _appliquer(self) -> None:
        self._client.fetch_bool(  # type: ignore[union-attr]
            "applyConfig",
            (json.dumps(self._collecter()),),
            self._on_applied,
        )

    @Slot(bool)
    def _on_applied(self, ok: bool) -> None:
        if ok:
            self._statut.setText("Réglages appliqués.")
            QTimer.singleShot(4000, lambda: self._statut.setText(""))
            self.configApplied.emit()
            self.charger(keep_status=True)  # resynchronisation sans effacer le statut
        else:
            QMessageBox.warning(
                self,
                "Réglages",
                "Impossible d'appliquer les réglages : démon injoignable ou réponse invalide.",
            )
