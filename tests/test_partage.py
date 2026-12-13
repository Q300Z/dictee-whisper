"""Partage unifié : parsers, builders de commandes, fichiers et dialogue (offscreen).

Aucun processus réel n'est lancé : seuls des helpers purs et le widget
``DialoguePartage`` sont exercés (l'exécution des QProcess reste côté
``HistoryWindow``).
"""

import zipfile
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from dictee_whisper.ui.partage import (
    OUTILS_PARTAGE,
    DialoguePartage,
    commande_bluetooth,
    commande_kdeconnect,
    commande_mail,
    fichiers_a_transmettre,
    outils_partage_disponibles,
    parser_appareils_bluetooth,
    parser_appareils_kdeconnect,
)

# Sorties réelles observées sur la machine de dev (Pixel 9 Pro appairé).
SORTIE_KDECONNECT = "2f2386ce_c38d_4611_b036_8c9bc5d798ad Pixel 9 Pro\n"
SORTIE_BLUETOOTH = "Device FC:A8:9A:7C:74:AF SRS-XB30\nPPC-KDE: Malformed\n"


# -- Parsers -------------------------------------------------------------------- #


def test_parser_kdeconnect_nom_et_vide() -> None:
    assert parser_appareils_kdeconnect(SORTIE_KDECONNECT) == [("2f2386ce_c38d_4611_b036_8c9bc5d798ad", "Pixel 9 Pro")]
    # Nom vide → nom = identifiant ; lignes vides ignorées.
    assert parser_appareils_kdeconnect("a1b2c3d4_e5f6\n\n   \n") == [("a1b2c3d4_e5f6", "a1b2c3d4_e5f6")]


def test_parser_kdeconnect_nom_avec_espaces() -> None:
    sortie = "aaaaaaaa_bbbbbbbb Ordinateur de Laurent\ncccccccc_dddddddd\n"
    assert parser_appareils_kdeconnect(sortie) == [
        ("aaaaaaaa_bbbbbbbb", "Ordinateur de Laurent"),
        ("cccccccc_dddddddd", "cccccccc_dddddddd"),
    ]


def test_parser_kdeconnect_lignes_parasites_ignores() -> None:
    # Les avertissements/kdeconnect-cli et textes libres ne doivent pas devenir
    # des appareils sélectionnables.
    sortie = "Warning: some daemon message\nid1\naaaa_bbbb_device\n"
    assert parser_appareils_kdeconnect(sortie) == []


def test_parser_bluetooth_nom_avec_espaces_et_malformees() -> None:
    assert parser_appareils_bluetooth(SORTIE_BLUETOOTH) == [("FC:A8:9A:7C:74:AF", "SRS-XB30")]
    assert parser_appareils_bluetooth("Device AA:BB:CC:DD:EE:FF Mon JBL Haut-parleur\n") == [
        ("AA:BB:CC:DD:EE:FF", "Mon JBL Haut-parleur")
    ]
    # Lignes vides / malformées ignorées.
    assert parser_appareils_bluetooth("\nDevice seule\nDevice: deux\n") == []


# -- Builders de commandes ------------------------------------------------------ #


def test_commande_mail_un_fichier() -> None:
    fichiers = [Path("/tmp/a.txt")]
    assert commande_mail(fichiers, "Dictée du 13 décembre 2026") == [
        "xdg-email",
        "--subject",
        "Dictée du 13 décembre 2026",
        "--attach",
        "/tmp/a.txt",
    ]


def test_commande_mail_deux_fichiers() -> None:
    fichiers = [Path("/tmp/a.txt"), Path("/tmp/b.zip")]
    assert commande_mail(fichiers, "Sujet") == [
        "xdg-email",
        "--subject",
        "Sujet",
        "--attach",
        "/tmp/a.txt",
        "--attach",
        "/tmp/b.zip",
    ]


def test_commande_kdeconnect() -> None:
    assert commande_kdeconnect("abc123", Path("/tmp/a.wav")) == [
        "--device",
        "abc123",
        "--share",
        "/tmp/a.wav",
    ]


def test_commande_bluetooth() -> None:
    assert commande_bluetooth("FC:A8:9A:7C:74:AF", [Path("/tmp/a.wav"), Path("/tmp/b.txt")]) == [
        "--device",
        "FC:A8:9A:7C:74:AF",
        "/tmp/a.wav",
        "/tmp/b.txt",
    ]


# -- fichiers_a_transmettre ----------------------------------------------------- #


def test_fichiers_wav_passthrough(tmp_path: Path) -> None:
    audio = tmp_path / "dictée.wav"
    audio.write_bytes(b"RIFF....WAVE")
    assert fichiers_a_transmettre("wav", "texte", str(audio), tmp_path) == [audio]


