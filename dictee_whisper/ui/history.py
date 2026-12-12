"""Fenêtre « Historique des dictées » : liste, recherche, tri, copier/lire/exporter/partager/supprimer.

Widgets natifs Qt : style et palette viennent du thème système (Breeze via
KDEPlasmaPlatformTheme6), aucun CSS. Structure alignée sur les maquettes
.stitch/designs/history.html et history-weeks.html — entrées séparées par une
ligne légère, transcription dépliable en ligne (panneau extensible), tri par
date, export .txt/.wav/.zip et partage KDE Connect — mais rendu délégué au
système, même principe que l'overlay.

Données : appel D-Bus asynchrone ``getHistory`` (réponse JSON, cf. piège
QDBusArgument dans NOTES.md). Rafraîchissement à l'ouverture, à la recherche
(débouncée), au changement de tri, après suppression et quand une dictée
vient de se terminer (état → idle).
"""

from __future__ import annotations

import logging
import shutil
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QLocale, QProcess, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QIcon
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from dictee_whisper.config import RECORDINGS_DIR

log = logging.getLogger("dictee.ui.history")

_LIMITE = 100  # page maximale (l'historique complet peut être plus long)


def _fmt_duree(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def _fmt_taille(octets: int) -> str:
    if octets >= 1024 * 1024:
        return f"{octets / (1024 * 1024):.1f} Mo".replace(".", ",")
    if octets >= 1024:
        return f"{octets / 1024:.0f} Ko"
    return f"{octets} o"


def _extrait(texte: str, max_caracteres: int = 240) -> str:
    """Extrait affiché sur la carte (le texte complet reste disponible pour la copie).

    QLabel n'a pas de limite de lignes (pas de setMaximumBlockCount comme
    QPlainTextEdit) : on tronque la chaîne, la césure venant du word-wrap.
    """
    texte = " ".join(texte.split())
    if len(texte) <= max_caracteres:
        return texte
    return texte[:max_caracteres].rstrip() + "…"


class _Ligne(QFrame):
    """Fine ligne de séparation entre deux entrées (maquette : « divide-y »)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.HLine)
        self.setFrameShadow(QFrame.Shadow.Plain)
        self.setFixedHeight(1)


class _EntryCard(QFrame):
    """Carte d'une entrée : texte dépliable, méta-données, actions."""

    copyRequested = Signal(int, str)
    playRequested = Signal(int, str)  # id, chemin audio
    deleteRequested = Signal(int)
    exportRequested = Signal(int, str, str, str)  # id, format (txt/wav/zip), texte, audio
    shareRequested = Signal(int, str)  # id, chemin audio (KDE Connect)

    def __init__(self, entry: list, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entry = entry
        entry_id, _date_iso, duree_s, texte, _modele, octets, audio = entry
        self.setObjectName("entryCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        self._texte = QLabel(_extrait(texte))  # extrait tronqué ; copie = texte complet
        self._texte.setWordWrap(True)
        self._texte.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # Lisibilité (réunions longues) : bouton « déplier » = transcription complète
        # affichée dans la carte (panneau extensible, maquette history-weeks.html) ;
        # le texte intégral est toujours en base. Double-clic = même action.
        self._texte.setToolTip("Cliquez sur la flèche (ou double-cliquez) pour la transcription complète")
        self._texte.installEventFilter(self)
        ligne_texte = QHBoxLayout()
        ligne_texte.setSpacing(6)
        ligne_texte.addWidget(self._texte, 1)
        self._bouton_deplier = self._bouton_action("go-down", "Afficher la transcription complète")
        self._bouton_deplier.clicked.connect(self._basculer_texte)
        ligne_texte.addWidget(self._bouton_deplier, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(ligne_texte)

        # Transcription complète (masquée tant que la carte n'est pas dépliée).
        self._plein = QTextEdit()
        self._plein.setReadOnly(True)  # sélection/copie du texte intégral possibles
        self._plein.setPlainText(texte)
        self._plein.setToolTip("Transcription complète (sélectionnable)")
        self._plein.setMaximumHeight(280)  # au-delà : défilement interne à la carte
        self._plein.setVisible(False)
        layout.addWidget(self._plein)

        meta = QHBoxLayout()
        meta.setSpacing(6)
        try:
            dt = datetime.fromisoformat(_date_iso)
            # Pas de « MediumDateTime » dans QLocale.FormatType (PySide6) : format
            # explicite, rendu selon la locale système (symboles de date/heure).
            date_txt = QLocale.system().toString(dt, "d MMM yyyy HH:mm")
        except ValueError:
            date_txt = _date_iso
        fichier = Path(audio).name if audio else ""
        morceaux = [date_txt, _fmt_duree(duree_s), _fmt_taille(octets)]
        if fichier:
            morceaux.append(fichier)
        label_meta = QLabel(" · ".join(morceaux))
        label_meta.setWordWrap(False)
        if audio:
            label_meta.setToolTip(audio)
        meta.addWidget(label_meta, 1)
        meta.addStretch(0)

        bouton_copier = self._bouton_action("edit-copy", "Copier le texte")
        bouton_copier.clicked.connect(lambda: self.copyRequested.emit(entry_id, texte))
        meta.addWidget(bouton_copier)
        self._bouton_copier = bouton_copier

        self._bouton_lire = self._bouton_action("media-playback-start", "Lire l'enregistrement")
        self._bouton_lire.setEnabled(bool(audio))
        self._bouton_lire.clicked.connect(lambda: self.playRequested.emit(entry_id, audio))
        meta.addWidget(self._bouton_lire)

        bouton_supprimer = self._bouton_action("edit-delete", "Supprimer la dictée")
        bouton_supprimer.clicked.connect(lambda: self.deleteRequested.emit(entry_id))
        meta.addWidget(bouton_supprimer)

        # Export (maquette : menu « Exporter » avec .txt/.wav/.zip).
        bouton_export = QToolButton()
        bouton_export.setText("Exporter")
        bouton_export.setToolTip("Exporter la dictée : transcription, audio ou les deux")
        bouton_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu_export = QMenu(bouton_export)
        for libelle, format_export in (
            ("Transcription (.txt)…", "txt"),
            ("Audio (.wav)…", "wav"),
            ("Tout (.zip)…", "zip"),
        ):
            action = menu_export.addAction(libelle)
            action.triggered.connect(
                lambda _checked, fmt=format_export: self.exportRequested.emit(entry_id, fmt, texte, audio)
            )
        bouton_export.setMenu(menu_export)
        meta.addWidget(bouton_export)

        # Partage direct vers les appareils KDE Connect appairés.
        bouton_partager = self._bouton_action("document-share", "Partager l'audio via KDE Connect")
        bouton_partager.setEnabled(bool(audio))
        bouton_partager.clicked.connect(lambda: self.shareRequested.emit(entry_id, audio))
        meta.addWidget(bouton_partager)

        layout.addLayout(meta)

    @staticmethod
    def _bouton_action(icone: str, info: str) -> QToolButton:
        bouton = QToolButton()
        bouton.setIcon(QIcon.fromTheme(icone))
        bouton.setToolTip(info)
        bouton.setAccessibleName(info)  # lecteurs d'écran (Orca) : le tooltip seul est un repli faible
        bouton.setAutoRaise(True)
        # Taille minimale : le bouton reste visible/cliquable même si le thème
        # d'icônes ne fournit pas l'icône (rendu hors session, test offscreen).
        bouton.setMinimumSize(24, 24)
        return bouton

    def setPlaying(self, actif: bool) -> None:  # noqa: N802 — convenu Qt
        """Bascule l'icône du bouton « lire » (lecture/pause)."""
        self._bouton_lire.setIcon(QIcon.fromTheme("media-playback-pause" if actif else "media-playback-start"))
        self._bouton_lire.setToolTip("Pause" if actif else "Lire l'enregistrement")

    def flasher_copie(self) -> None:
        """Retour visuel après copie (maquette : icône « coché » pendant ~1,2 s)."""
        bouton = self._bouton_copier
        bouton.setIcon(QIcon.fromTheme("emblem-default"))
        QTimer.singleShot(1200, lambda: bouton.setIcon(QIcon.fromTheme("edit-copy")))

    def _basculer_texte(self) -> None:
        """Déplie/réduit la transcription complète dans la carte (maquette : expand_more)."""
        etendu = not self._plein.isVisible()
        self._plein.setVisible(etendu)
        self._texte.setVisible(not etendu)
        icone = "go-up" if etendu else "go-down"
        info = "Réduire la transcription" if etendu else "Afficher la transcription complète"
        self._bouton_deplier.setIcon(QIcon.fromTheme(icone))
        self._bouton_deplier.setToolTip(info)
        self._bouton_deplier.setAccessibleName(info)

    def eventFilter(self, obj: object, event: QEvent) -> bool:  # noqa: N802 — signature Qt
        if event.type() == QEvent.Type.MouseButtonDblClick and obj is self._texte:
            self._basculer_texte()
            return True
        return super().eventFilter(obj, event)

    @property
    def entry_id(self) -> int:  # noqa: N802 — convenu Qt
        return int(self._entry[0])


class HistoryWindow(QWidget):
    """Fenêtre principale d'historique (non modale, icône système)."""

    def __init__(
        self,
        client: object,  # DaemonClient (pas d'import circulaire : typage souple)
        app: QApplication,
        open_settings: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._client = client
        self._app = app
        self._open_settings = open_settings
        self._playing_id: int | None = None
        # Partage KDE Connect (processus asynchrones ; références conservées : GC Python).
        self._kde_proc: QProcess | None = None
        self._kde_audio = ""
        self._kde_nom = ""

        # Lecteur audio (une seule lecture à la fois).
        self._audio_output = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio_output)
        # PySide6 n'expose pas « endOfMedia » : passer par mediaStatusChanged.
        self._player.mediaStatusChanged.connect(self._on_media_status)

        self.setWindowTitle("Historique des dictées")
        self.resize(760, 580)
        self._build_ui()

        # Recherche débouncée (300 ms) : un appel D-Bus par frénésie de frappe, pas un par touche.
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self.refresh)
        self._search.textChanged.connect(lambda _t: self._search_timer.start())

        # Rafraîchir quand une dictée vient de se terminer (nouvelle entrée).
        client.stateChanged.connect(self._on_state)  # type: ignore[union-attr]
        client.connected.connect(self.refresh)  # type: ignore[union-attr]
        self.refresh()

    # -- Construction --------------------------------------------------------- #
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 10)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Rechercher dans les dictées…")
        self._search.setClearButtonEnabled(True)
        header.addWidget(self._search, 1)

        # Tri par date (la recherche reste plein texte, côté démon).
        self._tri = QComboBox()
        self._tri.addItem("Plus récentes", "desc")
        self._tri.addItem("Plus anciennes", "asc")
        self._tri.setToolTip("Trier par date")
        self._tri.currentIndexChanged.connect(lambda _index: self.refresh())
        header.addWidget(self._tri)

        bouton_nouveau = QPushButton("Nouvelle dictée")
        bouton_nouveau.setIcon(QIcon.fromTheme("audio-input-microphone"))
        bouton_nouveau.setToolTip("Démarrer (ou arrêter) une dictée — équivalent du raccourci global")
        bouton_nouveau.clicked.connect(lambda: self._client.call("toggle"))  # type: ignore[union-attr]
        header.addWidget(bouton_nouveau)

        if self._open_settings is not None:
            bouton_reglages = QToolButton()
            bouton_reglages.setIcon(QIcon.fromTheme("settings-configure"))
            bouton_reglages.setToolTip("Réglages")
            bouton_reglages.setAutoRaise(True)
            bouton_reglages.setMinimumSize(24, 24)
            bouton_reglages.clicked.connect(self._open_settings)
            header.addWidget(bouton_reglages)
        root.addLayout(header)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._page = QWidget()
        self._layout_page = QVBoxLayout(self._page)
        self._layout_page.setContentsMargins(2, 2, 2, 2)
        # Pas d'écart : les entrées sont séparées par une fine ligne (maquette divide-y).
        self._layout_page.setSpacing(0)
        self._layout_page.addStretch(1)
        self._scroll.setWidget(self._page)
        root.addWidget(self._scroll, 1)

        self._vide = QLabel("Aucune dictée pour le moment.\nUtilisez « Nouvelle dictée » pour commencer.")
        self._vide.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._layout_page.insertWidget(0, self._vide)

        self._pied = QLabel()
        self._pied.setTextFormat(Qt.TextFormat.RichText)
        self._pied.setOpenExternalLinks(True)
        self._pied.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        root.addWidget(self._pied)

    # -- Données -------------------------------------------------------------- #
    @Slot(str)
    def _on_state(self, state: str) -> None:
        # Une dictée vient de se terminer (ou d'être annulée) : resynchroniser.
        if state == "idle":
            self.refresh()

    def refresh(self) -> None:
        """Recharge la liste depuis le démon (asynchrone ; échec silencieux)."""
        query = self._search.text().strip()
        ordre = self._tri.currentData() or "desc"
        self._client.fetch_json(  # type: ignore[union-attr]
            "getHistory",
            (query, _LIMITE, ordre),
            lambda data: self._on_history(data),
        )

    def _on_history(self, data: object) -> None:
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            log.warning("Réponse getHistory inattendue : %r", data)
            return
        entries = [e for e in data["entries"] if isinstance(e, list) and len(e) == 7]
        # Arrêter la lecture si l'entrée en cours a disparu de la page.
        if self._playing_id is not None and self._playing_id not in {e[0] for e in entries}:
            self._stop_play()
        self._render(entries, int(data.get("total_count", len(entries))), int(data.get("total_size", 0)))

    # -- Rendu ---------------------------------------------------------------- #
    def _render(self, entries: list, total_count: int, total_size: int) -> None:
        # Supprime uniquement les anciennes CARTES (le placeholder « vide » et le
        # stretch sont conservés : takeAt(0) les aurait détruits à leur tour).
        i = 0
        while i < self._layout_page.count():
            item = self._layout_page.itemAt(i)
            widget = item.widget() if item is not None else None
            if isinstance(widget, (_EntryCard, _Ligne)):
                self._layout_page.takeAt(i)
                widget.deleteLater()
            else:
                i += 1
        for index, entry in enumerate(entries):
            carte = _EntryCard(entry, self._page)
            carte.copyRequested.connect(self._on_copy)
            carte.playRequested.connect(self._on_play)
            carte.deleteRequested.connect(self._on_delete)
            carte.exportRequested.connect(self._on_export)
            carte.shareRequested.connect(self._on_share)
            if self._playing_id == entry[0]:
                carte.setPlaying(True)
            self._layout_page.insertWidget(self._layout_page.count() - 1, carte)
            if index < len(entries) - 1:
                # Ligne légère entre les entrées (au lieu d'un simple espace).
                self._layout_page.insertWidget(self._layout_page.count() - 1, _Ligne(self._page))

        self._vide.setVisible(not entries)
        if not entries:
            query = self._search.text().strip()
            if query:
                self._vide.setText(f"Aucun résultat pour « {query} ».")
            else:
                self._vide.setText("Aucune dictée pour le moment.\nUtilisez « Nouvelle dictée » pour commencer.")
        mot = "dictée" if total_count <= 1 else "dictées"
        url = QUrl.fromLocalFile(str(RECORDINGS_DIR)).toString()
        note = ""
        if total_count > len(entries):
            note = f" · {total_count - len(entries)} plus anciennes non affichées (limite de {_LIMITE})"
        self._pied.setText(
            f"{total_count} {mot} · {_fmt_taille(total_size)} au total{note} · "
            f'Fichiers audio : <a href="{url}">{RECORDINGS_DIR}</a>'
        )

    # -- Actions --------------------------------------------------------------- #
    def _on_copy(self, entry_id: int, texte: str) -> None:
        self._app.clipboard().setText(texte)
        # Retour utilisateur (HIG « status changes ») : icône « coché » temporaire.
        for carte in self._page.findChildren(_EntryCard):
            if carte.entry_id == entry_id:
                carte.flasher_copie()
                break

    def _on_play(self, entry_id: int, audio: str) -> None:
        if not audio:
            return
        if not Path(audio).exists():
            QMessageBox.warning(self, "Lecture impossible", "Le fichier audio de cette dictée n'existe plus.")
            self.refresh()
            return
        etat = self._player.playbackState()
        if self._playing_id == entry_id:
            if etat == QMediaPlayer.PlaybackState.PlayingState:
                self._player.pause()
            else:
                self._player.play()
            self._maj_icone_lecture()
            return
        self._stop_play()
        self._player.setSource(QUrl.fromLocalFile(audio))
        self._player.play()
        self._playing_id = entry_id
        self._maj_icone_lecture()

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            # Relecture depuis le début au prochain clic.
            self._player.setPosition(0)
            self._maj_icone_lecture()

    def _maj_icone_lecture(self) -> None:
        """Met à jour l'icône play/pause de la carte en cours de lecture."""
        for carte in self._page.findChildren(_EntryCard):
            carte.setPlaying(carte.entry_id == self._playing_id)

    def _stop_play(self) -> None:
        if self._playing_id is not None:
            self._player.stop()
            self._playing_id = None
            self._maj_icone_lecture()

    @Slot(int, str, str, str)
    def _on_export(self, _entry_id: int, format_export: str, texte: str, audio: str) -> None:
        """Export fichier : transcription (.txt), audio (.wav) ou les deux (.zip)."""
        base = Path(audio).stem if audio else "dictée"
        try:
            if format_export == "txt":
                chemin, _ = QFileDialog.getSaveFileName(
                    self, "Exporter la transcription", f"{base}.txt", "Fichier texte (*.txt)"
                )
                if not chemin:
                    return
                Path(chemin).write_text(texte, encoding="utf-8")
            elif format_export == "wav":
                if not audio or not Path(audio).exists():
                    QMessageBox.warning(self, "Export impossible", "Le fichier audio de cette dictée n'existe plus.")
                    return
                chemin, _ = QFileDialog.getSaveFileName(self, "Exporter l'audio", f"{base}.wav", "Audio WAV (*.wav)")
                if not chemin:
                    return
                shutil.copyfile(audio, chemin)
            else:  # zip : transcription + audio dans une archive
                chemin, _ = QFileDialog.getSaveFileName(self, "Exporter tout", f"{base}.zip", "Archive ZIP (*.zip)")
                if not chemin:
                    return
                with zipfile.ZipFile(chemin, "w") as archive:
                    archive.writestr("transcription.txt", texte, compress_type=zipfile.ZIP_DEFLATED)
                    if audio and Path(audio).exists():
                        archive.write(audio, arcname=Path(audio).name, compress_type=zipfile.ZIP_STORED)
        except OSError as exc:
            QMessageBox.warning(self, "Export impossible", str(exc))

    # -- Partage KDE Connect ---------------------------------------------------- #
    def _on_share(self, _entry_id: int, audio: str) -> None:
        """Envoie le fichier audio aux appareils KDE Connect (via kdeconnect-cli)."""
        if self._kde_proc is not None and self._kde_proc.state() == QProcess.ProcessState.Running:
            return  # partage déjà en cours : éviter deux processus concurrents
        if shutil.which("kdeconnect-cli") is None:
            QMessageBox.information(
                self,
                "Partage KDE Connect",
                "kdeconnect-cli est introuvable : installez le paquet « kdeconnect » pour utiliser cette fonction.",
            )
            return
        if not audio or not Path(audio).exists():
            QMessageBox.warning(self, "Partage impossible", "Le fichier audio de cette dictée n'existe plus.")
            return
        self._kde_audio = audio
        self._kde_lancer(["--list-available", "--id-name-only"], self._kde_devices_listes)

    def _kde_lancer(self, arguments: list[str], gestionnaire: Callable[[int, object], None]) -> None:
        """Lance kdeconnect-cli de façon asynchrone (jamais bloquant) ; référence conservée."""
        proc = QProcess(self)
        proc.finished.connect(gestionnaire)
        proc.start("kdeconnect-cli", arguments)
        self._kde_proc = proc

    def _kde_devices_listes(self, code: int, _statut: object) -> None:
        sortie = bytes(self._kde_proc.readAllStandardOutput()).decode("utf-8", "replace")
        appareils = []
        for ligne in sortie.splitlines():
            ligne = ligne.strip()
            if ligne:
                identifiant, _, nom = ligne.partition(" ")
                appareils.append((identifiant, nom or identifiant))
        del code  # code d'erreur non exploitable ici : la sortie vide suffit
        if not appareils:
            QMessageBox.information(
                self,
                "Partage KDE Connect",
                "Aucun périphérique KDE Connect appairé et joignable.\n"
                "Associez un appareil depuis KDE Connect (icône dans la zone de notification).",
            )
            return
        if len(appareils) == 1:
            self._kde_partager(*appareils[0])
            return
        noms = [nom for _identifiant, nom in appareils]
        choix, valide = QInputDialog.getItem(self, "Partager via KDE Connect", "Périphérique :", noms, 0, False)
        if valide:
            self._kde_partager(appareils[noms.index(choix)][0], choix)

    def _kde_partager(self, identifiant: str, nom: str) -> None:
        self._kde_nom = nom
        self._kde_lancer(["--device", identifiant, "--share", self._kde_audio], self._kde_fin_partage)

    def _kde_fin_partage(self, code: int, _statut: object) -> None:
        nom = self._kde_nom
        if code == 0:
            QMessageBox.information(self, "KDE Connect", f"Fichier audio envoyé à « {nom} ».")
        else:
            QMessageBox.warning(
                self,
                "KDE Connect",
                f"Le partage avec « {nom} » a échoué (code {code}).\n"
                "Vérifiez que l'appareil est déverrouillé et que KDE Connect y est lancé.",
            )

    def _on_delete(self, entry_id: int) -> None:
        bouton = QMessageBox.question(
            self,
            "Supprimer la dictée ?",
            "Cette dictée et son fichier audio seront supprimées définitivement.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if bouton != QMessageBox.StandardButton.Yes:
            return
        if entry_id == self._playing_id:
            self._stop_play()
        # Rafraîchir dans tous les cas (resynchronise même si la suppression a échoué).
        self._client.fetch_bool("deleteEntry", (entry_id,), lambda _ok: self.refresh())  # type: ignore[union-attr]

    def hideEvent(self, event) -> None:  # noqa: ANN001, N802 — signature Qt
        super().hideEvent(event)
        # Fermer = masquer (la fenêtre est conservée) ; couper le son quand même.
        self._player.stop()
        self._playing_id = None
        # Sans ça, la carte garderait l'icône « pause » fantôme à la réouverture.
        self._maj_icone_lecture()
