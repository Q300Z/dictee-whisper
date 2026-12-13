"""Partage unifié des dictées : contenu (audio, texte, les deux) et destination.

Destinations prises en charge : appareil KDE Connect (``kdeconnect-cli``),
appareil Bluetooth (``blueman-sendto``), client mail (``xdg-email``) ou fichier
(export classique via ``QFileDialog``, géré côté ``HistoryWindow``).

Ce module ne lance AUCUN processus : les helpers purs (parsers, builders de
commandes, préparation des fichiers) sont testables sans GUI, et le
``DialoguePartage`` ne fait qu'émettre ``confirme(contenu, destination)`` —
c'est ``HistoryWindow`` qui exécute les ``QProcess`` asynchrones.
"""

from __future__ import annotations

import re
import shutil
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QLabel,
    QRadioButton,
    QVBoxLayout,
)

# -- Helpers purs --------------------------------------------------------------- #

# Identifiant kdeconnect-cli : hexadécimal avec underscores/tirets (« 2f2386ce_c38d_… »).
# Sert à rejeter les lignes parasites de la sortie (avertissements, textes libres).
_ID_KDECONNECT = re.compile(r"^[0-9a-f][0-9a-f_-]{7,}$", re.IGNORECASE)

# Outils externes utilisés pour les destinations de partage. Leur absence est
# gérée par dégradation (entrée désactivée + message d'aide), jamais plantage.
OUTILS_PARTAGE: tuple[str, ...] = (
    "kdeconnect-cli",  # destinations « appareil KDE Connect »
    "blueman-sendto",  # destinations « appareil Bluetooth » (envoi)
    "bluetoothctl",  # liste locale des appareils Bluetooth appairés
    "xdg-email",  # destination « client mail »
)


def outils_partage_disponibles(
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, bool]:
    """Détecte la présence des outils externes de partage (une clé par outil).

    ``which`` est injectable pour les tests (aucun processus réel n'est lancé).
    Ce point central remplace les ``shutil.which`` éparpillés et servira de
    base à une abstraction plateforme ultérieure (Windows : partage système ;
    Android : intents natifs — voir PORTABILITE.md §3.4).
    """
    return {outil: which(outil) is not None for outil in OUTILS_PARTAGE}


def parser_appareils_kdeconnect(sortie: str) -> list[tuple[str, str]]:
    """Parse ``kdeconnect-cli --list-available --id-name-only`` (« <id> <nom> »).

    Le nom est coupé sur le premier espace ; un nom vide devient identique à
    l'identifiant ; les lignes vides ou parasites (identifiant invalide) sont
    ignorées.
    """
    appareils: list[tuple[str, str]] = []
    for ligne in sortie.splitlines():
        ligne = ligne.strip()
        if not ligne:
            continue
        identifiant, _, nom = ligne.partition(" ")
        if not _ID_KDECONNECT.match(identifiant):
            continue  # ligne parasite (avertissement, texte libre…)
        appareils.append((identifiant, nom or identifiant))
    return appareils


def parser_appareils_bluetooth(sortie: str) -> list[tuple[str, str]]:
    """Parse ``bluetoothctl devices`` (« Device <MAC> <Nom> », nom avec espaces).

    Les lignes malformées (moins de trois champs ou ne commençant pas par
    « Device ») sont ignorées.
    """
    appareils: list[tuple[str, str]] = []
    for ligne in sortie.splitlines():
        ligne = ligne.strip()
        if not ligne:
            continue
        champs = ligne.split(maxsplit=2)
        if len(champs) < 3 or champs[0] != "Device":
            continue
        appareils.append((champs[1], champs[2]))
    return appareils