def test_fichiers_wav_absent_leve_valueerror(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="audio"):
        fichiers_a_transmettre("wav", "texte", None, tmp_path)


def test_fichiers_txt_contenu_utf8(tmp_path: Path) -> None:
    fichiers = fichiers_a_transmettre("txt", "Ééè à ç « ü »", None, tmp_path)
    assert len(fichiers) == 1
    assert fichiers[0].parent == tmp_path
    assert fichiers[0].read_text(encoding="utf-8") == "Ééè à ç « ü »"


def test_fichiers_zip_contient_wav_et_txt(tmp_path: Path) -> None:
    audio = tmp_path / "source.wav"
    audio.write_bytes(b"RIFFxxxxWAVEdata")
    fichiers = fichiers_a_transmettre("zip", "Bonjour", str(audio), tmp_path)
    assert len(fichiers) == 1
    assert fichiers[0].suffix == ".zip"
    with zipfile.ZipFile(fichiers[0]) as archive:
        noms = set(archive.namelist())
        assert noms == {"source.wav", "transcription.txt"}
        assert archive.read("transcription.txt").decode("utf-8") == "Bonjour"
        assert archive.read("source.wav") == b"RIFFxxxxWAVEdata"


def test_fichiers_zip_sans_audio_leve_valueerror(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        fichiers_a_transmettre("zip", "texte", None, tmp_path)


def test_fichiers_zip_audio_disparu_pas_d_orphelin(tmp_path: Path) -> None:
    # L'audio est vérifié AVANT l'écriture du .txt : en cas d'échec, aucun
    # fichier temporaire ne traîne dans le dossier.
    audio_manquant = tmp_path / "disparu.wav"
    with pytest.raises(ValueError):
        fichiers_a_transmettre("zip", "texte", str(audio_manquant), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_fichiers_wav_inexistant_leve_valueerror(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="n'existe plus"):
        fichiers_a_transmettre("wav", "texte", str(tmp_path / "absent.wav"), tmp_path)


def test_outils_partage_disponibles_which_ininjectable() -> None:
    # Aucun processus réel : `which` factice. Seuls kdeconnect-cli et bluetoothctl
    # sont « installés » ; blueman-sendto et xdg-email absents.
    presents = {"kdeconnect-cli", "bluetoothctl"}
    resultat = outils_partage_disponibles(which=lambda nom: "/usr/bin/x" if nom in presents else None)
    assert resultat == {
        "kdeconnect-cli": True,
        "blueman-sendto": False,
        "bluetoothctl": True,
        "xdg-email": False,
    }
    # Couverture : chaque outil de partage a bien une clé (dégradation propre
    # par clé, jamais KeyError côté appelant).
    assert set(resultat) == set(OUTILS_PARTAGE)


def test_fichiers_contenu_inconnu(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        fichiers_a_transmettre("pdf", "texte", None, tmp_path)


# -- DialoguePartage (offscreen, aucun processus) -------------------------------- #


def test_dialogue_defauts_avec_audio() -> None:
    dialogue = DialoguePartage("texte", "/tmp/a.wav")
    assert dialogue._rb_zip.isChecked()  # noqa: SLF001
    assert dialogue._rb_wav.isEnabled()  # noqa: SLF001
    assert dialogue._rb_zip.isEnabled()  # noqa: SLF001
    # Destinations initiales : fichier, mail, puis deux entrées de détection désactivées.
    combo = dialogue._dest  # noqa: SLF001
    assert combo.count() == 4
    assert combo.itemText(0) == "Fichier… (export)"
    assert combo.itemText(1) == "Mail"
    assert not combo.model().item(2, 0).flags() & Qt.ItemFlag.ItemIsEnabled
    assert not combo.model().item(3, 0).flags() & Qt.ItemFlag.ItemIsEnabled
    assert dialogue.destination() == ("fichier",)


def test_dialogue_defauts_sans_audio() -> None:
    dialogue = DialoguePartage("texte", None)
    assert dialogue._rb_txt.isChecked()  # noqa: SLF001
    assert not dialogue._rb_wav.isEnabled()  # noqa: SLF001
    assert not dialogue._rb_zip.isEnabled()  # noqa: SLF001


def test_dialogue_definir_appareils_presents() -> None:
    dialogue = DialoguePartage("texte", "/tmp/a.wav")
    dialogue.definir_appareils(
        [("id1", "Pixel 9 Pro")],
        [("FC:A8:9A:7C:74:AF", "SRS-XB30")],
        kde_dispo=True,
        bt_outil_dispo=True,
    )
    combo = dialogue._dest  # noqa: SLF001
    assert combo.count() == 4
    assert combo.itemText(2) == "KDE Connect : Pixel 9 Pro"
    assert combo.itemText(3) == "Bluetooth : SRS-XB30"
    combo.setCurrentIndex(2)
    assert dialogue.destination() == ("kde", "id1", "Pixel 9 Pro")
    combo.setCurrentIndex(3)
    assert dialogue.destination() == ("bt", "FC:A8:9A:7C:74:AF", "SRS-XB30")


def test_dialogue_definir_appareils_outil_absent() -> None:
    dialogue = DialoguePartage("texte", "/tmp/a.wav")
    dialogue.definir_appareils([], [], kde_dispo=False, bt_outil_dispo=False)
    combo = dialogue._dest  # noqa: SLF001
    assert combo.count() == 4
    assert combo.itemText(2) == "KDE Connect : installez le paquet kdeconnect"
    assert combo.itemText(3) == "Bluetooth : installez le paquet blueman"
    # Entrées désactivées : impossible à sélectionner.
    assert not combo.model().item(2, 0).flags() & Qt.ItemFlag.ItemIsEnabled
    assert not combo.model().item(3, 0).flags() & Qt.ItemFlag.ItemIsEnabled


def test_dialogue_definir_appareils_liste_vide() -> None:
    dialogue = DialoguePartage("texte", "/tmp/a.wav")
    dialogue.definir_appareils([], [], kde_dispo=True, bt_outil_dispo=True)
    combo = dialogue._dest  # noqa: SLF001
    assert combo.count() == 4
    assert combo.itemText(2) == "KDE Connect : aucun appareil appairé"
    assert combo.itemText(3) == "Bluetooth : aucun appareil appairé"
    assert not combo.model().item(2, 0).flags() & Qt.ItemFlag.ItemIsEnabled


def test_dialogue_definir_appareils_appel_double_idempotent() -> None:
    # Deux appels consécutifs (fin détection KDE puis fin détection Bluetooth) :
    # les vraies entrées ne doivent pas être retirées par le second appel, et la
    # sélection utilisateur doit être restaurée quand la destination existe toujours.
    dialogue = DialoguePartage("texte", "/tmp/a.wav")
    dialogue.definir_appareils([("aaaaaaaa_bbbbbbbb", "Pixel 9 Pro")], [], kde_dispo=True, bt_outil_dispo=False)
    combo = dialogue._dest  # noqa: SLF001
    combo.setCurrentIndex(2)  # KDE Connect : Pixel 9 Pro
    # Second appel : la détection Bluetooth complète remplace l'entrée « installez… ».
    dialogue.definir_appareils(
        [("aaaaaaaa_bbbbbbbb", "Pixel 9 Pro")],
        [("FC:A8:9A:7C:74:AF", "SRS-XB30")],
        kde_dispo=True,
        bt_outil_dispo=True,
    )
    assert combo.count() == 4  # 2 statiques + 1 KDE + 1 BT (pas d'accumulation)
    assert combo.itemText(2) == "KDE Connect : Pixel 9 Pro"
    assert combo.itemText(3) == "Bluetooth : SRS-XB30"
    # Sélection restaurée : la destination KDE existe toujours.
    assert dialogue.destination() == ("kde", "aaaaaaaa_bbbbbbbb", "Pixel 9 Pro")


def test_dialogue_destination_repli_sur_fichier() -> None:
    # Aucune donnée valide (entrée de détection) : repli défensif sur l'export.
    dialogue = DialoguePartage("texte", None)
    combo = dialogue._dest  # noqa: SLF001
    combo.setItemData(0, None)  # simule une entrée sans donnée exploitable
    assert dialogue.destination() == ("fichier",)


def test_dialogue_acceptation_emet_confirme() -> None:
    dialogue = DialoguePartage("texte", "/tmp/a.wav")
    dialogue.definir_appareils([("id1", "Pixel 9 Pro")], [], kde_dispo=True, bt_outil_dispo=False)
    captured: list[tuple[str, tuple]] = []
    dialogue.confirme.connect(lambda contenu, dest: captured.append((contenu, dest)))
    combo = dialogue._dest  # noqa: SLF001
    combo.setCurrentIndex(2)  # KDE Connect : Pixel 9 Pro
    dialogue._rb_wav.setChecked(True)  # noqa: SLF001
    dialogue._accepter()  # noqa: SLF001
    assert captured == [("wav", ("kde", "id1", "Pixel 9 Pro"))]


def test_dialogue_acceptation_par_defaut() -> None:
    dialogue = DialoguePartage("texte", "/tmp/a.wav")
    captured: list[tuple[str, tuple]] = []
    dialogue.confirme.connect(lambda contenu, dest: captured.append((contenu, dest)))
    dialogue._accepter()  # noqa: SLF001
    assert captured == [("zip", ("fichier",))]
