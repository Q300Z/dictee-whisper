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

import html
import logging
import shutil
import wave
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QLocale, QProcess, QRectF, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QMouseEvent, QPainter, QPaintEvent, QPalette, QTextCharFormat, QTextCursor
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
from dictee_whisper.ui import icons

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


def detect_speech_intervals_wav(audio_path: str | Path, duration_s: float = 0.0) -> list[dict[str, object]]:
    """Détecte les plages de parole dans un WAV PCM 16 bits (repli pour anciens enregistrements)."""
    chemin = Path(audio_path)
    if not chemin.is_file():
        return []
    try:
        with wave.open(str(chemin), "rb") as wav:
            rate = wav.getframerate()
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            nframes = wav.getnframes()
            if rate <= 0 or channels <= 0 or width != 2 or nframes <= 0:
                return []
            brut = wav.readframes(nframes)
    except (OSError, wave.Error):
        return []

    samples = np.frombuffer(brut, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        usable = (samples.size // channels) * channels
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    if samples.size == 0:
        return []

    block = max(1, int(rate * 0.05))
    nb_blocks = samples.size // block
    if nb_blocks == 0:
        return []
    rms = np.sqrt(np.mean(samples[: nb_blocks * block].reshape(nb_blocks, block) ** 2, axis=1))
    peak = float(np.max(rms))
    if peak < 0.015:
        return []
    threshold = max(0.015, 0.18 * peak)
    actifs = rms >= threshold

    bruts: list[tuple[float, float]] = []
    debut: int | None = None
    for idx, flag in enumerate(actifs):
        if flag and debut is None:
            debut = idx
        elif not flag and debut is not None:
            bruts.append((debut * 0.05, idx * 0.05))
            debut = None
    if debut is not None:
        bruts.append((debut * 0.05, nb_blocks * 0.05))
    if not bruts:
        return []

    fusionnes: list[list[float]] = [[bruts[0][0], bruts[0][1]]]
    for s, e in bruts[1:]:
        if s - fusionnes[-1][1] < 0.25:
            fusionnes[-1][1] = e
        else:
            fusionnes.append([s, e])

    max_dur = duration_s if duration_s > 0 else (samples.size / rate)
    return [{"start": round(s, 2), "end": round(min(e, max_dur), 2), "text": ""} for s, e in fusionnes]


def extract_waveform_peaks(audio_path: str | Path, num_bars: int = 96) -> list[float]:
    """Extrait ``num_bars`` amplitudes RMS normalisées [0, 1] depuis un fichier WAV PCM 16 bits."""
    if num_bars <= 0:
        return []
    chemin = Path(audio_path)
    if not chemin.is_file():
        return []
    try:
        with wave.open(str(chemin), "rb") as wav:
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            nframes = wav.getnframes()
            if channels <= 0 or width != 2 or nframes <= 0:
                return []
            brut = wav.readframes(nframes)
    except (OSError, wave.Error):
        return []

    samples = np.frombuffer(brut, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        usable = (samples.size // channels) * channels
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    if samples.size == 0:
        return []

    chunks = np.array_split(samples, num_bars)
    rms = np.array([float(np.sqrt(np.mean(c**2))) if c.size else 0.0 for c in chunks], dtype=np.float32)
    peak = float(np.max(rms))
    if peak <= 1e-6:
        return [0.0] * num_bars
    norm = np.clip(rms / peak, 0.0, 1.0) ** 0.6
    return [round(float(v), 3) for v in norm]


def build_segment_spans(texte: str, segments: list[dict[str, object]]) -> list[tuple[float, float, int, int]]:
    """Associe chaque segment horodaté à sa plage de caractères dans le texte normalisé."""
    norm = " ".join(texte.split())
    if not norm or not segments:
        return []

    has_text = any(str(seg.get("text", "")).strip() for seg in segments)
    spans: list[tuple[float, float, int, int]] = []
    if has_text:
        cursor = 0
        norm_lower = norm.lower()
        for seg in segments:
            start = float(seg.get("start", 0.0))  # type: ignore[arg-type]
            end = max(start, float(seg.get("end", start)))  # type: ignore[arg-type]
            seg_txt = " ".join(str(seg.get("text", "")).split())
            if not seg_txt:
                continue
            pos = norm.find(seg_txt, cursor)
            if pos < 0:
                pos = norm_lower.find(seg_txt.lower(), cursor)
            if pos >= 0:
                spans.append((start, end, pos, pos + len(seg_txt)))
                cursor = pos + len(seg_txt)
        return spans

    # Repli sans texte par segment : répartition proportionnelle sur la durée des plages.
    durs = [max(0.05, float(seg.get("end", 0.0)) - float(seg.get("start", 0.0))) for seg in segments]  # type: ignore[arg-type]
    total_dur = sum(durs)
    total_chars = len(norm)
    acc = 0.0
    for seg, dur in zip(segments, durs, strict=False):
        start = float(seg.get("start", 0.0))  # type: ignore[arg-type]
        end = max(start, float(seg.get("end", start)))  # type: ignore[arg-type]
        c0 = int(round((acc / total_dur) * total_chars))
        acc += dur
        c1 = int(round((acc / total_dur) * total_chars))
        if c1 > c0:
            spans.append((start, end, c0, c1))
    return spans


def highlight_summary_html(
    texte: str,
    char_start: int,
    char_end: int,
    bg_hex: str,
    fg_hex: str,
    max_len: int = 240,
) -> str:
    """Construit un extrait HTML sécurisé avec le passage ``[char_start, char_end)`` surligné."""
    norm = " ".join(texte.split())
    if not norm:
        return ""
    c0 = max(0, min(char_start, len(norm)))
    c1 = max(c0, min(char_end, len(norm)))

    if len(norm) <= max_len or c1 <= max_len:
        win_start = 0
        win_end = min(len(norm), max_len)
    else:
        center = (c0 + c1) // 2
        win_start = max(0, center - max_len // 2)
        win_end = min(len(norm), win_start + max_len)
        if win_end - win_start < max_len:
            win_start = max(0, win_end - max_len)

    prefix = "…" if win_start > 0 else ""
    suffix = "…" if win_end < len(norm) else ""
    s0 = max(win_start, c0)
    s1 = min(win_end, c1)

    avant = html.escape(norm[win_start:s0])
    cible = html.escape(norm[s0:s1])
    apres = html.escape(norm[s1:win_end])
    if cible:
        return f'{prefix}{avant}<span style="background-color:{bg_hex}; color:{fg_hex};">{cible}</span>{apres}{suffix}'
    return f"{prefix}{html.escape(norm[win_start:win_end])}{suffix}"


class _AudioSeekBar(QWidget):
    """Barre de progression interactive avec zones de paroles surlignées et survol."""

    seekRequested = Signal(int)
    segmentHovered = Signal(int)
    hoverTimeChanged = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(36)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._duration_ms = 0
        self._position_ms = 0
        self._segments: list[tuple[float, float, str]] = []
        self._peaks: list[float] = []
        self._hovered_idx = -1
        self._hover_ratio = -1.0
        self._dragging = False

    def set_duration_ms(self, ms: int) -> None:
        self._duration_ms = max(0, ms)
        self.update()

    def set_position_ms(self, ms: int) -> None:
        self._position_ms = max(0, ms)
        self.update()

    def set_segments(self, segments: list[dict[str, object]]) -> None:
        parsed: list[tuple[float, float, str]] = []
        for seg in segments:
            start = float(seg.get("start", 0.0))  # type: ignore[arg-type]
            end = max(start, float(seg.get("end", start)))  # type: ignore[arg-type]
            parsed.append((start, end, str(seg.get("text", "")).strip()))
        self._segments = parsed
        self.update()

    def set_peaks(self, peaks: list[float]) -> None:
        self._peaks = [max(0.0, min(1.0, float(v))) for v in peaks]
        self.update()

    def _bar_amplitude(self, bar_idx: int, total_bars: int, t_s: float) -> float:
        if self._peaks:
            idx = min(len(self._peaks) - 1, int(bar_idx * len(self._peaks) / max(1, total_bars)))
            return self._peaks[idx]
        if self._segments and t_s >= 0:
            return 0.65 if self._find_segment(t_s) >= 0 else 0.15
        return 0.35

    def _ratio_to_ms(self, x: float) -> int:
        if self._duration_ms <= 0 or self.width() <= 0:
            return 0
        ratio = max(0.0, min(1.0, x / self.width()))
        return int(round(ratio * self._duration_ms))

    def _find_segment(self, t_s: float) -> int:
        best_idx = -1
        best_dist = float("inf")
        for idx, (s, e, _txt) in enumerate(self._segments):
            if s - 0.25 <= t_s <= e + 0.25:
                center = (s + e) / 2.0
                dist = abs(t_s - center)
                if dist < best_dist:
                    best_dist = dist
                    best_idx = idx
        return best_idx

    def _update_hover(self, x: float) -> None:
        w = max(1, self.width())
        ratio = max(0.0, min(1.0, x / w))
        self._hover_ratio = ratio
        dur_s = self._duration_ms / 1000.0
        t_s = ratio * dur_s if dur_s > 0 else -1.0
        idx = self._find_segment(t_s) if t_s >= 0 else -1
        if idx != self._hovered_idx:
            self._hovered_idx = idx
            self.segmentHovered.emit(idx)
        self.hoverTimeChanged.emit(t_s)
        if t_s >= 0:
            tip = _fmt_duree(t_s)
            if 0 <= idx < len(self._segments) and self._segments[idx][2]:
                tip = f"{tip} — {self._segments[idx][2]}"
            self.setToolTip(tip)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            pos_ms = self._ratio_to_ms(event.position().x())
            self._position_ms = pos_ms
            self.seekRequested.emit(pos_ms)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        x = event.position().x()
        self._update_hover(x)
        if self._dragging:
            pos_ms = self._ratio_to_ms(x)
            self._position_ms = pos_ms
            self.seekRequested.emit(pos_ms)
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        self._hover_ratio = -1.0
        if self._hovered_idx != -1:
            self._hovered_idx = -1
            self.segmentHovered.emit(-1)
        self.hoverTimeChanged.emit(-1.0)
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        if w <= 0 or h <= 0:
            p.end()
            return

        pal = self.palette()
        accent = QColor(pal.color(QPalette.ColorRole.Highlight))
        idle = QColor(pal.color(QPalette.ColorRole.Mid))
        p.setPen(Qt.PenStyle.NoPen)

        step = 5.0
        bar_w = 3.0
        total_bars = max(1, int(w // step))
        offset_x = (w - (total_bars * step - (step - bar_w))) / 2.0
        dur_s = self._duration_ms / 1000.0
        prog = max(0.0, min(1.0, self._position_ms / self._duration_ms)) if self._duration_ms > 0 else 0.0

        for i in range(total_bars):
            ratio = (i + 0.5) / total_bars
            t_s = ratio * dur_s if dur_s > 0 else -1.0
            amp = self._bar_amplitude(i, total_bars, t_s)
            bar_h = max(4.0, amp * (h - 8.0))
            bx = offset_x + i * step
            by = (h - bar_h) / 2.0

            is_played = self._duration_ms > 0 and ratio <= prog
            seg_idx = self._find_segment(t_s) if (dur_s > 0 and self._segments) else -1
            in_speech = seg_idx >= 0
            is_hovered_seg = seg_idx >= 0 and seg_idx == self._hovered_idx

            if is_hovered_seg:
                col = QColor(accent)
                col.setAlpha(235)
            elif is_played:
                col = QColor(accent)
                col.setAlpha(230 if (in_speech or not self._segments) else 110)
            elif in_speech:
                col = QColor(accent)
                col.setAlpha(115)
            else:
                col = QColor(idle)
                col.setAlpha(75)

            p.setBrush(col)
            p.drawRoundedRect(QRectF(bx, by, bar_w, bar_h), 1.5, 1.5)

        if self._duration_ms > 0:
            px = max(1.0, min(w - 1.0, prog * w))
            p.setBrush(accent)
            p.drawRoundedRect(QRectF(px - 1.0, 2.0, 2.0, h - 4.0), 1.0, 1.0)

        if 0.0 <= self._hover_ratio <= 1.0:
            hx = self._hover_ratio * w
            repere = QColor(pal.color(QPalette.ColorRole.Text))
            repere.setAlpha(150)
            p.setBrush(repere)
            p.drawRect(QRectF(hx - 0.5, 2.0, 1.0, h - 4.0))
        p.end()


class _Ligne(QFrame):
    """Fine ligne de séparation entre deux entrées (maquette : « divide-y »)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.HLine)
        self.setFrameShadow(QFrame.Shadow.Plain)
        self.setFixedHeight(1)


class _EntryCard(QFrame):
    """Carte d'une entrée : texte dépliable, barre lecteur audio, méta-données, actions."""

    copyRequested = Signal(int, str)
    playRequested = Signal(int, str)  # id, chemin audio
    seekRequested = Signal(int, int)  # id, position ms
    deleteRequested = Signal(int)
    exportRequested = Signal(int, str, str, str)  # id, format (txt/wav/zip), texte, audio
    shareRequested = Signal(int, str)  # id, chemin audio (KDE Connect)

    def __init__(self, entry: list, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entry = entry
        entry_id, _date_iso, duree_s, texte, _modele, octets, audio = entry[:7]
        raw_segments = entry[7] if len(entry) > 7 and isinstance(entry[7], list) else []
        self._raw_text = str(texte)
        self._duree_s = float(duree_s)
        self._audio_path = str(audio)
        self._segments: list[dict[str, object]] = list(raw_segments)
        self._speech_checked = bool(self._segments)
        self._peaks_loaded = False
        self._spans = build_segment_spans(self._raw_text, self._segments)
        self._hovered_idx = -1
        self._hover_t_s = -1.0

        self.setObjectName("entryCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        self._texte = QLabel(_extrait(self._raw_text))  # extrait tronqué ; copie = texte complet
        self._texte.setTextFormat(Qt.TextFormat.PlainText)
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
        self._plein.setPlainText(self._raw_text)
        self._plein.setToolTip("Transcription complète (sélectionnable)")
        self._plein.setMaximumHeight(280)  # au-delà : défilement interne à la carte
        self._plein.setVisible(False)
        layout.addWidget(self._plein)

        # Barre lecteur audio (affichée pendant la lecture/pause de cette entrée).
        self._player_bar = QWidget()
        pb_layout = QHBoxLayout(self._player_bar)
        pb_layout.setContentsMargins(0, 2, 0, 2)
        pb_layout.setSpacing(8)
        self._lbl_pos = QLabel("00:00")
        self._seek_bar = _AudioSeekBar()
        self._seek_bar.set_duration_ms(int(round(self._duree_s * 1000)))
        self._seek_bar.set_segments(self._segments)
        self._seek_bar.seekRequested.connect(lambda ms: self.seekRequested.emit(entry_id, ms))
        self._seek_bar.segmentHovered.connect(self._on_segment_hovered)
        self._seek_bar.hoverTimeChanged.connect(self._on_hover_time)
        self._lbl_dur = QLabel(_fmt_duree(self._duree_s))
        pb_layout.addWidget(self._lbl_pos)
        pb_layout.addWidget(self._seek_bar, 1)
        pb_layout.addWidget(self._lbl_dur)
        self._player_bar.setVisible(False)
        layout.addWidget(self._player_bar)

        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.setInterval(1200)
        self._copy_timer.timeout.connect(lambda: self._bouton_copier.setIcon(QIcon.fromTheme("edit-copy")))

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
        self.setPlaybackState(actif, actif)

    def setPlaybackState(self, active: bool, playing: bool) -> None:  # noqa: N802
        """Affiche la barre lecteur quand la carte est active et ajuste Play/Pause."""
        if active and not self._speech_checked and self._audio_path:
            self._speech_checked = True
            self._segments = detect_speech_intervals_wav(self._audio_path, self._duree_s)
            self._spans = build_segment_spans(self._raw_text, self._segments)
            self._seek_bar.set_segments(self._segments)
        if active and not self._peaks_loaded and self._audio_path:
            self._peaks_loaded = True
            self._seek_bar.set_peaks(extract_waveform_peaks(self._audio_path))
        self._player_bar.setVisible(active)
        if not active:
            self._on_hover_time(-1.0)
        self._bouton_lire.setIcon(QIcon.fromTheme("media-playback-pause" if playing else "media-playback-start"))
        self._bouton_lire.setToolTip("Pause" if playing else "Lire l'enregistrement")

    def setPlaybackProgress(self, pos_ms: int, dur_ms: int) -> None:  # noqa: N802
        effective_dur = dur_ms if dur_ms > 0 else int(round(self._duree_s * 1000))
        self._seek_bar.set_duration_ms(effective_dur)
        self._seek_bar.set_position_ms(pos_ms)
        self._lbl_pos.setText(_fmt_duree(pos_ms / 1000.0))
        self._lbl_dur.setText(_fmt_duree(effective_dur / 1000.0))

    def _on_segment_hovered(self, idx: int) -> None:
        self._hovered_idx = idx
        self._maj_surlignage()

    def _on_hover_time(self, t_s: float) -> None:
        self._hover_t_s = t_s
        if t_s < 0:
            self._hovered_idx = -1
        self._maj_surlignage()

    def _maj_surlignage(self) -> None:
        c0 = c1 = -1
        if 0 <= self._hovered_idx < len(self._spans):
            _, _, c0, c1 = self._spans[self._hovered_idx]
        elif self._hover_t_s >= 0 and self._duree_s > 0 and self._raw_text:
            norm_len = len(" ".join(self._raw_text.split()))
            ratio = max(0.0, min(1.0, self._hover_t_s / self._duree_s))
            center = int(round(ratio * norm_len))
            c0 = max(0, center - 20)
            c1 = min(norm_len, center + 20)

        if c0 >= 0 and c1 > c0:
            pal = self.palette()
            bg_hex = pal.color(QPalette.ColorRole.Highlight).name()
            fg_hex = pal.color(QPalette.ColorRole.HighlightedText).name()
            self._texte.setTextFormat(Qt.TextFormat.RichText)
            self._texte.setText(highlight_summary_html(self._raw_text, c0, c1, bg_hex, fg_hex))
            if self._plein.isVisible():
                sel = QTextEdit.ExtraSelection()
                fmt = QTextCharFormat()
                fmt.setBackground(pal.color(QPalette.ColorRole.Highlight))
                fmt.setForeground(pal.color(QPalette.ColorRole.HighlightedText))
                sel.format = fmt
                cursor = self._plein.textCursor()
                raw_len = len(self._plein.toPlainText())
                cursor.setPosition(min(c0, raw_len))
                cursor.setPosition(min(c1, raw_len), QTextCursor.MoveMode.KeepAnchor)
                sel.cursor = cursor
                self._plein.setExtraSelections([sel])
                self._plein.setTextCursor(cursor)
                self._plein.ensureCursorVisible()
        else:
            self._texte.setTextFormat(Qt.TextFormat.PlainText)
            self._texte.setText(_extrait(self._raw_text))
            self._plein.setExtraSelections([])

    def flasher_copie(self) -> None:
        """Retour visuel après copie (maquette : icône « coché » pendant ~1,2 s)."""
        self._bouton_copier.setIcon(icons.monochrome_icon("dialog-ok-apply", "emblem-default"))
        self._copy_timer.start()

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
        self._last_pos_ms = 0
        self._last_dur_ms = 0
        # PySide6 n'expose pas « endOfMedia » : passer par mediaStatusChanged.
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.playbackStateChanged.connect(lambda _s: self._maj_icone_lecture())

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

        self._migration_timer = QTimer(self)
        self._migration_timer.setInterval(1000)
        self._migration_timer.timeout.connect(self._poll_migration)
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
        bouton_nouveau.setIcon(icons.monochrome_icon("audio-input-microphone-symbolic", "audio-input-microphone"))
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

        self._banner_migration = QFrame()
        self._banner_migration.setFrameShape(QFrame.Shape.StyledPanel)
        bm = QHBoxLayout(self._banner_migration)
        bm.setContentsMargins(10, 6, 10, 6)
        bm.setSpacing(8)
        self._lbl_migration = QLabel()
        self._lbl_migration.setWordWrap(True)
        self._btn_migrer = QPushButton("Migrer les anciens")
        self._btn_migrer.clicked.connect(self._demarrer_migration)
        bm.addWidget(self._lbl_migration, 1)
        bm.addWidget(self._btn_migrer)
        self._banner_migration.setVisible(False)
        root.addWidget(self._banner_migration)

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
        entries = [e for e in data["entries"] if isinstance(e, list) and len(e) >= 7]
        # Arrêter la lecture si l'entrée en cours a disparu de la page.
        if self._playing_id is not None and self._playing_id not in {e[0] for e in entries}:
            self._stop_play()
        self._maj_bandeau_migration(int(data.get("pending_migration", 0)))
        self._render(entries, int(data.get("total_count", len(entries))), int(data.get("total_size", 0)))

    def _maj_bandeau_migration(self, pending: int, *, running: bool = False, done: int = 0, total: int = 0) -> None:
        if running:
            self._lbl_migration.setText(f"Migration des anciens enregistrements en cours… {done} / {total}")
            self._btn_migrer.setEnabled(False)
            self._banner_migration.setVisible(True)
            return
        if pending > 0:
            mot = "ancien enregistrement" if pending == 1 else "anciens enregistrements"
            self._lbl_migration.setText(
                f"{pending} {mot} sans découpage précis : relancer l'analyse pour améliorer la lecture."
            )
            self._btn_migrer.setEnabled(True)
            self._banner_migration.setVisible(True)
            return
        self._banner_migration.setVisible(False)

    def _demarrer_migration(self) -> None:
        self._btn_migrer.setEnabled(False)
        self._client.fetch_bool("startMigration", (False,), self._on_migration_started)  # type: ignore[union-attr]

    @Slot(bool)
    def _on_migration_started(self, ok: bool) -> None:
        if ok:
            self._maj_bandeau_migration(1, running=True, done=0, total=0)
            self._migration_timer.start()
        else:
            self._poll_migration()

    def _poll_migration(self) -> None:
        self._client.fetch_json("getMigrationStatus", (), self._on_migration_status)  # type: ignore[union-attr]

    @Slot(object)
    def _on_migration_status(self, data: object) -> None:
        if not isinstance(data, dict):
            self._migration_timer.stop()
            return
        running = bool(data.get("running", False))
        done = int(data.get("done", 0))
        total = int(data.get("total", 0))
        pending = int(data.get("pending", 0))
        self._maj_bandeau_migration(pending, running=running, done=done, total=total)
        if not running:
            self._migration_timer.stop()
            self.refresh()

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
            carte.seekRequested.connect(self._on_seek)
            carte.deleteRequested.connect(self._on_delete)
            carte.exportRequested.connect(self._on_export)
            carte.shareRequested.connect(self._on_share)
            if self._playing_id == entry[0]:
                playing = self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                carte.setPlaybackState(True, playing)
                carte.setPlaybackProgress(self._last_pos_ms, self._last_dur_ms)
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
            self._last_pos_ms = 0
            self._maj_icone_lecture()

    def _on_position_changed(self, pos_ms: int) -> None:
        self._last_pos_ms = pos_ms
        self._maj_progression_lecture()

    def _on_duration_changed(self, dur_ms: int) -> None:
        self._last_dur_ms = dur_ms
        self._maj_progression_lecture()

    def _on_seek(self, entry_id: int, pos_ms: int) -> None:
        if entry_id != self._playing_id:
            return
        self._last_pos_ms = pos_ms
        self._player.setPosition(pos_ms)
        self._maj_progression_lecture()

    def _maj_progression_lecture(self) -> None:
        if self._playing_id is None:
            return
        for carte in self._page.findChildren(_EntryCard):
            if carte.entry_id == self._playing_id:
                carte.setPlaybackProgress(self._last_pos_ms, self._last_dur_ms)
                break

    def _maj_icone_lecture(self) -> None:
        """Met à jour l'icône play/pause et la barre lecteur de la carte active."""
        playing = self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        for carte in self._page.findChildren(_EntryCard):
            active = carte.entry_id == self._playing_id
            carte.setPlaybackState(active, active and playing)

    def _stop_play(self) -> None:
        if self._playing_id is not None:
            self._player.stop()
            self._playing_id = None
            self._last_pos_ms = 0
            self._last_dur_ms = 0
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
