"""Whitelisted plate-detector models and persistent model selection."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DetectorModelOption:
    model_id: str
    label: str
    filename: str
    input_size: int


DETECTOR_MODELS = (
    DetectorModelOption("original-384", "Orijinal YOLOv9t (384x384)", "yolov9t-384-original.onnx", 384),
    DetectorModelOption(
        "trained-960",
        "Eğitilmiş YOLOv9t Plaka Modeli (960x960)",
        "yolov9t-960-egitilmis.onnx",
        960,
    ),
    DetectorModelOption(
        "v1-best-960",
        "V1 Best (960x960)",
        "V1_best.onnx",
        960,
    ),
    DetectorModelOption(
        "v2-best-960",
        "V2 Best (960x960)",
        "V2_best.onnx",
        960,
    ),
    DetectorModelOption(
        "v2-loss-best-960",
        "V2 Loss Best (960x960)",
        "V2_loss_best.onnx",
        960,
    ),
)

DEFAULT_DETECTOR_MODEL_ID = "trained-960"


def list_detector_models(app_root: Path) -> list[dict[str, object]]:
    return [
        {
            "id": option.model_id,
            "label": option.label,
            "input_size": option.input_size,
            "available": _model_path(app_root, option).is_file(),
        }
        for option in DETECTOR_MODELS
    ]


def selected_detector_model_id(app_root: Path) -> str:
    selection_path = _selection_path(app_root)
    if selection_path.is_file():
        try:
            payload = json.loads(selection_path.read_text(encoding="utf-8-sig"))
            model_id = str(payload.get("model_id", ""))
            option = detector_model_option(model_id)
            if _model_path(app_root, option).is_file():
                return model_id
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
    return DEFAULT_DETECTOR_MODEL_ID


def detector_model_path(app_root: Path, model_id: str) -> Path:
    option = detector_model_option(model_id)
    path = _model_path(app_root, option)
    if not path.is_file():
        raise FileNotFoundError(f"Plaka tespit modeli bulunamadı: {path}")
    return path


def detector_model_option(model_id: str) -> DetectorModelOption:
    for option in DETECTOR_MODELS:
        if option.model_id == model_id:
            return option
    raise ValueError(f"Desteklenmeyen plaka tespit modeli: {model_id}")


def save_selected_detector_model(app_root: Path, model_id: str) -> None:
    option = detector_model_option(model_id)
    if not _model_path(app_root, option).is_file():
        raise FileNotFoundError(f"Plaka tespit modeli bulunamadı: {_model_path(app_root, option)}")
    selection_path = _selection_path(app_root)
    selection_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = selection_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps({"model_id": model_id}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(selection_path)


def _model_path(app_root: Path, option: DetectorModelOption) -> Path:
    return app_root.expanduser().resolve() / "assets" / "models" / option.filename


def _selection_path(app_root: Path) -> Path:
    return app_root.expanduser().resolve() / "config" / "detector_model.json"