def fichiers_a_transmettre(contenu: str, texte: str, audio: str | None, dossier: Path) -> list[Path]:
    """Prépare les fichiers à transmettre selon le contenu choisi.

    ``contenu`` ∈ {"wav", "txt", "zip"} ; ``dossier`` est un dossier temporaire
    créé par l'appelant, qui en reste propriétaire (nettoyage à sa charge).

    - wav → [chemin de l'audio] (ValueError si absent) ;
    - txt → fichier temporaire ``dictee-<suffixe>.txt`` encodé UTF-8 ;
    - zip → archive ``dictee-<suffixe>.zip`` contenant le wav et le txt.
    """
    if contenu == "wav":
        if not audio:
            msg = "Partage audio impossible : aucun fichier audio associé à cette dictée."
            raise ValueError(msg)
        if not Path(audio).exists():
            msg = "Partage audio impossible : le fichier audio de cette dictée n'existe plus."
            raise ValueError(msg)
        return [Path(audio)]

    # Pour le zip, l'audio est vérifié AVANT d'écrire le .txt : sinon un échec
    # de l'archive laisserait un fichier temporaire orphelin dans le dossier.
    if contenu == "zip" and (not audio or not Path(audio).exists()):
        msg = "Partage audio + transcription impossible : le fichier audio de cette dictée est absent."
        raise ValueError(msg)

    suffixe = uuid.uuid4().hex[:8]
    chemin_txt = dossier / f"dictee-{suffixe}.txt"
    chemin_txt.write_text(texte, encoding="utf-8")

    if contenu == "txt":
        return [chemin_txt]
    if contenu == "zip":
        chemin_zip = dossier / f"dictee-{suffixe}.zip"
        try:
            with zipfile.ZipFile(chemin_zip, "w") as archive:
                archive.write(audio, arcname=Path(audio).name, compress_type=zipfile.ZIP_STORED)
                archive.write(chemin_txt, arcname="transcription.txt", compress_type=zipfile.ZIP_DEFLATED)
        except OSError:
            chemin_txt.unlink(missing_ok=True)  # pas de .txt orphelin en cas d'échec
            raise
        return [chemin_zip]
    msg = f"Contenu de partage inconnu : {contenu!r} (attendu : wav, txt ou zip)."
    raise ValueError(msg)


def commande_mail(fichiers: list[Path], sujet: str) -> list[str]:
    """Commande xdg-email : un couple « --attach fichier » par fichier, plus le sujet."""
    commande = ["xdg-email", "--subject", sujet]
    for fichier in fichiers:
        commande += ["--attach", str(fichier)]
    return commande


def commande_kdeconnect(identifiant: str, fichier: Path) -> list[str]:
    """Arguments kdeconnect-cli pour partager UN fichier avec un appareil donné."""
    return ["--device", identifiant, "--share", str(fichier)]


def commande_bluetooth(mac: str, fichiers: list[Path]) -> list[str]:
    """Arguments blueman-sendto : « --device <MAC> » suivi des fichiers."""
    commande = ["--device", mac]
    commande += [str(fichier) for fichier in fichiers]
    return commande


# -- Dialogue ------------------------------------------------------------------ #


