from __future__ import annotations

from collections import deque
from pathlib import Path

import pytest

from anpr.postprocess.temporal import TemporalVoter, _vote
from anpr.runtime_configuration import RuntimeConfiguration


def test_temporal_window_is_independent_from_min_dwell() -> None:
    voter = TemporalVoter(window=8, min_dwell=4, top_k=2)
    assert voter._window == 8

    voter.configure(window=10, min_dwell=7, top_k=3)
    assert voter._window == 10


def test_temporal_window_cannot_be_smaller_than_min_dwell() -> None:
    with pytest.raises(ValueError, match="window"):
        TemporalVoter(window=4, min_dwell=5, top_k=3)


def test_temporal_top_k_cannot_exceed_min_dwell() -> None:
    with pytest.raises(ValueError, match="top_k"):
        TemporalVoter(min_dwell=2, top_k=3)


def test_vote_selects_top_k_before_counting_exact_plates() -> None:
    reads = deque(
        [
            ("34ABC123", 0.99),
            ("34ABC128", 0.98),
            ("34ABC123", 0.95),
            ("34ABC128", 0.10),
        ]
    )
    assert _vote(reads, top_k=3) == "34ABC123"


def test_vote_uses_summed_confidence_to_break_equal_counts() -> None:
    reads = deque(
        [
            ("34ABC123", 0.90),
            ("34ABC128", 0.95),
            ("34ABC123", 0.80),
            ("34ABC128", 0.85),
        ]
    )
    assert _vote(reads, top_k=4) == "34ABC128"


def test_vote_returns_none_when_no_plate_repeats() -> None:
    reads = deque(
        [
            ("34ABC123", 0.99),
            ("34ABC128", 0.98),
            ("34ABC129", 0.97),
        ]
    )
    assert _vote(reads, top_k=3) is None


def test_top_one_can_confirm_one_read() -> None:
    assert _vote(deque([("34ABC123", 0.99)]), top_k=1) == "34ABC123"


def test_runtime_configuration_is_persisted(tmp_path: Path) -> None:
    storage_path = tmp_path / "runtime_configuration.json"
    configuration = RuntimeConfiguration(storage_path=storage_path)

    updated = configuration.update_temporal(
        window=9,
        min_dwell=6,
        top_k=3,
        detect_every_n=2,
        usb_processing_interval_ms=900,
        rtsp_processing_interval_ms=1400,
        camera_cooldown_seconds=75,
    )
    reloaded = RuntimeConfiguration(storage_path=storage_path).temporal_snapshot()

    assert updated.window == 9
    assert updated.min_dwell == 6
    assert updated.top_k == 3
    assert updated.detect_every_n == 2
    assert updated.usb_processing_interval_ms == 900
    assert updated.rtsp_processing_interval_ms == 1400
    assert updated.camera_cooldown_seconds == 75
    assert reloaded == updated


def test_july_defaults_are_used_for_old_runtime_file(tmp_path: Path) -> None:
    storage_path = tmp_path / "runtime_configuration.json"
    storage_path.write_text('{"min_dwell": 5, "top_k": 3}', encoding="utf-8")

    loaded = RuntimeConfiguration(storage_path=storage_path).temporal_snapshot()

    assert loaded.window == 8
    assert loaded.min_dwell == 5
    assert loaded.top_k == 3
    assert loaded.detect_every_n == 3
    assert loaded.usb_processing_interval_ms == 1200
    assert loaded.rtsp_processing_interval_ms == 1600
    assert loaded.camera_cooldown_seconds == 60


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("usb_processing_interval_ms", 99),
        ("usb_processing_interval_ms", 60001),
        ("rtsp_processing_interval_ms", 99),
        ("rtsp_processing_interval_ms", 60001),
        ("camera_cooldown_seconds", -1),
        ("camera_cooldown_seconds", 3601),
    ],
)
def test_runtime_limits_are_bounded(field: str, value: int) -> None:
    arguments = {
        "window": 8,
        "min_dwell": 5,
        "top_k": 3,
        "usb_processing_interval_ms": 1200,
        "rtsp_processing_interval_ms": 1600,
        "camera_cooldown_seconds": 60,
    }
    arguments[field] = value

    with pytest.raises(ValueError, match=field):
        RuntimeConfiguration(**arguments)


def test_dashboard_records_first_read_and_keeps_cpu_and_cooldown_controls() -> None:
    template = (
        Path(__file__).parents[1]
        / "src"
        / "anpr"
        / "api"
        / "templates"
        / "index.html"
    ).read_text(encoding="utf-8")

    assert 'id="configuration-window"' not in template
    assert 'id="configuration-min-dwell"' not in template
    assert 'id="configuration-top-k"' not in template
    assert 'id="configuration-detect-every-n"' in template
    assert 'id="configuration-usb-interval-ms"' in template
    assert 'id="configuration-rtsp-interval-ms"' in template
    assert 'id="configuration-camera-cooldown-seconds"' in template
    assert "detectEveryN: 3" in template
    assert "usbProcessingIntervalMs: 1200" in template
    assert "rtspProcessingIntervalMs: 1600" in template
    assert "cameraCooldownSeconds: 60" in template
    assert "setInterval(() => {" in template
    assert "}, processingIntervalMs);" in template
    assert "if (frameIndex % detectEveryN === 0)" not in template
    assert "setTimeout(() => void tick()" in template
    assert "const detection = chooseBestDetection(data, cam.label);" in template
    assert "const saveResult = await pushDetection(cam, detection);" in template
    assert "const decision = observeTemporalDetections(cam, candidates);" not in template
    assert 'status: "HAM OKUMA"' not in template
    assert "raw_text: null" in template
    assert "Ham, boş veya okunamayan sonuçlar" in template
    assert "configuration-target-fps" not in template
