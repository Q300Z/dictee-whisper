"""Démon dictee-whisper : service D-Bus org.dictee.Daemon.

État de la dictée (idle / recording / transcribing), enregistrement sounddevice,
transcription faster-whisper dans un worker, historique SQLite, presse-papiers/uinput,
PTT evdev optionnel, téléchargement de modèles.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer, Signal, Slot
from PySide6.QtDBus import QDBusConnection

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
from dictee_whisper.daemon.ptt import EVDEV_DISPO, PTTListener
from dictee_whisper.daemon.recorder import Recorder

log = logging.getLogger("dictee.daemon")


class State(StrEnum):
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"


class TranscriptionWorker(QThread):
    """Transcrit un buffer audio avec faster-whisper (thread dédié)."""

    finished_ok = Signal(str, float)  # texte, durée de transcription
    failed = Signal(str)

    def __init__(self, audio: object, model_name: str, lang: str, prompt: str | None) -> None:  # noqa: ANN001
        super().__init__()
        self.audio = audio  # np.ndarray float32
        self.model_name = model_name
        self.lang = lang
        self.prompt = prompt

    def run(self) -> None:  # noqa: D102
        try:
            from faster_whisper import WhisperModel

            cfg = Config()
            debut = time.monotonic()
            modele = WhisperModel(
                self.model_name,
                device="cpu",
                compute_type=cfg.get("compute_type"),
                cpu_threads=cfg.get_int("threads"),
            )
            segments, _infos = modele.transcribe(
                self.audio,
                language=self.lang or None,
                beam_size=5,
                vad_filter=True,
                initial_prompt=self.prompt or None,
                condition_on_previous_text=False,
            )
            texte = " ".join(s.text.strip() for s in segments).strip()
            self.finished_ok.emit(texte, time.monotonic() - debut)
        except Exception as exc:  # le démon ne doit jamais mourir
            log.exception("Échec de transcription")
            self.failed.emit(str(exc))


class Daemon(QObject):
    """Objet exposé sur le bus de session (interface org.dictee.Daemon)."""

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
        self._ptt: PTTListener | None = None
        self._max_seconds = self.cfg.get_int("max_seconds") or 300

        # Timer : arrêt automatique si durée maximale dépassée.
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(1000)
        self._ui_timer.timeout.connect(self._check_timeout)

        # Battement de cœur : un handler Python de signal Unix ne s'exécute
        # qu'entre deux bytecodes ; or app.exec() idle reste en C++ sans
        # callback (systemd envoyait SIGTERM → démon bloqué jusqu'au
        # SIGKILL). Un tick par seconde garantit le retour au loop Python.
        self._heartbeat = QTimer(self)
        self._heartbeat.setInterval(1000)
        self._heartbeat.timeout.connect(self._heartbeat_tick)
        self._heartbeat.start()

        self._start_ptt()

    # -- Raccourci clavier (evdev) ---------------------------------------------- #
    def _start_ptt(self) -> None:
        """(Re)démarre le listener clavier selon ``ptt_key`` + ``shortcut_mode``.

        Mode ``hold`` : appui → start, relâchement → stop (PTT).
        Mode ``toggle`` : chaque appui → toggle (appui 1 démarre, appui 2
        arrête et transcrit) ; le relâchement est ignoré.
        """
        if self._ptt:
            self._ptt.stop()
            self._ptt = None
        key = self.cfg.get("ptt_key").strip()
        if not key:
            return
        if not EVDEV_DISPO:
            log.warning("Raccourci demandé mais evdev indisponible")
            return
        mode = self.cfg.get("shortcut_mode", "hold").strip().lower()
        try:
            self._ptt = PTTListener(key, mode=mode)
            # Signaux émis depuis le thread « ptt-listener » : la connexion est
            # « automatique » → différée vers le thread du démon (QTimer, état,
            # workers ne sont jamais touchés hors thread principal).
            if mode == "toggle":
                self._ptt.pressed.connect(self.toggle)
            else:
                self._ptt.started.connect(self.start)
                self._ptt.stopped.connect(self.stop)
            self._ptt.start()
            log.info("Raccourci clavier actif : %s (mode %s)", key, mode)
        except ValueError as exc:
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
        return len(self.history.list())

    @Slot()
    def toggle(self) -> None:  # noqa: N802
        if self.state is State.IDLE:
            self.start()
        elif self.state is State.RECORDING:
            self.stop()

    @Slot()
    def start(self) -> None:  # noqa: N802
        if self.state is not State.IDLE:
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
        self._ui_timer.stop()
        self.recorder.stop()
        audio = self.recorder.frames_array()
        duration = self.recorder.duration()
        self._set_state(State.TRANSCRIBING)
        if self.cfg.get_bool("alert_sound"):
            jouer_son("device-removed")
        self.notify.emit("Dictée", "Transcription…", "view-refresh")

        # Nom horodaté à la seconde ; suffixe numérique si une dictée a déjà pris
        # ce nom (deux arrêts dans la même seconde sont sinon en collision).
        base = f"dictuee-{time.strftime('%Y-%m-%d-%H%M%S')}"
        out_path = RECORDINGS_DIR / f"{base}.wav"
        suffixe = 1
        while out_path.exists():
            out_path = RECORDINGS_DIR / f"{base}-{suffixe}.wav"
            suffixe += 1
        self.recorder.save_wav(out_path)
        self._worker = TranscriptionWorker(
            audio, self.cfg.get("model"), self.cfg.get("lang"), self.cfg.get("prompt") or None
        )
        self._worker.finished_ok.connect(lambda texte, duree: self._on_transcribed(texte, duree, duration, out_path))
        self._worker.failed.connect(self._on_failed)
        # Destruction différée et sûre : attendre finished() (thread terminé),
        # puis deleteLater(), en conservant la référence Python jusqu'à la
        # destruction effective (destroyed) pour éviter un abort PySide6.
        worker = self._worker
        worker.finished.connect(worker.deleteLater)
        worker.destroyed.connect(lambda: self._retiring_workers.remove(worker))
        self._retiring_workers.append(worker)
        worker.start()

    @Slot()
    def cancel(self) -> None:  # noqa: N802
        if self.state is State.RECORDING:
            self._ui_timer.stop()
            self.recorder.stop()
            self._set_state(State.IDLE)
            self.notify.emit("Dictée", "Dictée annulée", "dialog-cancel")

    def _set_state(self, state: State) -> None:
        self.state = state
        self.stateChanged.emit(state.value)

    def _on_transcribed(self, texte: str, duree: float, duration: float, audio_path: Path) -> None:
        # Pas de self._worker = None : la destruction du QThread est gérée par
        # la liste _retiring_workers (fin du thread + deleteLater + destroyed).
        self._set_state(State.IDLE)
        if not texte:
            self.notify.emit("Dictée", "Rien entendu", "dialog-information")
            audio_path.unlink(missing_ok=True)
            return
        entry = self.history.add(
            text=texte,
            audio_path=str(audio_path),
            duration_s=duration,
            model=self.cfg.get("model"),
        )
        self.entryAdded.emit(entry.id)
        if self.cfg.get_bool("copy_to_clipboard"):
            from dictee_whisper.daemon import paste

            paste.ecrire_presse_papiers(texte.encode("utf-8"))
        if self.cfg.get_bool("auto_paste"):
            coller(
                texte,
                touche=self.cfg.get("paste_key"),
                restaurer=self.cfg.get_bool("restore_clipboard"),
                espace_final=self.cfg.get_bool("trailing_space"),
            )
        log.info("Transcription OK en %.1f s (entrée #%d)", duree, entry.id)

    def _on_failed(self, message: str) -> None:
        self._set_state(State.IDLE)
        self.error.emit(message)
        self.notify.emit("Dictée", f"Erreur : {message}", "dialog-error")

    # -- Configuration -------------------------------------------------------- #
    @Slot()
    def reloadConfig(self) -> None:  # noqa: N802
        """Recharge dictee.conf (appelé par l'UI après sauvegarde)."""
        self.cfg = Config()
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
    @Slot(str, int, str, result=str)
    def getHistory(self, query: str = "", limit: int = 100, order: str = "desc") -> str:  # noqa: N802
        """Historique filtré : {"entries": [[id, date_iso, duree_s, texte, modele,
        octets, chemin_audio], …], "total_count": n, "total_size": octets}.

        ``order`` : « desc » (défaut, plus récentes d'abord) ou « asc ».
        ``total_count``/``total_size`` portent sur TOUT l'historique (pas seulement
        la page renvoyée), pour le pied de page de la fenêtre d'historique.
        """
        entries = self.history.list(query=query.strip() or None, order=order)
        page = entries[:limit]
        return json.dumps(
            {
                "entries": [
                    [e.id, e.created_at, e.duration_s, e.text, e.model, e.size_bytes, e.audio_path or ""] for e in page
                ],
                "total_count": len(entries),
                "total_size": self.history.total_size(),
            }
        )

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

    def shutdown(self) -> None:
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
    daemon = Daemon()
    # Arrêt propre (systemd envoie SIGTERM) : sinon SQLite non refermé et
    # threads en cours à l'exit.
    app.aboutToQuit.connect(daemon.shutdown)
    signal.signal(signal.SIGTERM, lambda *_: app.quit())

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
    # Slots uniquement : les signaux PySide6 sont émis sur le bus sous une
    # interface dérivée du nom Python (bug connu, non résolu), jamais sous
    # l'interface enregistrée — les clients pollent getState() à la place.
    # Exporter les signaux risquerait de plus un abort de libdbus si le nom
    # de substitution est invalide.
    flags = QDBusConnection.RegisterOption.ExportNonScriptableSlots
    if not bus.registerObject(DBUS_OBJECT, DBUS_INTERFACE, daemon, flags):
        log.error("Impossible de publier l'objet %s", DBUS_OBJECT)
        return 1
    log.info("Démon prêt sur %s %s", DBUS_SERVICE, DBUS_OBJECT)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