class DialoguePartage(QDialog):
    """Dialogue « Partager la dictée » : choix du contenu puis de la destination.

    N'ouvre aucun processus : à l'acceptation il émet ``confirme(contenu,
    destination)`` où ``contenu`` ∈ {"wav", "txt", "zip"} et ``destination``
    ∈ ("fichier",) | ("mail",) | ("kde", id, nom) | ("bt", mac, nom).
    """

    confirme = Signal(str, tuple)

    def __init__(self, texte: str, audio: str | None, parent=None) -> None:  # noqa: ANN001 — signature Qt
        super().__init__(parent)
        self.setWindowTitle("Partager la dictée")
        self._audio = audio or None

        disposition = QVBoxLayout(self)
        disposition.setContentsMargins(16, 16, 16, 12)
        disposition.setSpacing(10)

        # -- Contenu ---------------------------------------------------------- #
        groupe_contenu = QGroupBox("Contenu")
        grille = QGridLayout(groupe_contenu)
        grille.setContentsMargins(10, 8, 10, 8)
        self._rb_wav = QRadioButton("Audio (.wav)")
        self._rb_txt = QRadioButton("Transcription (.txt)")
        self._rb_zip = QRadioButton("Audio + transcription (.zip)")
        if self._audio is None:
            # Sans audio, seuls le texte et l'export de transcription sont utiles.
            self._rb_wav.setEnabled(False)
            self._rb_zip.setEnabled(False)
        boutons_contenu = QButtonGroup(self)
        for index, bouton in enumerate((self._rb_wav, self._rb_txt, self._rb_zip)):
            grille.addWidget(bouton, index // 2, index % 2)
            boutons_contenu.addButton(bouton)
        # Défaut : tout regrouper si l'audio existe, sinon la transcription seule.
        self._rb_zip.setChecked(self._audio is not None)
        if self._audio is None:
            self._rb_txt.setChecked(True)
        disposition.addWidget(groupe_contenu)

        # -- Destination ------------------------------------------------------ #
        groupe_destination = QGroupBox("Destination")
        grille_dest = QGridLayout(groupe_destination)
        grille_dest.setContentsMargins(10, 8, 10, 8)
        grille_dest.addWidget(QLabel("Transférer vers :"), 0, 0)
        self._dest = QComboBox()
        self._dest.addItem("Fichier… (export)", ("fichier",))
        self._dest.addItem("Mail", ("mail",))
        # Emplacements de détection (désactivés) : ils seront remplacés par les
        # vrais appareils via definir_appareils() dès les QProcess terminés.
        self._dest.addItem("KDE Connect : détection…", None)
        self._dest.addItem("Bluetooth : détection…", None)
        modele = self._dest.model()
        modele.item(self._dest.count() - 2, 0).setEnabled(False)
        modele.item(self._dest.count() - 1, 0).setEnabled(False)
        grille_dest.addWidget(self._dest, 1, 0)
        disposition.addWidget(groupe_destination)

        # -- Boutons ---------------------------------------------------------- #
        boites = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        boites.button(QDialogButtonBox.StandardButton.Ok).setText("Partager")
        boites.accepted.connect(self._accepter)
        boites.rejected.connect(self.reject)
        disposition.addWidget(boites)

    def _contenu(self) -> str:
        if self._rb_wav.isChecked():
            return "wav"
        if self._rb_txt.isChecked():
            return "txt"
        return "zip"

    def destination(self) -> tuple:
        """Tuple de la destination sélectionnée (voir la doc de la classe)."""
        donnee = self._dest.currentData()
        if donnee is None:
            # Aucune destination réelle sélectionnée (entrée de détection) :
            # ne devrait pas arriver (entrées désactivées), repli sur l'export.
            return ("fichier",)
        return tuple(donnee)  # type: ignore[arg-type]

    def definir_appareils(
        self,
        appareils_kde: list[tuple[str, str]],
        appareils_bt: list[tuple[str, str]],
        kde_dispo: bool,
        bt_outil_dispo: bool,
    ) -> None:
        """Remplit les entrées d'appareils KDE Connect et Bluetooth du combo.

        Si l'outil d'envoi est absent, une entrée désactivée l'explique ; si la
        liste est vide alors que l'outil est disponible, l'entrée « aucun
        appareil appairé » (désactivée) prend le relais.

        La méthode est idempotente : elle reconstruit entièrement les entrées
        dynamiques (appelable une fois par détection terminée) et restaure la
        sélection utilisateur si la destination correspondante existe toujours.
        """
        modele = self._dest.model()
        # Mémorise la sélection courante : elle sera restaurée si la même
        # destination existe encore après reconstruction.
        selection = self._dest.currentData()
        # Reconstruction complète et idempotente : on retire TOUTES les lignes
        # dynamiques (les deux entrées statiques « Fichier… » et « Mail » sont
        # en indices 0 et 1) puis on réajoute les groupes d'appareils. Appelable
        # plusieurs fois (fin de chaque détection) sans toucher aux vraies entrées.
        modele.removeRows(2, self._dest.count() - 2)
        self._ajouter_groupe_appareils("KDE Connect", "kdeconnect", "kde", appareils_kde, kde_dispo)
        self._ajouter_groupe_appareils("Bluetooth", "blueman", "bt", appareils_bt, bt_outil_dispo)
        # Restaure la sélection si possible (sinon : première entrée valide).
        if selection is not None:
            for index in range(self._dest.count()):
                if self._dest.itemData(index) == selection:
                    self._dest.setCurrentIndex(index)
                    break

    def _ajouter_groupe_appareils(
        self,
        prefixe: str,
        paquet: str,
        cle: str,
        appareils: list[tuple[str, str]],
        outil_dispo: bool,
    ) -> None:
        """Ajoute les entrées combo d'une famille d'appareils (ou son message d'état)."""
        if not outil_dispo:
            self._ajouter_entree_desactivee(f"{prefixe} : installez le paquet {paquet}")
            return
        if not appareils:
            self._ajouter_entree_desactivee(f"{prefixe} : aucun appareil appairé")
            return
        for identifiant, nom in appareils:
            self._dest.addItem(f"{prefixe} : {nom}", (cle, identifiant, nom))

    def _ajouter_entree_desactivee(self, libelle: str) -> None:
        self._dest.addItem(libelle, None)
        modele = self._dest.model()
        modele.item(self._dest.count() - 1, 0).setEnabled(False)

    def _accepter(self) -> None:
        self.confirme.emit(self._contenu(), self.destination())
        self.accept()
