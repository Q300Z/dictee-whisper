"""Moteur de transcription haute précision (longs enregistrements) et migration."""

from __future__ import annotations

import logging
import wave
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from dictee_whisper.config import Config
    from dictee_whisper.daemon.history import HistoryStore

log = logging.getLogger("dictee.transcriber")

ANALYSIS_VERSION: int = 2
TARGET_SAMPLE_RATE: int = 16000

VAD_PARAMETERS: dict[str, object] = {
    "threshold": 0.35,
    "min_speech_duration_ms": 200,
    "max_speech_duration_s": 25.0,
    "min_silence_duration_ms": 600,
    "speech_pad_ms": 250,
}

_SENTENCE_END = (".", "!", "?", "…", ";")


def normalize_audio(audio: np.ndarray) -> np.ndarray:
    """Supprime l'offset continu et applique un gain doux sur les micros faibles."""
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return arr
    arr = arr - float(np.mean(arr))
    peak = float(np.max(np.abs(arr)))
    if 1e-4 < peak < 0.5:
        gain = min(10.0, 0.85 / peak)
        arr = np.clip(arr * gain, -1.0, 1.0)
    return arr.astype(np.float32, copy=False)


def load_wav_float32(path: Path) -> np.ndarray:
    """Lit un WAV PCM 16 bits, convertit en mono float32 et rééchantillonne à 16 kHz."""
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        nframes = wav.getnframes()
        if width != 2:
            raise ValueError(f"Largeur d'échantillon non supportée ({width * 8} bits)")
        if rate <= 0 or channels <= 0 or nframes <= 0:
            return np.zeros(0, dtype=np.float32)
        brut = wav.readframes(nframes)

    samples = np.frombuffer(brut, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        usable = (samples.size // channels) * channels
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    if rate != TARGET_SAMPLE_RATE and samples.size > 1:
        new_len = max(1, int(round(samples.size * (TARGET_SAMPLE_RATE / rate))))
        x_old = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
        samples = np.interp(x_new, x_old, samples).astype(np.float32)
    return samples


def build_fine_segments(raw_segments: Iterable[object]) -> list[dict[str, object]]:
    """Découpe les segments Whisper en sous-segments précis via les horodatages mots."""
    fine: list[dict[str, object]] = []
    for seg in raw_segments:
        words = getattr(seg, "words", None)
        if words:
            buf_words: list[object] = []
            buf_parts: list[str] = []
            buf_len = 0
            for w in words:
                w_text = str(getattr(w, "word", "")).strip()
                if not w_text:
                    continue
                w_start = float(getattr(w, "start", 0.0))
                w_end = max(w_start, float(getattr(w, "end", w_start)))

                if buf_words:
                    prev_end = float(getattr(buf_words[-1], "end", w_start))
                    pause = w_start - prev_end
                    first_start = float(getattr(buf_words[0], "start", w_start))
                    if pause >= 0.7 or (w_end - first_start) > 8.0 or buf_len >= 140:
                        fine.append(
                            {
                                "start": round(first_start, 2),
                                "end": round(max(first_start, prev_end), 2),
                                "text": " ".join(buf_parts).strip(),
                            }
                        )
                        buf_words.clear()
                        buf_parts.clear()
                        buf_len = 0

                buf_words.append(w)
                buf_parts.append(w_text)
                buf_len += len(w_text) + 1

                if w_text.endswith(_SENTENCE_END) and (len(buf_words) >= 2 or buf_len >= 15):
                    first_start = float(getattr(buf_words[0], "start", w_start))
                    fine.append(
                        {
                            "start": round(first_start, 2),
                            "end": round(max(first_start, w_end), 2),
                            "text": " ".join(buf_parts).strip(),
                        }
                    )
                    buf_words.clear()
                    buf_parts.clear()
                    buf_len = 0

            if buf_words:
                first_start = float(getattr(buf_words[0], "start", 0.0))
                last_end = max(first_start, float(getattr(buf_words[-1], "end", first_start)))
                fine.append(
                    {
                        "start": round(first_start, 2),
                        "end": round(last_end, 2),
                        "text": " ".join(buf_parts).strip(),
                    }
                )
        else:
            txt = str(getattr(seg, "text", "")).strip()
            if txt:
                start = float(getattr(seg, "start", 0.0))
                end = max(start, float(getattr(seg, "end", start)))
                fine.append({"start": round(start, 2), "end": round(end, 2), "text": txt})
    return fine


def load_whisper_model(model_name: str, *, compute_type: str = "int8", cpu_threads: int = 0) -> object:
    """Charge un modèle faster-whisper depuis le cache local (avec repli réseau)."""
    from faster_whisper import WhisperModel

    opts = {
        "device": "cpu",
        "compute_type": compute_type,
        "cpu_threads": cpu_threads,
    }
    try:
        return WhisperModel(model_name, local_files_only=True, **opts)
    except OSError:
        return WhisperModel(model_name, **opts)


def _iter_jusqu_annulation(segments: Iterable[object], should_stop: Callable[[], bool]) -> Iterable[object]:
    """Itère sur les segments en s'arrêtant dès que ``should_stop()`` passe à vrai.

    Le décodage étant paresseux chez faster-whisper (un segment n'est décodé
    qu'à la reprise de l'itérateur), couper l'itération évite tout décodage
    inutile des segments suivants après une annulation.
    """
    for segment in segments:
        yield segment
        if should_stop():
            return


def transcribe_audio(
    audio: np.ndarray,
    *,
    model_name: str,
    lang: str = "fr",
    prompt: str | None = None,
    compute_type: str = "int8",
    cpu_threads: int = 0,
    should_stop: Callable[[], bool] | None = None,
    model: object | None = None,
) -> tuple[str, list[dict[str, object]]]:
    """Normalise l'audio, transcrit avec les options longs enregistrements et renvoie (texte, segments).

    Si ``should_stop`` est fourni, l'itération des segments est interrompue dès
    qu'il passe à vrai (annulation) : au plus un segment supplémentaire est décodé.
    """
    norm = normalize_audio(audio)
    if norm.size == 0:
        return "", []
    modele = model or load_whisper_model(model_name, compute_type=compute_type, cpu_threads=cpu_threads)
    raw_segments, _infos = modele.transcribe(  # type: ignore[attr-defined]
        norm,
        language=lang or None,
        beam_size=5,
        vad_filter=True,
        vad_parameters=VAD_PARAMETERS,
        word_timestamps=True,
        hallucination_silence_threshold=2.0,
        compression_ratio_threshold=2.2,
        no_speech_threshold=0.6,
        repetition_penalty=1.05,
        no_repeat_ngram_size=3,
        initial_prompt=prompt or None,
        condition_on_previous_text=False,
    )
    if should_stop is not None:
        raw_segments = _iter_jusqu_annulation(raw_segments, should_stop)
    fine = build_fine_segments(raw_segments)
    texte = " ".join(str(s["text"]) for s in fine).strip()
    return texte, fine


def migrate_history(
    store: HistoryStore,
    cfg: Config,
    *,
    force: bool = False,
    on_progress: Callable[[int, int, int, str], None] | None = None,
    model_factory: Callable[[str, str, int], object] | None = None,
) -> dict[str, int]:
    """Réanalyse les anciens enregistrements (segments fins + normalisation + VAD)."""
    entries = store.list(order="asc") if force else store.list_pending_migration(ANALYSIS_VERSION)
    total = len(entries)
    migrated = 0
    skipped = 0
    failed = 0
    if total == 0:
        return {"total": 0, "migrated": 0, "skipped": 0, "failed": 0}

    model_name = cfg.get("model")
    lang = cfg.get("lang")
    prompt = cfg.get("prompt") or None
    compute_type = cfg.get("compute_type")
    cpu_threads = cfg.get_int("threads")

    has_existing_audio = any(e.audio_path and Path(e.audio_path).is_file() for e in entries)
    modele: object | None = None
    if has_existing_audio:
        if model_factory is not None:
            modele = model_factory(model_name, compute_type, cpu_threads)
        else:
            modele = load_whisper_model(model_name, compute_type=compute_type, cpu_threads=cpu_threads)

    for idx, entry in enumerate(entries, start=1):
        status = "skipped"
        if not entry.audio_path or not Path(entry.audio_path).is_file():
            store.update_analysis(entry.id, segments=entry.segments, analysis_version=ANALYSIS_VERSION, text=None)
            skipped += 1
        else:
            try:
                audio = load_wav_float32(Path(entry.audio_path))
                new_text, new_segments = transcribe_audio(
                    audio,
                    model_name=model_name,
                    lang=lang,
                    prompt=prompt,
                    compute_type=compute_type,
                    cpu_threads=cpu_threads,
                    model=modele,
                )
                if new_text:
                    store.update_analysis(
                        entry.id,
                        text=new_text,
                        segments=new_segments,
                        model=model_name,
                        analysis_version=ANALYSIS_VERSION,
                    )
                    migrated += 1
                    status = "migrated"
                else:
                    store.update_analysis(
                        entry.id,
                        segments=entry.segments,
                        analysis_version=ANALYSIS_VERSION,
                        text=None,
                    )
                    skipped += 1
            except Exception:
                log.exception("Échec migration entrée #%d", entry.id)
                failed += 1
                status = "failed"
        if on_progress is not None:
            on_progress(idx, total, entry.id, status)

    return {"total": total, "migrated": migrated, "skipped": skipped, "failed": failed}
