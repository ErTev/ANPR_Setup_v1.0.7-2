"""fast-plate-ocr 1.1+ adapter (default: cct-s-v2-global-model)."""

# fast-plate-ocr sonucunu ortak OCR veri tipine çevirir.
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from anpr.ocr.base import OcrResult

_BUNDLED_MODEL_DIR = Path(__file__).resolve().parents[3] / "assets" / "models"
_BUNDLED_MODEL = _BUNDLED_MODEL_DIR / "cct_s_v2_global.onnx"
_BUNDLED_CONFIG = _BUNDLED_MODEL_DIR / "cct_s_v2_global_plate_config.yaml"


# plaka OCR modeli içinde kullanılan FastPlateOcr veri veya işlem bileşenidir.
class FastPlateOcr:
    """Wraps fast-plate-ocr with release-bundled model files.

    The 2026 default is `cct-s-v2-global-model` — trained on ~220k plates from
    65+ countries with sub-millisecond GPU latency. The recogniser returns
    per-character probabilities which we average to a single confidence and
    expose for downstream confusion correction / temporal voting. No model is
    downloaded during installation or application startup.
    """

    # plaka OCR modeli bileşeninin başlangıç ayarlarını ve çalışma durumunu oluşturur.
    def __init__(
        self,
        model_name: str = "cct-s-v2-global-model",
        device: str = "auto",
        model_path: str | Path | None = None,
        config_path: str | Path | None = None,
    ) -> None:
        from fast_plate_ocr import LicensePlateRecognizer

        resolved_model = Path(model_path or _BUNDLED_MODEL).expanduser().resolve()
        resolved_config = Path(config_path or _BUNDLED_CONFIG).expanduser().resolve()
        if not resolved_model.is_file():
            raise FileNotFoundError(f"Bundled ANPR OCR model was not found: {resolved_model}")
        if not resolved_config.is_file():
            raise FileNotFoundError(f"Bundled ANPR OCR config was not found: {resolved_config}")

        self._impl = LicensePlateRecognizer(
            onnx_model_path=resolved_model,
            plate_config_path=resolved_config,
            device=device,  # type: ignore[arg-type]
        )
        self._model_name = model_name

    @property
    # plaka OCR modeli için bu işlemi yürütür.
    def model_name(self) -> str:
        return self._model_name

    # plaka OCR modeli için bu işlemi yürütür.
    def read(self, plate_crop: np.ndarray) -> OcrResult | None:
        results = self._impl.run(plate_crop, return_confidence=True)
        if not results:
            return None
        return _to_ocr_result(results[0])

    # plaka OCR modeli için bu işlemi yürütür.
    def read_batch(self, plate_crops: list[np.ndarray]) -> list[OcrResult | None]:
        if not plate_crops:
            return []
        results = self._impl.run(plate_crops, return_confidence=True)
        out: list[OcrResult | None] = []
        for i, _ in enumerate(plate_crops):
            r = results[i] if i < len(results) else None
            out.append(_to_ocr_result(r) if r is not None else None)
        return out


# plaka OCR modeli içindeki bu yardımcı adımı yürütür.
def _to_ocr_result(prediction: Any) -> OcrResult | None:
    text = getattr(prediction, "plate", None)
    if not text:
        return None
    char_probs = getattr(prediction, "char_probs", None)
    if char_probs is None or len(char_probs) == 0:
        return OcrResult(text=str(text), confidence=1.0)
    char_confidences = tuple(float(p) for p in char_probs)
    avg = sum(char_confidences) / len(char_confidences) if char_confidences else 1.0
    return OcrResult(
        text=str(text),
        confidence=avg,
        char_confidences=char_confidences,
    )
