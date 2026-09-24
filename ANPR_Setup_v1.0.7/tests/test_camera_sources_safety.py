from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from anpr.camera.sources import load_enabled_rtsp_sources, load_rtsp_sources


class CameraSourceSafetyTests(unittest.TestCase):
    def test_optional_camera_fields_cannot_break_application_startup(self) -> None:
        old_path = os.environ.get("ANPR_CAMERA_SOURCES_FILE")
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "camera_sources.json"
            config_path.write_text(
                json.dumps(
                    {
                        "rtsp_sources": [
                            None,
                            {
                                "id": "disabled-camera",
                                "number": None,
                                "name": "Pasif Kamera",
                                "url": "rtsp://example/disabled",
                                "enabled": "false",
                            },
                            {
                                "id": "enabled-camera",
                                "number": "bozuk-numara",
                                "name": "Aktif Kamera",
                                "url": "rtsp://example/enabled",
                                "enabled": "true",
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            os.environ["ANPR_CAMERA_SOURCES_FILE"] = str(config_path)

            try:
                all_sources = load_rtsp_sources()
                enabled_sources = load_enabled_rtsp_sources()
            finally:
                if old_path is None:
                    os.environ.pop("ANPR_CAMERA_SOURCES_FILE", None)
                else:
                    os.environ["ANPR_CAMERA_SOURCES_FILE"] = old_path

        self.assertEqual(len(all_sources), 2)
        self.assertEqual([source.number for source in all_sources], [0, 0])
        self.assertFalse(all_sources[0].enabled)
        self.assertEqual([source.id for source in enabled_sources], ["enabled-camera"])


if __name__ == "__main__":
    unittest.main()
