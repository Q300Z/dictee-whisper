"""Enregistrement micro via sounddevice (PortAudio) avec niveaux RMS pour le waveform live."""

from __future__ import annotations

import threading
import wave
from collections import deque
from pathlib import Path

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
CHANNELS = 1
# Nombre de barres du waveform ; chaque niveau est une moyenne glissante.
WAVEFORM_BARS = 24


class Recorder:
    """Capture mono 16 kHz dans un buffer, publie les niveaux RMS courants.

    Les niveaux sont exposés via `levels()` : deque de WAVEFORM_BARS floats [0, 1].
    """

    def __init__(self, device: str | None = None) -> None:
        self.device = device or None
        self._frames: list[np.ndarray] = []
        self._lock = threading.Lock()
        self._levels: deque[float] = deque([0.0] * WAVEFORM_BARS, maxlen=WAVEFORM_BARS)
        self._stream: sd.InputStream | None = None
        self._active_device: str | None = None

    @property
    def running(self) -> bool:
        return self._stream is not None and self._stream.active

    def start(self) -> None:
        if self.running:
            return
        self._frames = []
        self._levels = deque([0.0] * WAVEFORM_BARS, maxlen=WAVEFORM_BARS)

        def callback(indata: np.ndarray, frames: int, time_info, status) -> None:  # noqa: ANN001
            if status:  # xrun etc. : on continue, le son compte plus que la perfection
                pass
            mono = indata.mean(axis=1) if indata.ndim > 1 else indata[:, 0]
            with self._lock:
                self._frames.append(mono.copy())
            rms = float(np.sqrt(np.mean(mono.astype(np.float32) ** 2)))
            # Compression logarithmique douce pour une visualisation lisible.
            level = min(1.0, (rms * 12.0) ** 0.5)
            self._levels.append(level)

        self._active_device = self.device
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype="float32",
            device=self.device,
            blocksize=int(SAMPLE_RATE * 0.05),  # 50 ms
            callback=callback,
        )
        self._stream.start()

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

    def levels(self) -> list[float]:
        with self._lock:
            return list(self._levels)

    def duration(self) -> float:
        with self._lock:
            total = sum(f.shape[0] for f in self._frames)
        return total / SAMPLE_RATE

    def frames_array(self) -> np.ndarray:
        """Buffer complet en float32 mono (pour la transcription)."""
        with self._lock:
            frames = list(self._frames)
        if not frames:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(frames)

    def save_wav(self, path: Path) -> Path:
        """Écrit le buffer en WAV PCM 16 bits mono 16 kHz."""
        with self._lock:
            frames = list(self._frames)
        audio = np.zeros(0, dtype=np.float32) if not frames else np.concatenate(frames)
        pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(CHANNELS)
            wav.setsampwidth(2)
            wav.setframerate(SAMPLE_RATE)
            wav.writeframes(pcm.tobytes())
        return path

    @property
    def device_name(self) -> str:
        return self._active_device or "default"
