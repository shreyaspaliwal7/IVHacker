from __future__ import annotations

import base64
import io
import threading
from dataclasses import dataclass
from typing import Callable

from PIL import Image

from config import Settings
from db import utc_now_iso

TARGET_WIDTH = 1280
TARGET_HEIGHT = 720

GrabMonitorFn = Callable[[int], Image.Image]
OcrFn = Callable[[bytes], str]


@dataclass(frozen=True)
class CapturedFrame:
    session_id: str | None
    jpeg_bytes: bytes
    width: int
    height: int
    quality: int
    monitor_index: int
    captured_at: str
    ocr_text: str | None = None

    @property
    def base64_jpeg(self) -> str:
        return base64.b64encode(self.jpeg_bytes).decode("ascii")


class ScreenCaptureService:
    """
    Grabs the active monitor via mss, resizes to 1280x720 JPEG (quality 75),
    and extracts text on demand via local RapidOCR when failing over to text-only LLMs.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        grabber_fn: GrabMonitorFn | None = None,
        ocr_fn: OcrFn | None = None,
    ) -> None:
        self.settings = settings
        self._grabber_fn = grabber_fn
        self._ocr_fn = ocr_fn
        self._ocr_engine: object | None = None
        self._ocr_lock = threading.Lock()
        self._frames_lock = threading.Lock()
        self._latest_frames: dict[str, CapturedFrame] = {}
        self._latest_global: CapturedFrame | None = None

    def _grab_monitor_image(self, monitor_index: int) -> Image.Image:
        if self._grabber_fn is not None:
            return self._grabber_fn(monitor_index)

        import mss
        from PIL import ImageGrab

        try:
            with mss.MSS() as sct:
                monitors = sct.monitors
                idx = monitor_index if 0 <= monitor_index < len(monitors) else (1 if len(monitors) > 1 else 0)
                shot = sct.grab(monitors[idx])
                return Image.frombytes("RGB", shot.size, shot.rgb)
        except Exception:
            return ImageGrab.grab(all_screens=False).convert("RGB")

    def _get_ocr_engine(self) -> object:
        with self._ocr_lock:
            if self._ocr_engine is None:
                from rapidocr_onnxruntime import RapidOCR

                self._ocr_engine = RapidOCR()
            return self._ocr_engine

    def extract_text_from_jpeg(self, jpeg_bytes: bytes) -> str:
        if self._ocr_fn is not None:
            return self._ocr_fn(jpeg_bytes).strip()

        import numpy as np

        img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        engine = self._get_ocr_engine()
        result, _ = engine(np.array(img))  # type: ignore[misc]
        if not result:
            return ""
        lines = [str(item[1]).strip() for item in result if len(item) >= 2 and str(item[1]).strip()]
        return "\n".join(lines)

    def capture(
        self,
        *,
        session_id: str | None = None,
        monitor_index: int = 1,
        quality: int | None = None,
        run_ocr: bool = False,
    ) -> CapturedFrame:
        effective_quality = max(10, min(100, quality if quality is not None else self.settings.screen_quality))
        raw_img = self._grab_monitor_image(monitor_index).convert("RGB")
        resized = raw_img.resize((TARGET_WIDTH, TARGET_HEIGHT), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        resized.save(buf, format="JPEG", quality=effective_quality, optimize=True)
        jpeg_bytes = buf.getvalue()

        ocr_text = self.extract_text_from_jpeg(jpeg_bytes) if run_ocr else None
        frame = CapturedFrame(
            session_id=session_id,
            jpeg_bytes=jpeg_bytes,
            width=TARGET_WIDTH,
            height=TARGET_HEIGHT,
            quality=effective_quality,
            monitor_index=monitor_index,
            captured_at=utc_now_iso(),
            ocr_text=ocr_text,
        )

        with self._frames_lock:
            self._latest_global = frame
            if session_id:
                self._latest_frames[session_id] = frame
        return frame

    def get_latest_frame(self, session_id: str | None = None) -> CapturedFrame | None:
        with self._frames_lock:
            if session_id and session_id in self._latest_frames:
                return self._latest_frames[session_id]
            return self._latest_global
