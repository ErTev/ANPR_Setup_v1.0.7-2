# ANPR Kod Dosyaları – Kısa Açıklamalar

Bu belge çalışan kodu değiştirmez. Projedeki uygulama kodu, kurulum betikleri,
ayar dosyaları ve testlerin ne yaptığını dosya bazında kısa olarak açıklar.
`data/` altındaki veritabanı, günlükler ve tarayıcı profili kullanıcı/çalışma
verisidir; kaynak kod değildir ve bu listeye dahil edilmemiştir.

## Genel akış

```text
Kamera / yüklenen görüntü
  -> detector (plaka alanı)
  -> OCR (plaka metni)
  -> postprocess (Türkiye formatı, düzeltme, zaman filtresi)
  -> pipeline
  -> API + yerel SQLite
  -> senkronizasyon kuyruğu -> isteğe bağlı uzak HTTP POST
```

## Ana uygulama paketi

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/__init__.py` | Paket sürümünü okur ve uygulamanın sürüm bilgisini sağlar. |
| `src/anpr/config.py` | `.env` ayarlarını `Settings` nesnesine yükler; cooldown, veritabanı, API ve uzak senkronizasyon varsayılanları buradadır. |
| `src/anpr/cli.py` | Komut satırı girişidir: sürüm, ayar dökümü, pepper üretme, tek görüntü analizi, normal sunucu ve pencere-bağımlı `window-server` komutlarını çalıştırır. |
| `src/anpr/logging.py` | Metin veya JSON biçiminde uygulama loglamasını kurar. |
| `src/anpr/observability.py` | Prometheus metriklerini üretir; ayarlanmışsa OpenTelemetry izlemeyi etkinleştirir. |
| `src/anpr/pipeline.py` | Detector, OCR ve son işleme adımlarını tek akışta birleştirir; görüntüden plaka okuma sonucunu üretir. |

## Detector – plaka alanını bulma

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/detector/__init__.py` | Detector alt paketini tanımlar. |
| `src/anpr/detector/base.py` | Ortak `BBox`, `Detection` veri tiplerini ve detector arayüzünü tanımlar. |
| `src/anpr/detector/fast_alpr.py` | Fast-ALPR modelini yükler, çalıştırır ve ham model sonucunu standart `Detection` biçimine çevirir. |

## OCR – plaka metnini okuma

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/ocr/__init__.py` | OCR alt paketini tanımlar. |
| `src/anpr/ocr/base.py` | OCR sonucu veri tipini ve ortak okuyucu arayüzünü tanımlar. |
| `src/anpr/ocr/fast_plate.py` | Fast-ALPR OCR modelini kullanarak plaka kırpımından metin ve güven puanı üretir. |

## Son işleme – plaka kalitesini artırma

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/postprocess/__init__.py` | Son işleme alt paketini tanımlar. |
| `src/anpr/postprocess/confusion.py` | OCR'nin karıştırdığı `0/O`, `1/I` gibi karakterler için olası düzeltmeleri üretir. |
| `src/anpr/postprocess/dewarp.py` | Eğik veya perspektifi bozulmuş plaka görüntüsünü düzeltmeye çalışır. |
| `src/anpr/postprocess/temporal.py` | Birden çok karedeki sonuçları oylayarak daha kararlı plaka metni seçer. |
| `src/anpr/postprocess/turkish.py` | Türkiye plaka biçimini doğrular, il kodu ve plaka bölümlerini ayrıştırır. |

## Takip ve depolama

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/tracker/__init__.py` | Takipçi alt paketini tanımlar. |
| `src/anpr/tracker/iou.py` | Kutu kesişim oranı (IoU) ile kareler arasındaki araç/plaka takibini yapar. |
| `src/anpr/storage/__init__.py` | Depolama alt paketini tanımlar. |
| `src/anpr/storage/hashing.py` | Plaka metninden pepper kullanarak güvenli HMAC hash üretir. |
| `src/anpr/storage/models.py` | SQLModel üzerinden kalıcı plaka tespit tablosunun veri modelini tanımlar. |
| `src/anpr/storage/repository.py` | Veritabanını başlatır, tespit kayıtlarını yazar ve isteğe bağlı eski kayıt silme işini yürütür. |

## Kamera kaynağı ayarları

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/camera/__init__.py` | Kamera alt paketini tanımlar. |
| `src/anpr/camera/sources.py` | `config/camera_sources.json` dosyasını okur, RTSP kaynaklarını doğrular ve sadece etkin olanları döndürür. |
| `config/camera_sources.json` | RTSP kamera listesi için kullanıcı ayar dosyasıdır; varsayılan olarak boş liste içerir. |

