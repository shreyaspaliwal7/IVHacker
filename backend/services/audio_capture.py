from __future__ import annotations

import io
import math
import struct
import threading
import wave
from dataclasses import dataclass
from typing import Awaitable, Callable

from services.context_memory import Speaker


def pcm_to_wav_bytes(
    pcm_bytes: bytes,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    sample_width: int = 2,
) -> bytes:
    """Wraps raw signed 16-bit PCM frames into an in-memory WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    """Returns root-mean-square amplitude for signed 16-bit little-endian PCM."""
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    mean_square = sum(s * s for s in samples) / sample_count
    return math.sqrt(mean_square)


@dataclass(frozen=True)
class AudioDeviceInfo:
    index: int
    name: str
    channels: int
    sample_rate: int
    is_loopback: bool


AudioChunkCallback = Callable[[Speaker, bytes], Awaitable[None]]


class AudioCaptureService:
    """
    Captures Windows WASAPI Loopback speaker output ([Other]) and microphone input ([You])
    simultaneously in rolling 3-second WAV chunks via PyAudioWPatch.
    """

    def __init__(self, chunk_seconds: float = 3.0, min_rms: float = 120.0) -> None:
        self.chunk_seconds = chunk_seconds
        self.min_rms = min_rms
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._running = False
        self._session_id: str | None = None
        self._last_error: str | None = None
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def status(self) -> dict[str, object]:
        return {
            "running": self._running,
            "session_id": self._session_id,
            "chunk_seconds": self.chunk_seconds,
            "last_error": self._last_error,
        }

    @staticmethod
    def list_devices() -> dict[str, object]:
        import pyaudiowpatch as pyaudio

        p = pyaudio.PyAudio()
        try:
            loopbacks: list[dict[str, object]] = []
            mics: list[dict[str, object]] = []
            try:
                wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                default_out_idx = wasapi_info.get("defaultOutputDevice")
                default_in_idx = wasapi_info.get("defaultInputDevice")
            except Exception:
                default_out_idx = None
                default_in_idx = None

            for idx in range(p.get_device_count()):
                info = p.get_device_info_by_index(idx)
                entry = {
                    "index": int(info["index"]),
                    "name": str(info["name"]),
                    "max_input_channels": int(info.get("maxInputChannels", 0)),
                    "default_sample_rate": int(info.get("defaultSampleRate", 16000)),
                    "is_loopback": bool(info.get("isLoopbackDevice", False)),
                }
                if entry["is_loopback"]:
                    loopbacks.append(entry)
                elif entry["max_input_channels"] > 0:
                    mics.append(entry)

            return {
                "default_output_device": default_out_idx,
                "default_input_device": default_in_idx,
                "loopback_devices": loopbacks,
                "microphone_devices": mics,
            }
        finally:
            p.terminate()

    @staticmethod
    def _resolve_wasapi_devices(p: object) -> tuple[AudioDeviceInfo | None, AudioDeviceInfo | None]:
        import pyaudiowpatch as pyaudio

        assert isinstance(p, pyaudio.PyAudio)
        loopback_info: AudioDeviceInfo | None = None
        mic_info: AudioDeviceInfo | None = None

        try:
            wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
            if not default_speakers.get("isLoopbackDevice", False):
                for loopback in p.get_loopback_device_info_generator():
                    if default_speakers["name"] in loopback["name"]:
                        default_speakers = loopback
                        break
            if int(default_speakers.get("maxInputChannels", 0)) > 0:
                loopback_info = AudioDeviceInfo(
                    index=int(default_speakers["index"]),
                    name=str(default_speakers["name"]),
                    channels=min(2, max(1, int(default_speakers["maxInputChannels"]))),
                    sample_rate=int(default_speakers.get("defaultSampleRate", 48000)),
                    is_loopback=True,
                )
        except Exception:
            loopback_info = None

        try:
            default_mic = p.get_default_input_device_info()
            if int(default_mic.get("maxInputChannels", 0)) > 0:
                mic_info = AudioDeviceInfo(
                    index=int(default_mic["index"]),
                    name=str(default_mic["name"]),
                    channels=min(2, max(1, int(default_mic["maxInputChannels"]))),
                    sample_rate=int(default_mic.get("defaultSampleRate", 16000)),
                    is_loopback=False,
                )
        except Exception:
            mic_info = None

        return loopback_info, mic_info

    def start(
        self,
        session_id: str,
        loop: asyncio.AbstractEventLoop,
        on_chunk: AudioChunkCallback,
    ) -> dict[str, object]:
        import pyaudiowpatch as pyaudio

        with self._lock:
            if self._running:
                self.stop()

            p = pyaudio.PyAudio()
            loopback_dev, mic_dev = self._resolve_wasapi_devices(p)
            p.terminate()

            if loopback_dev is None and mic_dev is None:
                self._last_error = "No WASAPI loopback or microphone input devices found."
                raise RuntimeError(self._last_error)

            self._stop_event.clear()
            self._session_id = session_id
            self._last_error = None
            self._threads = []

            targets: list[tuple[Speaker, AudioDeviceInfo]] = []
            if loopback_dev is not None:
                targets.append(("Other", loopback_dev))
            if mic_dev is not None:
                targets.append(("You", mic_dev))

            for speaker, device in targets:
                thread = threading.Thread(
                    target=self._capture_loop,
                    args=(speaker, device, loop, on_chunk),
                    name=f"ivhacker-audio-{speaker.lower()}",
                    daemon=True,
                )
                thread.start()
                self._threads.append(thread)

            self._running = True
            return {
                "running": True,
                "session_id": session_id,
                "loopback_device": loopback_dev.name if loopback_dev else None,
                "microphone_device": mic_dev.name if mic_dev else None,
                "chunk_seconds": self.chunk_seconds,
            }

    def _capture_loop(
        self,
        speaker: Speaker,
        device: AudioDeviceInfo,
        loop: asyncio.AbstractEventLoop,
        on_chunk: AudioChunkCallback,
    ) -> None:
        import pyaudiowpatch as pyaudio

        frames_per_buffer = 1024
        bytes_per_sample = 2
        target_bytes = int(device.sample_rate * device.channels * bytes_per_sample * self.chunk_seconds)
        buffer = bytearray()

        p = pyaudio.PyAudio()
        stream = None
        try:
            stream = p.open(
                format=pyaudio.paInt16,
                channels=device.channels,
                rate=device.sample_rate,
                input=True,
                input_device_index=device.index,
                frames_per_buffer=frames_per_buffer,
            )
            while not self._stop_event.is_set():
                data = stream.read(frames_per_buffer, exception_on_overflow=False)
                buffer.extend(data)
                if len(buffer) >= target_bytes:
                    pcm_chunk = bytes(buffer[:target_bytes])
                    del buffer[:target_bytes]
                    if compute_pcm16_rms(pcm_chunk) < self.min_rms:
                        continue
                    wav_bytes = pcm_to_wav_bytes(
                        pcm_chunk,
                        sample_rate=device.sample_rate,
                        channels=device.channels,
                        sample_width=bytes_per_sample,
                    )
                    asyncio.run_coroutine_threadsafe(on_chunk(speaker, wav_bytes), loop)
        except Exception as exc:
            self._last_error = f"{speaker} stream error: {exc}"
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            p.terminate()

    def stop(self) -> dict[str, object]:
        with self._lock:
            self._stop_event.set()
            for thread in self._threads:
                thread.join(timeout=2.0)
            self._threads.clear()
            self._running = False
            stopped_session = self._session_id
            self._session_id = None
            return {"running": False, "session_id": stopped_session}
