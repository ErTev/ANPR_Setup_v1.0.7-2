from __future__ import annotations

import json
from unittest.mock import patch

from anpr.api.routes import camera_sources


def test_update_applies_masked_url_edits_without_losing_password(tmp_path) -> None:
    camera_file = tmp_path / "camera_sources.json"
    camera_file.write_text(
        json.dumps(
            {
                "rtsp_sources": [
                    {
                        "id": "ip_cam_1",
                        "number": 1,
                        "name": "Eski ad",
                        "label": "Eski etiket",
                        "url": "rtsp://admin:GercekSifre@192.168.1.10:554/eski-kanal",
                        "enabled": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    payload = camera_sources.CameraSourceUpdate(
        number=7,
        name="Yeni ad",
        label="Yeni etiket",
        url="rtsp://operator:********@10.0.0.25:8554/yeni-kanal",
        enabled=False,
    )

    with (
        patch.object(camera_sources, "CAMERA_FILE", camera_file),
        patch("anpr.api.routes.rtsp_cameras.reconcile_camera_hub") as reconcile,
    ):
        result = camera_sources.update_camera_source("ip_cam_1", payload)

    saved = json.loads(camera_file.read_text(encoding="utf-8"))["rtsp_sources"][0]
    assert saved == {
        "id": "ip_cam_1",
        "number": 7,
        "name": "Yeni ad",
        "label": "Yeni etiket",
        "url": "rtsp://operator:GercekSifre@10.0.0.25:8554/yeni-kanal",
        "enabled": False,
    }
    assert result.url == "rtsp://operator:********@10.0.0.25:8554/yeni-kanal"
    reconcile.assert_called_once_with(
        "ip_cam_1",
        "rtsp://operator:GercekSifre@10.0.0.25:8554/yeni-kanal",
        False,
    )


def test_update_accepts_a_new_unmasked_password(tmp_path) -> None:
    camera_file = tmp_path / "camera_sources.json"
    camera_file.write_text(
        json.dumps(
            {
                "rtsp_sources": [
                    {
                        "id": "ip_cam_1",
                        "number": 1,
                        "name": "Kamera",
                        "label": "Kamera",
                        "url": "rtsp://admin:eski@192.168.1.10/stream",
                        "enabled": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    payload = camera_sources.CameraSourceUpdate(
        url="rtsp://admin:yeni@192.168.1.10/stream"
    )

    with (
        patch.object(camera_sources, "CAMERA_FILE", camera_file),
        patch("anpr.api.routes.rtsp_cameras.reconcile_camera_hub"),
    ):
        camera_sources.update_camera_source("ip_cam_1", payload)

    saved = json.loads(camera_file.read_text(encoding="utf-8"))["rtsp_sources"][0]
    assert saved["url"] == "rtsp://admin:yeni@192.168.1.10/stream"