## FastAPI uygulaması ve ortak parçalar

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/api/__init__.py` | API alt paketini tanımlar. |
| `src/anpr/api/app.py` | FastAPI uygulamasını kurar; başlangıçta veritabanı, senkronizasyon ve kameraları başlatır, kapanışta güvenli biçimde durdurur. |
| `src/anpr/api/deps.py` | Model, repository ve asenkron kilit gibi ortak bağımlılıkları API endpoint'lerine verir. |
| `src/anpr/api/middleware.py` | Her isteğe izleme kimliği ekler ve HTTP süre/istek metriklerini toplar. |
| `src/anpr/api/window_lifecycle.py` | Windows pencere-bağımlı modda açık dashboard pencerelerini sayar; son pencere kapanınca backend kapanışını ister. |

## API endpoint dosyaları

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/api/routes/__init__.py` | API route alt paketini tanımlar. |
| `src/anpr/api/routes/health.py` | `/health` ve `/version` endpoint'lerini sunar; backend/pencere durumunu döndürür. |
| `src/anpr/api/routes/infer.py` | `/infer` endpoint'i ile yüklenen tek görüntü üzerinde plaka analizi yapar. |
| `src/anpr/api/routes/detections.py` | `/detections` endpoint'i ile ORM üzerinden son tespit kayıtlarını listeler. |
| `src/anpr/api/routes/detection_logs.py` | Yerel SQLite tespit günlüğünü, global son-plaka cooldown'ını ve uzak sunucu senkronizasyon kuyruğunu yönetir. POST JSON'u burada üretilir. |
| `src/anpr/api/routes/camera_sources.py` | RTSP kamera ekleme, düzenleme, silme ve listeleme API'sidir; RTSP parola bilgisini listelerde maskeler. |
| `src/anpr/api/routes/rtsp_cameras.py` | RTSP akışlarını arka planda okur; durum, JPEG görüntü ve MJPEG yayın endpoint'lerini sağlar. |
| `src/anpr/api/routes/usb_cameras.py` | USB kameraları keşfeder, kareleri arka planda okur; görüntü/MJPEG ve serbest bırakma endpoint'lerini sağlar. |
| `src/anpr/api/routes/stream.py` | WebSocket üzerinden gerçek zamanlı kameradan plaka okuma olaylarını dashboard'a aktarır. |
| `src/anpr/api/routes/system_control.py` | Sadece yerel ve aynı-origin yetkili WebSocket bağlantısına izin verir; dashboard pencere varlığını backend'e bildirir. |

### `detection_logs.py` içindeki önemli parçalar

- `create_detection_log`: Bir tespiti yerel veritabanına ve uzak senkronizasyon kuyruğuna tek işlemde yazar.
- `reset_cooldown_state`: Backend yeniden başlarken son-plaka cooldown bilgisini sıfırlar.
- `reset_interrupted_sync_claims`: Kapanış sırasında yarım kalmış gönderimleri yeniden bekleyen duruma alır.
- `_build_sync_payload`: Uzak sunucuya gidecek JSON'u oluşturur.
- `sync_pending_once`: Kuyruktaki kayıtları HTTP POST ile gönderir; başarılıysa senkronize olarak işaretler.
- `remote_sync_supervisor`: `.env` içindeki URL/token değişikliklerini izler ve gönderim işçisini yönetir.
- `get_sync_status`: Dashboard'ın senkronizasyon durumunu göstermesi için özet bilgi üretir.

## Web arayüzü

| Dosya | Kısa görev |
| --- | --- |
| `src/anpr/api/templates/index.html` | Tek sayfalı dashboard'dur: kamera yönetimi, canlı görüntü, tespit listesi, ayarlar ve pencere-varlık WebSocket kodunu içerir. |
| `src/anpr/api/static/style.css` | Dashboard görünümü, responsive düzeni, renkleri ve bileşen stillerini tanımlar. |

## Windows başlatma ve kurulum

| Dosya | Kısa görev |
| --- | --- |
| `ANPR_KURULUM_WINDOWS.bat` | Windows kurulum PowerShell betiğini yönetici yetkisiyle başlatan giriş dosyasıdır. |
| `ANPR_BASLAT_WINDOWS.bat` | Kurulmuş uygulamanın Windows başlatıcısını çalıştırır ve hata kodunu geri iletir. |
| `installer/windows/install_windows.ps1` | Python/venv bağımlılıklarını kurar, eski kullanıcı verilerini yedekler, yeni sürümü kurar, `.env` ve kısayolları hazırlar. |
| `installer/windows/start_anpr_windows.ps1` | Tek backend kuralını uygular, gerçek ANPR backend sürecini doğrular, dashboard penceresini açar ve çift/zombi süreçleri engeller. |
| `installer/windows/launch_anpr_windows.vbs` | Başlatıcıyı görünür PowerShell penceresi açmadan asenkron çalıştırır. |
| `installer/windows/create_shortcut_windows.ps1` | Masaüstü ve Windows Başlangıç klasörü kısayollarını oluşturur/günceller. |

