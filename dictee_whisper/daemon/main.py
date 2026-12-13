"""Démon dictee-whisper : service D-Bus org.dictee.Daemon.

État de la dictée (idle / recording / transcribing), enregistrement sounddevice,
transcription faster-whisper dans un worker, historique SQLite, presse-papiers/uinput,
PTT evdev optionnel, téléchargement de modèles.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer, Signal, Slot
from PySide6.QtDBus import QDBus, QDBusConnection, QDBusMessage

from dictee_whisper.config import (
    DBUS_INTERFACE,
    DBUS_OBJECT,
    DBUS_SERVICE,
    DEFAULTS,
    RECORDINGS_DIR,
    Config,
    ensure_dirs,
)
from dictee_whisper.daemon.history import HistoryStore
from dictee_whisper.daemon.models import ModeleManager
from dictee_whisper.daemon.paste import coller, jouer_son
from dictee_whisper.daemon.ptt import EVDEV_DISPO, HoldWatcher, PTTListener, is_valid_key_spec, keys_overlap_cancel
from dictee_whisper.daemon.recorder import Recorder
from dictee_whisper.daemon.transcriber import ANALYSIS_VERSION, migrate_history, transcribe_audio
from dictee_whisper.installer import read_kde_shortcut

log = logging.getLogger("dictee.daemon")


class State(StrEnum):
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"


class TranscriptionWorker(QThread):
    """Transcrit un buffer audio avec faster-whisper (thread dédié)."""

    finished_ok = Signal(str, float)  # texte, durée de transcription
    failed = Signal(str)

    def __init__(
        self,
        audio: object,  # noqa: ANN001
        model_name: str,
        lang: str,
        prompt: str | None,
        duration: float = 0.0,
        audio_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.audio = audio  # np.ndarray float32
        self.model_name = model_name
        self.lang = lang
        self.prompt = prompt
        self.duration = duration
        self.audio_path = audio_path
        self.cancelled = False
        self.segments: list[dict[str, object]] = []

    def run(self) -> None:  # noqa: D102
        if self.cancelled:
            # Annulation arrivée avant le démarrage du thread : pas de modèle
            # à charger, pas de transcription, et on libère le fichier audio.
            if self.audio_path is not None:
                self.audio_path.unlink(missing_ok=True)
            return
        try:
            cfg = Config()
            debut = time.monotonic()
            texte, items = transcribe_audio(
                self.audio,  # type: ignore[arg-type]
                model_name=self.model_name,
                lang=self.lang,
                prompt=self.prompt,
                compute_type=cfg.get("compute_type"),
                cpu_threads=cfg.get_int("threads"),
                should_stop=lambda: self.cancelled,
            )
            self.segments = items
            self.finished_ok.emit(texte, time.monotonic() - debut)
        except Exception as exc:  # le démon ne doit jamais mourir
            log.exception("Échec de transcription")
            self.failed.emit(str(exc))


class Daemon(QObject):
    """Objet exposé sur le bus de session (interface org.dictee.Daemon)."""

    TOGGLE_DEBOUNCE_S: float = 0.4
    HOLD_THRESHOLD_S: float = 0.35
    HOLD_POLL_MS: int = 50
    REPEAT_RELEASE_MS: int = 450

    stateChanged = Signal(str)
    entryAdded = Signal(int)
    notify = Signal(str, str, str)  # titre, corps, icône
    modelProgress = Signal(str, float)  # nom modèle, fraction
    error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        ensure_dirs()
        self.cfg = Config()
        self.history = HistoryStore()
        self._appliquer_retention()  # purge au démarrage si conservation_jours > 0
        self.models = ModeleManager()
        self.recorder = Recorder(device=self.cfg.get("microphone") or None)
        self.state = State.IDLE
        self._worker: TranscriptionWorker | None = None
        # Workers en cours de terminaison : un QThread ne doit être détruit
        # qu'après la fin définitive de son thread OS (sinon abort « QThread:
        # Destroyed while thread is still running »). La référence Python est
        # conservée ici jusqu'à la destruction réelle (signal destroyed).
        self._retiring_workers: list[TranscriptionWorker] = []
        self._record_start = 0.0
        self._last_toggle_ts = 0.0
        self._hold_watcher: HoldWatcher | None = None
        self._hold_start_ts = 0.0
        self._ptt: PTTListener | None = None
        self._ptt_signature: tuple[str, str, str] | None = None
        self._max_seconds = self.cfg.get_int("max_seconds") or 300
        # Bouton × pendant la transcription : le worker stoppe la transcription
        # de façon coopérative (décodage paresseux interrompu entre segments)
        # et le résultat, même partiel, est jeté (voir cancel() / _on_worker_finished).
        self._transcription_annulee = False

        # Timer : arrêt automatique si durée maximale dépassée.
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(1000)
        self._ui_timer.timeout.connect(self._check_timeout)

        # Détection hybride toggle / maintien (push-to-talk) sur le raccourci.
        self._hold_timer = QTimer(self)
        self._hold_timer.setInterval(self.HOLD_POLL_MS)
        self._hold_timer.timeout.connect(self._poll_hold_release)

        self._repeat_release_timer = QTimer(self)
        self._repeat_release_timer.setSingleShot(True)
        self._repeat_release_timer.setInterval(self.REPEAT_RELEASE_MS)
        self._repeat_release_timer.timeout.connect(self._on_repeat_released)

        self._migration_lock = threading.Lock()
        self._migration_state: dict[str, object] = {
            "running": False,
            "done": 0,
            "total": 0,
            "migrated": 0,
            "skipped": 0,
            "failed": 0,
        }

        # Battement de cœur : un handler Python de signal Unix ne s'exécute
        # qu'entre deux bytecodes ; or app.exec() idle reste en C++ sans
        # callback (systemd envoyait SIGTERM → démon bloqué jusqu'au
        # SIGKILL). Un tick par seconde garantit le retour au loop Python.
        self._heartbeat = QTimer(self)
        self._heartbeat.setInterval(1000)
        self._heartbeat.timeout.connect(self._heartbeat_tick)
        self._heartbeat.start()

        self._start_ptt()

    def _appliquer_retention(self) -> None:
        """Supprime au démarrage les entrées plus vieilles que ``conservation_jours``
        (0 = illimité, défaut), fichier audio compris. Ne doit jamais empêcher le
        démon de démarrer."""
        jours = self.cfg.get_int("conservation_jours")
        if jours <= 0:
            return
        cutoff = (datetime.now() - timedelta(days=jours)).isoformat(timespec="seconds")
        try:
            n = self.history.purge_older_than(cutoff)
        except Exception:  # la rétention est un best effort au démarrage
            log.exception("Purge de rétention échouée")
            return
        if n:
            log.info("Rétention : %d entrée(s) de plus de %d jour(s) supprimée(s)", n, jours)

    # -- Raccourci clavier (evdev) ---------------------------------------------- #
    def _start_ptt(self) -> None:
        """(Re)démarre le listener clavier selon ``ptt_key``, ``cancel_key`` et ``shortcut_mode``.

        Mode ``hold`` : appui → start, relâchement → stop (PTT).
        Mode ``toggle`` : chaque appui → toggle (appui 1 démarre, appui 2
        arrête et transcrit) ; le relâchement est ignoré.
        """
        key = (self.cfg.get("ptt_key") or "").strip()
        cancel_key = (self.cfg.get("cancel_key") or "").strip()
        mode = (self.cfg.get("shortcut_mode", "hold") or "hold").strip().lower()
        sig = (key, cancel_key, mode)
        if sig == self._ptt_signature and (not key or self._ptt is not None):
            return

        if self._ptt:
            self._ptt.stop()
            self._ptt = None
        self._ptt_signature = sig
        if not key:
            return
        if not EVDEV_DISPO:
            log.warning("Raccourci demandé mais evdev indisponible")
            return
        try:
            if cancel_key and keys_overlap_cancel(key, cancel_key):
                log.warning(
                    "cancel_key (%s) chevauche ptt_key (%s) : touche d'annulation ignorée",
                    cancel_key,
                    key,
                )
                cancel_key = ""
            self._ptt = (
                PTTListener(key, mode=mode, cancel_key=cancel_key) if cancel_key else PTTListener(key, mode=mode)
            )
            # Signaux émis depuis le thread « ptt-listener » : la connexion est
            # « automatique » → différée vers le thread du démon (QTimer, état,
            # workers ne sont jamais touchés hors thread principal).
            if mode == "toggle":
                self._ptt.pressed.connect(self.toggle)
            else:
                self._ptt.started.connect(self.start)
                self._ptt.stopped.connect(self.stop)
            if cancel_key and hasattr(self._ptt, "cancelled"):
                self._ptt.cancelled.connect(self.cancel)
            self._ptt.start()
            log.info("Raccourci clavier actif : %s (mode %s, annulation=%s)", key, mode, cancel_key or "aucune")
        except ValueError as exc:
            self._ptt = None
            log.warning("Raccourci clavier : %s", exc)

    # -- Garde-fou durée ------------------------------------------------------ #
    # Pas de @Slot : méthodes privées, inutiles à exposer sur le bus.
    def _heartbeat_tick(self) -> None:
        """Tick vide : seul but, laisser la VM Python traiter les signaux en attente."""

    # Pas de @Slot : méthode privée, inutile de l'exposer sur le bus.
    def _check_timeout(self) -> None:
        if self.state is State.RECORDING and self._max_seconds and self.recorder.duration() >= self._max_seconds:
            log.warning("Durée maximale atteinte (%s s)", self._max_seconds)
            self.stop()

    # -- API publique (slots D-Bus) ------------------------------------------ #
    @Slot(result=str)
    def getState(self) -> str:  # noqa: N802 — convenu D-Bus
        return self.state.value

    @Slot(result=str)
    def getLevels(self) -> str:  # noqa: N802 — marshallé en « s » (JSON)
        """Niveaux RMS courants (deque glissante du recorder), en liste JSON de floats.

        JSON (et non un tableau D-Bus « av ») : PySide6 ne sait pas décoder les
        types complexes côté client (l'argument arrive en ``QDBusArgument``,
        sans conversion Python native — PyQt6 le fait, PySide6 non). Une chaîne
        de type de base arrive en ``str`` Python, sans ambiguïté.
        """
        return json.dumps(self.recorder.levels())

    @Slot(result=str)
    def getModel(self) -> str:  # noqa: N802
        return self.cfg.get("model")

    @Slot(result="qint64")
    def getEntryCount(self) -> int:  # noqa: N802
        return self.history.count()

    def _start_hold_watch(self) -> None:
        self._stop_hold_watch()
        watcher = HoldWatcher.capture_held_keys()
        if watcher is not None:
            self._hold_watcher = watcher
            self._hold_start_ts = time.monotonic()
            self._hold_timer.start()

    def _stop_hold_watch(self) -> None:
        self._hold_timer.stop()
        self._repeat_release_timer.stop()
        if self._hold_watcher is not None:
            self._hold_watcher.close()
            self._hold_watcher = None

    def _poll_hold_release(self) -> None:
        if self._hold_watcher is None or self.state is not State.RECORDING:
            self._stop_hold_watch()
            return
        if not self._hold_watcher.still_held():
            held = time.monotonic() - self._hold_start_ts
            self._stop_hold_watch()
            if held >= self.HOLD_THRESHOLD_S:
                log.info("Relâchement après maintien (%.2f s) → fin de dictée", held)
                self._last_toggle_ts = time.monotonic()
                self.stop()
            else:
                log.info("Appui court (%.2f s) → mode toggle maintenu", held)

    def _on_repeat_released(self) -> None:
        if self.state is State.RECORDING and self._hold_watcher is None:
            log.info("Fin de répétition clavier → fin de dictée (mode maintien)")
            self._last_toggle_ts = time.monotonic()
            self.stop()

    @Slot()
    def toggle(self) -> None:  # noqa: N802
        now = time.monotonic()
        if self._hold_watcher is not None and self.state is State.RECORDING:
            self._last_toggle_ts = now
            log.info("toggle ignoré (maintien en cours)")
            return
        dt = now - self._last_toggle_ts
        self._last_toggle_ts = now
        if dt < self.TOGGLE_DEBOUNCE_S:
            if self.state is State.RECORDING and self._hold_watcher is None:
                self._repeat_release_timer.start(self.REPEAT_RELEASE_MS)
            log.info("toggle ignoré (rebond/répétition, %.0f ms)", dt * 1000)
            return
        log.info("toggle reçu (état=%s)", self.state.value)
        if self.state is State.IDLE:
            self.start()
            if self.state is State.RECORDING:
                self._start_hold_watch()
        elif self.state is State.RECORDING:
            self.stop()

    def _is_session_locked(self) -> bool:
        """True si l'écran de session est verrouillé (évite d'enregistrer/coller sur le lock screen)."""
        try:
            bus = QDBusConnection.sessionBus()
            if not bus.isConnected():
                return False
            msg = QDBusMessage.createMethodCall(
                "org.freedesktop.ScreenSaver",
                "/ScreenSaver",
                "org.freedesktop.ScreenSaver",
                "GetActive",
            )
            reply = bus.call(msg, QDBus.CallMode.Block, 200)
            if reply.type() == QDBusMessage.MessageType.ReplyMessage and reply.arguments():
                return bool(reply.arguments()[0])
        except Exception:  # noqa: BLE001 — sonde non bloquante
            return False
        return False

    @Slot()
    def start(self) -> None:  # noqa: N802
        if self.state is not State.IDLE:
            return
        if self._is_session_locked():
            log.info("Démarrage ignoré : session verrouillée")
            return
        try:
            self.recorder.start()
        except Exception as exc:
            self.error.emit(f"Micro indisponible : {exc}")
            self.notify.emit("Dictée", f"Micro indisponible : {exc}", "dialog-error")
            return
        self._record_start = time.monotonic()
        self._set_state(State.RECORDING)
        self._ui_timer.start()
        if self.cfg.get_bool("alert_sound"):
            jouer_son("device-added")
        self.notify.emit("Dictée", "Enregistrement…", "microphone-sensitivity-high")
        log.info("Enregistrement démarré")

    @Slot()
    def stop(self) -> None:  # noqa: N802
        if self.state is not State.RECORDING:
            return
        self._stop_hold_watch()
        self._ui_timer.stop()
        self.recorder.stop()
        audio = self.recorder.frames_array()
        duration = self.recorder.duration()
        if duration < 0.25 or getattr(audio, "size", 0) == 0:
            log.info("Enregistrement trop court (%.2f s), ignoré", duration)
            self._set_state(State.IDLE)
            return
        log.info("Arrêt de l'enregistrement (%.2f s) → transcription", duration)
        self._set_state(State.TRANSCRIBING)
        if self.cfg.get_bool("alert_sound"):
            jouer_son("device-removed")
        self.notify.emit("Dictée", "Transcription…", "view-refresh")

        # Nom horodaté à la seconde ; suffixe numérique si une dictée a déjà pris
        # ce nom (deux arrêts dans la même seconde sont sinon en collision).
        base = f"dictee-{time.strftime('%Y-%m-%d-%H%M%S')}"
        out_path = RECORDINGS_DIR / f"{base}.wav"
        suffixe = 1
        while out_path.exists():
            out_path = RECORDINGS_DIR / f"{base}-{suffixe}.wav"
            suffixe += 1
        self.recorder.save_wav(out_path)
        self._worker = TranscriptionWorker(
            audio,
            self.cfg.get("model"),
            self.cfg.get("lang"),
            self.cfg.get("prompt") or None,
            duration=duration,
            audio_path=out_path,
        )
        self._worker.finished_ok.connect(self._on_worker_finished)
        self._worker.failed.connect(self._on_worker_failed)
        # Destruction différée et sûre : attendre finished() (thread terminé),
        # puis deleteLater(), en conservant la référence Python jusqu'à la
        # destruction effective (destroyed) pour éviter un abort PySide6.
        worker = self._worker
        worker.finished.connect(worker.deleteLater)
        worker.destroyed.connect(self._on_worker_destroyed)
        self._retiring_workers.append(worker)
        worker.start()

    @Slot()
    def cancel(self) -> None:  # noqa: N802
        """Annule la dictée en cours (bouton × de l'overlay, raccourci ou slot D-Bus)."""
        if self.state is State.RECORDING:
            self._stop_hold_watch()
            self._ui_timer.stop()
            self.recorder.stop()
            self._last_toggle_ts = time.monotonic()
            self._set_state(State.IDLE)
            self.notify.emit("Dictée", "Dictée annulée", "dialog-cancel")
            log.info("Enregistrement annulé")
        elif self.state is State.TRANSCRIBING:
            if self._worker is not None:
                self._worker.cancelled = True
            self._last_toggle_ts = time.monotonic()
            self._set_state(State.IDLE)
            self.notify.emit("Dictée", "Transcription annulée", "dialog-cancel")
            log.info("Transcription annulée")

    @Slot(str, float)
    def _on_worker_finished(self, texte: str, duree: float) -> None:
        sender = self.sender()
        worker = sender if isinstance(sender, TranscriptionWorker) else self._worker
        if worker is not None and worker.cancelled:
            if worker.audio_path is not None:
                worker.audio_path.unlink(missing_ok=True)
            return
        duration = worker.duration if worker is not None else 0.0
        audio_path = worker.audio_path if worker is not None and worker.audio_path is not None else Path()
        segments = worker.segments if worker is not None else []
        self._on_transcribed(texte, duree, duration, audio_path, segments)

    @Slot(str)
    def _on_worker_failed(self, message: str) -> None:
        sender = self.sender()
        worker = sender if isinstance(sender, TranscriptionWorker) else self._worker
        if worker is not None and worker.cancelled:
            if worker.audio_path is not None:
                worker.audio_path.unlink(missing_ok=True)
            return
        if worker is not None and worker.audio_path is not None:
            worker.audio_path.unlink(missing_ok=True)
        self._on_failed(message)

    def _on_worker_destroyed(self, obj: QObject) -> None:
        # Pas de @Slot : ce callback interne n'a rien à faire sur D-Bus ;
        # exposer un argument QObject* provoque le warning répété
        # « Skipped method … Pointers are not supported: QObject* ».
        self._retiring_workers = [w for w in self._retiring_workers if w is not obj]

    def _set_state(self, state: State) -> None:
        self.state = state
        self.stateChanged.emit(state.value)

    def _on_transcribed(
        self,
        texte: str,
        duree: float,
        duration: float,
        audio_path: Path,
        segments: list[dict[str, object]] | None = None,
    ) -> None:
        # Pas de self._worker = None : la destruction du QThread est gérée par
        # la liste _retiring_workers (fin du thread + deleteLater + destroyed).
        self._set_state(State.IDLE)
        if not texte:
            self.notify.emit("Dictée", "Rien entendu", "dialog-information")
            audio_path.unlink(missing_ok=True)
            log.info("Transcription vide (rien entendu)")
            return
        entry = self.history.add(
            text=texte,
            audio_path=str(audio_path),
            duration_s=duration,
            model=self.cfg.get("model"),
            segments=segments,
            analysis_version=ANALYSIS_VERSION,
        )
        self.entryAdded.emit(entry.id)
        if self.cfg.get_bool("auto_paste"):
            # Garde défensive : la transcription et l'entrée en base sont déjà
            # sauvegardées ; un échec de collage (plateforme sans uinput/wl-copy,
            # périphérique indisponible) ne doit pas faire « perdre » le résultat.
            try:
                coller(
                    texte,
                    touche=self.cfg.get("paste_key"),
                    restaurer=self.cfg.get_bool("restore_clipboard"),
                    espace_final=self.cfg.get_bool("trailing_space"),
                )
            except (OSError, RuntimeError) as exc:
                log.warning("Collage automatique impossible : %s", exc)
                self.notify.emit(
                    "Dictée",
                    f"Dictée enregistrée, mais le collage a échoué : {exc}",
                    "dialog-warning",
                )
        if self.cfg.get_bool("copy_to_clipboard"):
            # APRÈS le collage : coller(..., restaurer=True) réécrit l'ancien
            # presse-papiers ~0,5 s après le collage ; une copie effectuée
            # avant serait effacée (ou restaurée par-dessus). Copier en
            # dernier garantit que le texte dicté reste dans le presse-papiers.
            from dictee_whisper.daemon import paste

            try:
                paste.ecrire_presse_papiers(texte.encode("utf-8"))
            except OSError as exc:
                # wl-copy absent ou en échec (hors session Wayland) : la dictée
                # est déjà en base, on ne fait qu'avertir.
                log.warning("Copie presse-papiers impossible : %s", exc)
        log.info("Transcription OK en %.1f s (entrée #%d)", duree, entry.id)

    def _on_failed(self, message: str) -> None:
        self._set_state(State.IDLE)
        log.warning("Transcription en échec : %s", message)
        self.error.emit(message)
        self.notify.emit("Dictée", f"Erreur : {message}", "dialog-error")

    # -- Configuration -------------------------------------------------------- #
    @Slot()
    def reloadConfig(self) -> None:  # noqa: N802
        """Recharge dictee.conf (appelé par l'UI après sauvegarde)."""
        self.cfg = Config()
        self._max_seconds = self.cfg.get_int("max_seconds") or 300
        device = self.cfg.get("microphone") or None
        if device != getattr(self.recorder, "device", None):
            was_running = self.recorder.running
            self.recorder.stop()
            self.recorder = Recorder(device=device)
            if was_running:
                self.recorder.start()
        self._start_ptt()

    # -- Modèles ------------------------------------------------------------- #
    @Slot(str)
    def downloadModel(self, name: str) -> None:  # noqa: N802
        import threading

        def run() -> None:
            try:
                self.models.telecharger(name, on_progress=lambda n, f: self.modelProgress.emit(n, f))
            except Exception as exc:
                self.error.emit(f"Téléchargement {name} échoué : {exc}")

        threading.Thread(target=run, daemon=True).start()

    # Tous les résultats complexes passent en chaîne JSON (type de base « s ») :
    # PySide6 ne décode PAS les types D-Bus composites côté client (cf. piège
    # getLevels dans NOTES.md — un « QVariantList » renvoyé par un slot n'est
    # pas exploitable en Python sans conversion manuelle).
    @Slot(result=str)
    def getModels(self) -> str:  # noqa: N802 — marshallé en « s » (JSON)
        """Catalogue des modèles : [{"name","taille_mo","installe","progression"}].

        ``progression`` : 0..1 pendant le téléchargement, -1 sinon.
        """
        return json.dumps(
            [
                {
                    "name": m.name,
                    "taille_mo": m.taille_mo,
                    "installe": m.installe,
                    "progression": self.models.progression(m.name),
                }
                for m in self.models.liste()
            ]
        )

    # -- Historique ----------------------------------------------------------- #
    # Le décorateur @Slot fixe la signature D-Bus (c'est LUI que PySide6 expose
    # dans l'introspection, pas la signature Python) : tout paramètre ajouté
    # ci-dessous doit être ajouté ici aussi.
    @Slot(str, int, str, int, result=str)
    def getHistory(self, query: str = "", limit: int = 100, order: str = "desc", offset: int = 0) -> str:  # noqa: N802
        """Historique filtré : {"entries": [[id, date_iso, duree_s, texte, modele,
        octets, chemin_audio], …], "total_count": n, "total_size": octets}.

        ``order`` : « desc » (défaut, plus récentes d'abord) ou « asc ».
        ``limit``/``offset`` : pagination poussée en SQL (scroll infini).
        ``total_count``/``total_size`` portent sur TOUT l'historique (pas seulement
        la page renvoyée), pour le pied de page de la fenêtre d'historique.
        """
        query = query.strip() or None
        page = self.history.list(query=query, order=order, limit=max(0, int(limit)), offset=max(0, int(offset)))
        return json.dumps(
            {
                "entries": [
                    [
                        e.id,
                        e.created_at,
                        e.duration_s,
                        e.text,
                        e.model,
                        e.size_bytes,
                        e.audio_path or "",
                        e.segments,
                    ]
                    for e in page
                ],
                "total_count": self.history.count(query=query),
                "total_size": self.history.total_size(),
                "pending_migration": self.history.count_pending_migration(ANALYSIS_VERSION),
            }
        )

    @Slot(bool, result=bool)
    def startMigration(self, force: bool = False) -> bool:  # noqa: N802
        """Lance la réanalyse des anciens enregistrements en arrière-plan."""
        with self._migration_lock:
            if bool(self._migration_state["running"]):
                return False
            self._migration_state = {
                "running": True,
                "done": 0,
                "total": 0,
                "migrated": 0,
                "skipped": 0,
                "failed": 0,
            }

        def _on_progress(done: int, total: int, _entry_id: int, status: str) -> None:
            with self._migration_lock:
                self._migration_state["done"] = done
                self._migration_state["total"] = total
                if status in ("migrated", "skipped", "failed"):
                    self._migration_state[status] = int(self._migration_state[status]) + 1  # type: ignore[arg-type]

        def _run() -> None:
            try:
                bilan = migrate_history(self.history, self.cfg, force=force, on_progress=_on_progress)
                with self._migration_lock:
                    self._migration_state.update(bilan)
            except Exception:
                log.exception("Échec de la migration d'historique")
            finally:
                with self._migration_lock:
                    self._migration_state["running"] = False

        threading.Thread(target=_run, name="history-migration", daemon=True).start()
        return True

    @Slot(result=str)
    def getMigrationStatus(self) -> str:  # noqa: N802 — marshallé en « s » (JSON)
        """Retourne l'état courant de la migration en JSON."""
        with self._migration_lock:
            data = dict(self._migration_state)
        data["pending"] = self.history.count_pending_migration(ANALYSIS_VERSION)
        return json.dumps(data)

    @Slot(int, result=bool)
    def deleteEntry(self, entry_id: int) -> bool:  # noqa: N802
        ok = self.history.delete(entry_id)
        if ok:
            self.notify.emit("Dictée", "Entrée supprimée", "edit-delete")
        return ok

    # -- Configuration (fenêtre Réglages) -------------------------------------- #
    @Slot(result=str)
    def getConfig(self) -> str:  # noqa: N802 — marshallé en « s » (JSON)
        """Configuration effective (défuses fusionnées avec le fichier) en JSON."""
        return json.dumps(self.cfg.as_dict())

    @Slot(str, result=bool)
    def applyConfig(self, payload: str) -> bool:  # noqa: N802
        """Applique une config JSON {clé: valeur-tout-chaîne}, sauvegarde et recharge.

        Les clés sont validées contre ``DEFAULTS`` ( Whitelist ) : une clé inconnue
        ou une valeur non-chaîne rejette l'appel ENTIER (écritures atomiques, pas
        de configuration partielle). ``reloadConfig()`` applique ensuite au vif
        (périphérique micro, PTT…).
        """
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            log.warning("applyConfig : JSON invalide")
            return False
        if not isinstance(data, dict):
            log.warning("applyConfig : JSON attendu, reçu %s", type(data).__name__)
            return False
        for key, value in data.items():
            if key not in DEFAULTS or not isinstance(value, str):
                log.warning("applyConfig : clé refusée %r", key)
                return False
        if "shortcut_mode" in data and data["shortcut_mode"].strip().lower() not in {"hold", "toggle"}:
            log.warning("applyConfig : shortcut_mode invalide %r", data["shortcut_mode"])
            return False
        for key in ("ptt_key", "cancel_key"):
            if key in data and not is_valid_key_spec(data[key]):
                log.warning("applyConfig : %s invalide %r", key, data[key])
                return False
        ptt_eff = data.get("ptt_key", self.cfg.get("ptt_key"))
        cancel_eff = data.get("cancel_key", self.cfg.get("cancel_key"))
        if keys_overlap_cancel(ptt_eff, cancel_eff):
            log.warning("applyConfig : cancel_key (%r) chevauche ptt_key (%r)", cancel_eff, ptt_eff)
            return False
        cfg = Config()
        for key, value in data.items():
            cfg.set(key, value)
        cfg.save()
        self.cfg = cfg
        self.reloadConfig()
        log.info("Configuration appliquée (%d clés)", len(data))
        return True

    @Slot(result=str)
    def listMicrophones(self) -> str:  # noqa: N802 — marshallé en « s » (JSON)
        """Périphériques d'entrée audio : [{"id": int, "name": str}].

        ``id`` = index PortAudio (informatif) ; la config stocke le ``name``
        (résolu par sounddevice, lisible dans dictee.conf). Chaîne vide côté
        config = détection automatique.
        """
        try:
            import sounddevice as sd

            devices = sd.query_devices(kind="input")
        except Exception:
            log.exception("Énumération des microphones échouée")
            return "[]"
        if isinstance(devices, dict):  # un seul périphérique par défaut
            devices = [devices]
        return json.dumps([{"id": i, "name": str(d.get("name", f"Périphérique {i}"))} for i, d in enumerate(devices)])

    @Slot(result=str)
    def getShortcutStatus(self) -> str:  # noqa: N802 — marshallé en « s » (JSON)
        """État courant des raccourcis (evdev + raccourci global KDE)."""
        key = (self.cfg.get("ptt_key") or "").strip()
        cancel_key = (self.cfg.get("cancel_key") or "").strip()
        mode = (self.cfg.get("shortcut_mode", "hold") or "hold").strip().lower()
        if key and self._ptt is not None and hasattr(self._ptt, "status"):
            ptt_status = dict(self._ptt.status())
            backend = "evdev"
        elif key and not EVDEV_DISPO:
            ptt_status = {"active": False, "devices": 0, "permission_ok": False, "error": "evdev indisponible"}
            backend = "unavailable"
        else:
            noeuds = sorted(Path("/dev/input").glob("event*"))
            perm_ok = any(os.access(n, os.R_OK) for n in noeuds) if noeuds else True
            ptt_status = {"active": False, "devices": 0, "permission_ok": perm_ok, "error": ""}
            backend = "disabled"
        payload = {
            "backend": backend,
            "active": bool(ptt_status.get("active", False)),
            "devices": int(ptt_status.get("devices", 0)),
            "permission_ok": bool(ptt_status.get("permission_ok", True)),
            "error": str(ptt_status.get("error", "")),
            "key": key,
            "cancel_key": cancel_key,
            "mode": mode,
            "kde_shortcut": read_kde_shortcut(),
        }
        return json.dumps(payload)

    def shutdown(self) -> None:
        self._stop_hold_watch()
        self._ui_timer.stop()
        if self._ptt:
            self._ptt.stop()
        self.recorder.stop()
        for worker in (self._worker, *self._retiring_workers):
            # Le C++ peut déjà être détruit (deleteLater après finished()) alors
            # que le wrapper Python survit : isRunning() lève alors RuntimeError.
            # Sans ce garde, shutdown s'interrompt ici et history.close() n'est
            # jamais appelé (SQLite non refermé proprement).
            try:
                if worker is not None and worker.isRunning():
                    worker.wait(3000)
            except RuntimeError:
                pass
        self.history.close()
        log.info("Arrêt propre terminé")


def main() -> int:
    import signal

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    app = QCoreApplication(sys.argv)

    bus = QDBusConnection.sessionBus()
    if not bus.registerService(DBUS_SERVICE):
        # Nom déjà pris : un autre démon tourne (p. ex. lancé à la demande par
        # l'activation D-Bus, ~/.local/share/dbus-1/services). On s'arrête
        # proprement (code 0) plutôt que de boucler sous systemd.
        if bus.isConnected():
            log.info("Nom %s déjà réservé par un autre processus ; arrêt.", DBUS_SERVICE)
            return 0
        log.error("Bus de session indisponible : impossible de réserver %s", DBUS_SERVICE)
        return 1

    daemon = Daemon()
    # Arrêt propre (systemd envoie SIGTERM) : sinon SQLite non refermé et
    # threads en cours à l'exit.
    app.aboutToQuit.connect(daemon.shutdown)
    signal.signal(signal.SIGTERM, lambda *_: app.quit())

    # Slots uniquement : les signaux PySide6 sont émis sur le bus sous une
    # interface dérivée du nom Python (bug connu, non résolu), jamais sous
    # l'interface enregistrée — les clients pollent getState() à la place.
    # Exporter les signaux risquerait de plus un abort de libdbus si le nom
    # de substitution est invalide.
    flags = QDBusConnection.RegisterOption.ExportNonScriptableSlots
    if not bus.registerObject(DBUS_OBJECT, DBUS_INTERFACE, daemon, flags):
        log.error("Impossible de publier l'objet %s", DBUS_OBJECT)
        daemon.shutdown()
        return 1
    log.info("Démon prêt sur %s %s", DBUS_SERVICE, DBUS_OBJECT)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
