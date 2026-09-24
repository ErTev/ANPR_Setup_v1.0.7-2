"""Application settings — env + .env driven via pydantic-settings.

All settings are namespaced with ANPR_ env prefix. See `.env.example` for the
canonical list. Pipeline settings are read once at startup; the optional remote
sync URL/token are watched separately so local recording never needs a restart.
"""

# .env değişkenlerini doğrulayıp uygulamanın tek ayar nesnesinde toplar.
from __future__ import annotations

import secrets
import warnings
from functools import lru_cache
from pathlib import Path

from pydantic import Field, PositiveInt, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# uygulama ayarları içinde kullanılan Settings veri veya işlem bileşenidir.
class Settings(BaseSettings):
    # Değerleri önce ortam değişkeninden, yoksa uygulama kökündeki .env dosyasından okur.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="ANPR_",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "anpr"
    app_root: Path = Path(".")
    log_level: str = "INFO"
    log_json: bool = False

    detect_every_n_frames: PositiveInt = 3
    usb_processing_interval_ms: int = Field(default=1200, ge=100, le=60000)
    rtsp_processing_interval_ms: int = Field(default=1600, ge=100, le=60000)
    sr_min_plate_width: int = Field(default=80, ge=0)
    temporal_window: int = Field(default=8, ge=1, le=100)
    min_track_dwell: int = Field(default=5, ge=1, le=100)
    temporal_top_k: int = Field(default=3, ge=1, le=100)
    ocr_fallback_threshold: float = Field(default=0.90, ge=0.0, le=1.0)

    detector_model: str = "yolo-v9-t-384-license-plate-end2end"
    detector_conf_threshold: float = Field(default=0.4, ge=0.0, le=1.0)
    ocr_model: str = "cct-s-v2-global-model"
    device: str = "auto"

    database_url: str = "sqlite+aiosqlite:///./data/anpr.db"
    plate_hmac_pepper: SecretStr = SecretStr("")
    # Aynı plaka art arda görüldüğünde uygulanacak global bekleme süresi.
    # Karşılaştırma kamera bazlı değil, en son başarıyla kaydedilen plakaya göredir.
    plate_cooldown_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)

    # Yerel kayıt her zaman yapılır. URL boş bırakılırsa uzak senkronizasyon güvenli
    # biçimde devre dışı kalır; kuyruk verileri SQLite içinde korunmaya devam eder.
    remote_sync_url: str = Field(default="", max_length=2048)
    remote_sync_token: SecretStr = SecretStr("")
    remote_sync_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    remote_sync_batch_size: int = Field(default=50, ge=1, le=500)
    remote_sync_poll_seconds: float = Field(default=2.0, ge=0.5, le=3600.0)
    remote_sync_max_backoff_seconds: int = Field(default=300, ge=5, le=86400)
    remote_sync_lease_seconds: int = Field(default=60, ge=10, le=3600)
    remote_sync_verify_tls: bool = True
    # Varsayılan olarak otomatik kayıt silme kapalıdır.
    # Güvenlik kayıtları kullanıcı istemedikçe silinmez.
    retention_enabled: bool = False
    retention_hours: PositiveInt = 720

    api_host: str = "0.0.0.0"
    api_port: PositiveInt = 8000
    max_upload_mb: PositiveInt = 10
    cors_origins: str = "*"

    @field_validator("plate_hmac_pepper")
    @classmethod
    # uygulama ayarları içindeki bu yardımcı adımı yürütür.
    def _ensure_pepper(cls, v: SecretStr) -> SecretStr:
        # Eksik pepper geliştirmeyi durdurmasın diye üretilir; kalıcı kurulumda .env değeri kullanılmalıdır.
        s = v.get_secret_value()
        if not s:
            generated = secrets.token_hex(32)
            warnings.warn(
                "ANPR_PLATE_HMAC_PEPPER not set — generated a random one. "
                "In production, set this env var so plate hashes are stable across restarts.",
                stacklevel=2,
            )
            return SecretStr(generated)
        if len(s) < 32:
            raise ValueError("ANPR_PLATE_HMAC_PEPPER must be at least 32 hex chars (256 bits).")
        return v

    @model_validator(mode="after")
    def _validate_temporal_voting(self) -> Settings:
        if self.temporal_window < self.min_track_dwell:
            raise ValueError("ANPR_TEMPORAL_WINDOW must be >= ANPR_MIN_TRACK_DWELL")
        if self.temporal_top_k > self.min_track_dwell:
            raise ValueError("ANPR_TEMPORAL_TOP_K must be <= ANPR_MIN_TRACK_DWELL")
        return self

    @property
    # uygulama ayarları için bu işlemi yürütür.
    def cors_origins_list(self) -> list[str]:
        # Virgülle yazılan CORS adreslerini FastAPI'nin kullanacağı temiz listeye çevirir.
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
# uygulama ayarları için istenen güncel bilgiyi veya kaynağı döndürür.
def get_settings() -> Settings:
    # Ayarlar bir süreçte yalnızca bir kez oluşturulur; her istekte dosya tekrar okunmaz.
    return Settings()