## Linux başlatma ve kurulum

| Dosya | Kısa görev |
| --- | --- |
| `ANPR_KURULUM_LINUX.sh` | Windows BAT dosyası gibi Linux kurulumunun tek kullanıcı giriş noktasıdır. |
| `ANPR_BASLAT_LINUX.sh` | Linux'ta kurulu ANPR başlatıcısını çağırır. |
| `installer/linux/install_linux.sh` | Linux kurulumunun asıl bağımlılık, dosya, servis ve masaüstü işlemlerini yürütür. |
| `installer/linux/start_anpr_linux.sh` | Masaüstünde doğrulanmış pencereye bağlı backend'i ve tek uygulama penceresini başlatır. |
| `installer/linux/create_desktop_shortcut.sh` | Linux masaüstü kısayolunu ve oturum açılışında dashboard açma ayarını oluşturur. |

> Not: Linux masaüstü modu da Windows gibi backend'i yalnızca dashboard penceresi açıkken çalıştırır; ekransız Linux kurulumunda systemd sunucu modu kullanılır.

## Paketleme ve kurulum bilgileri

| Dosya | Kısa görev |
| --- | --- |
| `installer/package/build_release.ps1` | Dağıtım paketini oluşturur; `.env`, veritabanı, log ve kamera kimlik bilgilerini pakete almamak için filtre uygular. |
| `installer/common/installer_config.json` | Uygulama adı, sürüm, varsayılan kurulum klasörleri ve yerel URL gibi kurulum metadatasını tutar. |
| `installer/common/version.json` | Sürüm numarasını tutar. |
| `installer/README_INSTALLER.txt` | Kurulum/başlatıcı davranışına ilişkin kısa teknik notları içerir. |

## Testler

| Dosya | Kısa görev |
| --- | --- |
| `tests/test_camera_sources_safety.py` | Bozuk veya eksik kamera ayarlarının uygulama başlangıcını bozmamasını test eder. |
| `tests/test_detection_sync.py` | Yerel kayıt, global cooldown, kuyruk, HTTP POST ve idempotent tekrar gönderim kurallarını test eder. |
| `tests/test_performance_safety.py` | Model erişim kilidi, event loop bloklamama, veritabanı yolu ve kamera kapanış davranışını test eder. |
| `tests/test_remote_sync_hot_reload.py` | Çalışırken `.env` URL/token değişince uzak senkronizasyonun doğru açılıp kapanmasını test eder. |
| `tests/test_remote_sync_reliability.py` | Ağ hatası, iptal, geri deneme, token gizliliği ve kuyruk güvenilirliğini test eder. |
| `tests/test_window_lifecycle.py` | Pencere varlığı WebSocket'i, yetkilendirme, son pencere sonrası kapanış ve yarım kalmış kuyruk işlerini test eder. |

## Kök dosyalar ve teknik belgeler

| Dosya | Kısa görev |
| --- | --- |
| `.env.example` | `.env` için açıklamalı ayar şablonudur. |
| `pyproject.toml` | Python paket, araç ve test yapılandırmasını içerir. |
| `requirements.txt` | Çalışma zamanı Python bağımlılıklarını listeler. |
| `README.md` | Hızlı başlangıç, kullanım ve uzak senkronizasyon açıklamasıdır. |
| `KULLANIM_KILAVUZU.txt` | Son kullanıcı kullanım yönergeleridir. |
| `ANPR_KURULUM_NOTU.txt` | Kurulumla ilgili kısa notları içerir. |
| `GUVENLIK_NOTU.txt` ve `SECURITY.md` | Güvenlik ve sorumlu kullanım notlarıdır. |
| `PROJE_TEKNIK_RAPORU.md` | Projenin daha ayrıntılı teknik raporudur. |
| `OPTIMIZASYON_RAPORU_2026-07-14.md` | Performans/optimizasyon çalışmalarını açıklar. |
| `CHANGELOG.md` | Sürüm değişiklik geçmişidir. |
| `LICENSE` | Lisans metnidir. |
| `KVKK_AYDINLATMA_METNI.md` | KVKK aydınlatma metnidir. |

## Kısa bakım notu

- Ayar değiştirmek için kaynak kod yerine `C:\ANPR_SYSTEM\.env` kullanın.
- Kamera eklemek için web panelini kullanın; bilgiler `config/camera_sources.json` içinde tutulur.
- Uzak sunucu kapalıyken kayıtlar silinmez; `data/anpr.db` içindeki kuyrukta bekler.
- Dağıtım paketi oluşturulurken `.env`, kamera şifreleri ve veritabanı paketlenmemelidir.
