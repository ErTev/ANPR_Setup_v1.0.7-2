# ANPR v1.0.7 — Eksiksiz Proje ve Kod İnceleme Raporu

Rapor tarihi: 16.07.2026  
İncelenen kök: `ANPR_Setup_v1.0.7`  
İncelenen gerçek proje/dağıtım dosyası: 72  

## 1. Raporun kapsamı

Bu rapor; uygulama kaynak kodunu, web arayüzünü, REST ve WebSocket API'lerini, RTSP/IP ve
USB kamera katmanlarını, plaka tespit/OCR hattını, iki veritabanı kayıt mekanizmasını,
Windows ve Linux kurulum/başlatma zincirlerini, paketleme betiğini, testleri, güvenlik ve
KVKK belgelerini ve kökteki tüm yardımcı dosyaları açıklar.

`.git`, `.ruff_cache`, `__pycache__`, `.pyc`, kurulu `.venv`, `data` ve `logs` içindeki
dosyalar kaynak kod değildir. Bunlar sırasıyla sürüm kontrol metadatası, analiz önbelleği,
Python bytecode'u, sanal ortam, çalışma verisi ve çalışma günlükleridir. Dağıtım betiği
bunları ZIP paketinden özellikle dışlar. Bu artefaktların rolü ayrıca raporlanmıştır ancak
ikili `.pyc` içeriği kaynak dosya gibi satır satır yorumlanmamıştır.

## 2. Sistemin amacı ve genel mimarisi

Sistem, IP/RTSP veya USB kameradan kare alır; tarayıcı arayüzünde canlı görüntü gösterir;
kareleri plaka dedektörü ve OCR modeline yollar; Türk plaka biçimini doğrular; sonucu
kameraya göre ekranda listeler ve SQLite veritabanına kaydeder.

```text
IP kamera ----RTSP/FFmpeg----> RtspFrameHub ---+--> MJPEG canlı görüntü
                                                +--> JPEG snapshot --+
USB kamera ---OpenCV---------> UsbFrameHub ----+--> MJPEG/snapshot   |
                                                                      v
Tarayıcı zamanlayıcısı --> POST /api/v1/infer --> YOLO dedektör --> OCR
                                                                      |
                                                                      v
                                                Türk plaka ayrıştırma/düzeltme
                                                                      |
                                           +--------------------------+------------------+
                                           v                                             v
                              Ekrandaki son 3 / son 50                         detection_logs
                              ve tarih/kamera araması                         SQLite tablosu
```

Ayrı bir gelişmiş akış da vardır: `/ws/stream` WebSocket'i JPEG karelerini `Pipeline`
sınıfına verir; IoU takip ve zamansal oylama yaptıktan sonra yalnız doğrulanan plakanın
HMAC özetini `detections` tablosuna yazar. Mevcut ana web paneli bu WebSocket hattını
kullanmamakta; snapshot + `/api/v1/infer` + `detection_logs` hattını kullanmaktadır.

## 3. Çalışma zamanındaki ana bileşenler

### 3.1 Uygulama başlangıcı

`anpr.api.app:create_app` FastAPI uygulamasını kurar. Lifespan başlangıcında:

1. `.env` ve `ANPR_` ortam değişkenleri okunur.
2. Yapılandırılmış loglama hazırlanır.
3. Tek bir `asyncio.Lock` oluşturulur.
4. `FastAlprDetector` ve `FastPlateOcr` modelleri birer kez yüklenir.
5. SQLModel/SQLAlchemy motoru açılır ve `detections` tablosu hazırlanır.
6. Ham arayüz geçmişi için `detection_logs` tablosu ve indeksleri hazırlanır.
7. Aktif RTSP kameraların hub thread'leri önceden başlatılır.
8. Saklama politikası etkinse periyodik silme görevi çalıştırılır.

Kapanışta RTSP ve USB hub'ları beklenerek durdurulur, retention görevi iptal edilir ve
veritabanı motoru kapatılır.

### 3.2 Model hattı

Varsayılan dedektör `yolo-v9-t-384-license-plate-end2end`, OCR modeli
`cct-s-v2-global-model`dır. OpenCV görüntüsü BGR biçiminde dedektöre verilir. Dedektör
plaka kutularını üretir; kutular kırpılır; OCR karakter ve güven skorlarını döndürür.
Metin boşluklardan arındırılır, büyük harfe çevrilir ve Türk plaka biçimine göre kontrol
edilir. İlk kontrol başarısızsa `0/O`, `1/I/L`, `5/S`, `8/B`, `2/Z`, `6/G` benzerlikleri
harf/rakam konumuna göre düzeltilerek yeniden denenir.

### 3.3 Eşzamanlılık ve performans

- HTTP inference CPU işini `asyncio.to_thread` ile event loop dışında çalıştırır.
- HTTP ve WebSocket aynı model nesnelerini kullandığı için model erişimi ortak kilitle
  seri hale getirilir.
- WebSocket kuyruğu en fazla dört karedir; dolduğunda eski kare düşürülür. Böylece canlı
  akışın geriden gelmesi engellenir.
- RTSP hub kaynağı sürekli okur fakat JPEG'i yaklaşık 15 FPS sınırında üretir
  (`0.066` saniye).
- USB backend 30 FPS talep eder; okuma döngüsünde `0.03` saniye bekleme vardır. Gerçek FPS
  kameranın/sürücünün desteklediği değerle sınırlıdır.
- Ana web paneli varsayılan olarak RTSP tespitini 1600 ms, USB tespitini 1200 ms
  aralıkla çalıştırır. Bunlar canlı görüntü FPS'i değil, inference çağrısı sıklığıdır.
  Değerler Yapılandırma ekranından çalışma sırasında değiştirilebilir ve
  `config/runtime_configuration.json` dosyasında kalıcı tutulur.

## 4. Yapılandırma ve bağımlılıklar

### `.env.example`

Tüm `ANPR_` ayarlarının örneğidir. Log seviyesi/formatı, kare atlama, USB/RTSP işleme
aralıkları, minimum takip süresi, model adları, veritabanı URL'si, HMAC pepper,
retention, API host/port, yükleme boyutu, CORS ve isteğe bağlı OpenTelemetry ayarlarını
belgeler. Gerçek `.env` repoya konmamalıdır.

### `pyproject.toml`

Hatchling ile paketlenen `anpr-pipeline` Python projesinin merkez tanımıdır. Python
3.11–3.13 aralığını, çalışma bağımlılıklarını, `anpr` CLI girişini, wheel/sdist kapsamını,
GPU/Paddle/OTel opsiyonel gruplarını, geliştirme bağımlılıklarını ve Ruff, Pyright,
Pytest, Coverage kurallarını tanımlar.

### `requirements.txt`

Kurucuların pip ile yüklediği düz bağımlılık listesidir: fast-alpr, fast-plate-ocr,
ONNX Runtime, FastAPI/Uvicorn, Pydantic, SQLModel/aiosqlite, OpenCV headless, NumPy,
Jinja2, Typer/Rich, Prometheus istemcisi ve yardımcı paketler.

### `config/camera_sources.json`

Dağıtımdaki güvenli, boş RTSP kamera deposudur: `{"rtsp_sources": []}`. Çalışma sırasında
kamera yöneticisi bu dosyaya gerçek RTSP URL'lerini yazar. Şifre dosyada düz metin olarak
bulunur; yalnız API yönetim çıktısında maskelenir.

## 5. Python paketinin dosya bazında açıklaması

### Paket kökü

- `src/anpr/__init__.py`: `__version__` değerini üretir. Önce üst dizinlerdeki
  `installer/common/version.json` aranır; bulunamazsa sabit `1.0.7`, en son paket
  metadatası kullanılır. Amaç eski wheel metadatasının yanlış sürüm göstermesini önlemektir.
- `src/anpr/config.py`: Pydantic `Settings` sınıfıdır. `.env` yükler, `ANPR_` önekini
  uygular, sayısal sınırları doğrular ve boş pepper için geçici güvenli değer üretir.
- `src/anpr/logging.py`: structlog'u renkli konsol veya JSON çıktısına göre yapılandırır;
  request context değerlerini log satırlarına birleştirir.
- `src/anpr/observability.py`: Prometheus request, latency, inference, detection,
  confirmed-plate ve aktif WebSocket metriklerini tanımlar. OTLP adresi varsa OpenTelemetry
  FastAPI instrumentation kurar.
- `src/anpr/cli.py`: Typer CLI'dır. `version`, `dump-config`, `generate-pepper`, tek
  görselde `infer` ve Uvicorn `serve` komutlarını sağlar. Tablo veya JSON çıktı verebilir.
- `src/anpr/pipeline.py`: Ortak inference çekirdeğidir. `infer_image` tek görüntü hattını;
  `Pipeline` kare atlama, takip, dewarp, OCR ve zamansal oylamalı async akışı yürütür.
  `sr_min_plate_width` altında gerçek super-resolution henüz yoktur; kodda entegrasyon
  noktası/stub bulunmaktadır.

### Dedektör

- `src/anpr/detector/__init__.py`: `Detection`, `Detector` ve `FastAlprDetector` dışa aktarır.
- `src/anpr/detector/base.py`: `BBox`, `Detection` veri sınıflarını ve `Detector`
  protokolünü tanımlar. Kutu ölçümü, kırpma, xyxy/xywh dönüşümü ve görüntü sınırına
  kırpma burada yapılır.
- `src/anpr/detector/fast_alpr.py`: fast-alpr `LicensePlateDetector` adaptörüdür. Ham
  model sonucunu proje `Detection` tipine çevirir ve kutuları görüntü sınırlarında tutar.

### OCR

- `src/anpr/ocr/__init__.py`: OCR genel tiplerini ve varsayılan adaptörü dışa aktarır.
- `src/anpr/ocr/base.py`: `OcrResult` ve `PlateReader` protokolünü tanımlar.
- `src/anpr/ocr/fast_plate.py`: `LicensePlateRecognizer` adaptörüdür. Tekli/toplu OCR
  yapar; karakter olasılıklarını tuple olarak saklar ve ortalamasını genel güven skoru yapar.

### Son işleme

- `src/anpr/postprocess/__init__.py`: Türk plaka ayrıştırıcı, confusion düzeltici ve
  temporal voter için toplu import yüzeyidir.
- `src/anpr/postprocess/confusion.py`: Rakam beklenen konumda harfi, harf beklenen konumda
  rakamı görsel benzerine çevirir; 1/2/3 harfli olası plaka bölünmelerini üretir.
- `src/anpr/postprocess/dewarp.py`: Plaka kırpımını en-boy oranını koruyarak 64 piksel
  yüksekliğe getirir. Perspektif düzeltme yapmaz; ileride gerçek köşe dönüşümüne ayrılmıştır.
- `src/anpr/postprocess/temporal.py`: Her track için son okumaları tutar. Minimum dwell
  sonrası en güvenli ilk K okumanın karakter bazlı ağırlıklı çoğunluğunu üretir.
- `src/anpr/postprocess/turkish.py`: 01–81 il kodu sözlüğü, Türk plaka regex'i ve
  `TurkishPlate` tipidir. Metni il, harf, rakam ve kanonik biçime ayırır.

### Takip

- `src/anpr/tracker/__init__.py`: `IoUTracker` dışa aktarır.
- `src/anpr/tracker/iou.py`: Sabit kameralara uygun hafif greedy IoU takipçisidir.
  Kutuları en iyi örtüşmeye göre track ID'ye bağlar; eşleşmeyenlere yeni ID verir ve
  `max_age` üzerindeki eski track'leri siler. Kalabalık MOT senaryoları için ByteTrack
  seviyesinde bir takipçi değildir.

### Depolama

- `src/anpr/storage/__init__.py`: ORM modeli, repository, hashing ve DB başlatmayı dışa aktarır.
- `src/anpr/storage/hashing.py`: Boşluksuz/büyük harf plaka metnini deployment pepper ile
  HMAC-SHA256 yapar. Aynı plaka aynı özeti verir fakat pepper olmadan geri döndürülemez.
- `src/anpr/storage/models.py`: SQLModel `detections` tablosudur. Zaman, track, HMAC,
  il kodu, güven, bbox ve confirmed alanlarını tutar; ham plaka alanı içermez.
- `src/anpr/storage/repository.py`: Async SQLAlchemy motoru ve repository katmanıdır.
  Tablo kurar, kayıt ekler, son kayıtları listeler ve retention etkinse eski kayıtları siler.

### Kamera kaynakları

- `src/anpr/camera/__init__.py`: Şu anda boş paket işaretleyicisidir.
- `src/anpr/camera/sources.py`: `config/camera_sources.json` veya
  `ANPR_CAMERA_SOURCES_FILE` yolundan RTSP kayıtlarını okur. `RtspCameraSource` veri sınıfına
  dönüştürür ve yalnız etkin/geçerli kaynakları filtreleyebilir.

## 6. FastAPI ve route dosyaları

### API çekirdeği

- `src/anpr/api/__init__.py`: `create_app` fabrikasını paket dışına sunar.
- `src/anpr/api/app.py`: FastAPI fabrikası, lifespan, CORS, middleware, router kayıtları,
  `/`, `/metrics`, static ve template kurulumunun merkezidir.
- `src/anpr/api/deps.py`: Settings, detector, OCR, repository ve inference lock için
  process-wide singleton saklar. Lifespan kurulmadan erişilirse açık hata üretir.
- `src/anpr/api/middleware.py`: İstek başına `X-Request-ID` bağlar; `/metrics` haricindeki
  HTTP istek sayısı ve gecikmesini Prometheus'a yazar.
- `src/anpr/api/routes/__init__.py`: Boş route paket işaretleyicisidir.

### Endpoint özeti

| Yöntem | Yol | Görev |
|---|---|---|
| GET | `/` | Tek sayfalık web paneli |
| GET | `/health` | Durum ve sürüm |
| GET | `/version` | Cache kapalı sürüm cevabı |
| GET | `/metrics` | Prometheus metrikleri |
| POST | `/api/v1/infer` | Yüklenen JPEG/PNG üzerinde tespit ve OCR |
| WS | `/ws/stream` | JPEG kare akışı, takip/oylama ve HMAC kayıt |
| GET | `/api/v1/detections` | HMAC tabanlı son ORM kayıtları |
| GET/POST | `/api/v1/camera-sources` | Kamera listeleme/ekleme |
| GET | `/api/v1/camera-sources/manage` | Maskeli URL'li yönetim listesi |
| PUT/DELETE | `/api/v1/camera-sources/{id}` | Güncelleme, aktif/pasif, silme |
| GET | `/api/v1/rtsp-cameras/{id}/status` | Hub hazır/hata durumu |
| GET | `/api/v1/rtsp-cameras/{id}/snapshot` | Son RTSP JPEG karesi |
| GET | `/api/v1/rtsp-cameras/{id}/mjpeg` | RTSP canlı MJPEG |
| GET | `/api/v1/usb-cameras` | USB kameraları tara/listele |
| GET | `/api/v1/usb-cameras/{id}/snapshot` | Son USB JPEG karesi |
| GET | `/api/v1/usb-cameras/{id}/mjpeg` | USB canlı MJPEG |
| POST | `/api/v1/usb-cameras/{id}/release` | Backend kamera tutamacını bırak |
| POST | `/api/v1/detection-logs` | Arayüz için ham tespit kaydı |
| GET | `/api/v1/detection-logs/recent` | Tarih/kamera filtreli son kayıtlar |
| GET | `/api/v1/detection-logs/search` | Plaka/tarih/kamera araması |

### Route dosyaları

- `health.py`: Sağlık ve sürüm cevaplarını üretir; sürüm cevabının cache'lenmesini engeller.
- `infer.py`: Upload boyutu ve görsel geçerliliğini kontrol eder, OpenCV ile decode eder,
  model kilidi altında inference çalıştırır ve Pydantic sonuç modelleri döndürür.
- `detections.py`: ORM/HMAC `detections` tablosunu `limit` ve `confirmed_only` ile listeler.
- `stream.py`: WebSocket producer/consumer, bounded queue, `Pipeline`, metrik ve yalnız
  bir kez HMAC kayıt akışını yönetir.
- `camera_sources.py`: Kamera JSON dosyasını RLock altında okur/yazar. Yazma geçici dosya,
  `fsync` ve atomik `os.replace` ile yapılır. ID çakışması, `rtsp://` öneki ve maskeli
  şifre kontrol edilir. Değişiklik sonrası çalışan hub anında uzlaştırılır.
- `detection_logs.py`: Ana panelin ham plaka geçmişidir. SQLite yolunu mutlak veya
  `ANPR_APP_ROOT` göreli çözer; transaction/rollback uygular; tablo ve üç indeks kurar;
  ekleme, son 50 ve arama işlemlerini yapar.
- `rtsp_cameras.py`: FFmpeg TCP ile her kamera için bir `RtspFrameHub` thread'i tutar.
  Open/read timeout kullanır, kopunca yeniden bağlanır, son JPEG ve hata durumunu kilitle
  saklar. Kaynağı sürekli okuyarak buffer büyümesini engeller ve JPEG üretimini yaklaşık
  15 FPS ile sınırlar.
- `usb_cameras.py`: Windows'ta DirectShow/Media Foundation, Linux'ta V4L2 profillerini
  dener. MJPEG 1280×720, MJPEG 640×480, ham 640×480 ve sürücü varsayılanı sırasıyla
  denenir; 30 FPS ve buffer=1 talep edilir. Linux'ta aynı fiziksel `/dev/video*`
  düğümleri gruplanır. Hub, snapshot, MJPEG, release ve güvenli kapanış sağlar.

## 7. Web arayüzü

### `src/anpr/api/templates/index.html`

Bu dosya HTML, yaklaşık 850 satır dahili CSS ve yaklaşık 2.300 satır vanilla JavaScript'i
tek yerde taşır. Başlıca ekranlar:

- Üst bar: ürün adı, plaka/tarih/kamera araması, yenile ve tümünü durdur.
- Sol panel: seçilen kameraya göre son 50 tespit.
- Ana panel: dinamik kamera kartları, canlı görüntü, kaynak seçimi, başlat/durdur ve
  kamera başına son üç tespit.
- Kamera yönetimi modalı: IP kamera ekle, düzenle, aktif/pasif yap ve sil.
- Alt bar: KVKK uyarısı, kamera yönetimi, Swagger docs, health ve sürüm.

JavaScript'in önemli görevleri:

- API ve tarayıcıdan USB/RTSP kaynaklarını toplamak.
- `localStorage` anahtarı `anpr_camera_windows_v2` ile pencere düzenini saklamak.
- Kamera kartlarını kaynaklara göre eklemek/silmek ve seçim değişince akışı değiştirmek.
- RTSP/USB MJPEG görüntülerini göstermek; browser fallback'te `getUserMedia` kullanmak.
- Snapshot'ı `FormData` ile `/api/v1/infer` endpoint'ine göndermek.
- Aynı sonucu altı saniyelik cooldown içinde tekrar eklememek.
- Kamera kartında son 3, sol panelde son 50 sonucu göstermek.
- Ham tespiti `detection_logs` API'sine yazmak ve DB'den yeniden yüklemek.
- Plaka, tarih ve kamera filtresiyle geçmiş aramak.
- Gün değişimini 30 saniyede bir/sekme görünür olduğunda kontrol edip bugünün arayüzünü
  sıfırlamak.
- Kamera yönetimi değişikliklerinde yalnız ilgili RTSP kartlarını uzlaştırmak; çalışan USB
  kartlarını gereksiz yere yeniden başlatmamak.
- İlk açılışta bütün kameraları başlatmak ve bekleyen ağ kamerasını üç saniye sonra bir
  kez daha denemek.

### `src/anpr/api/static/style.css`

Daha küçük, eski/genel koyu temalı upload/video/card stilleridir. FastAPI `/static` altında
sunmaktadır fakat güncel `index.html` bu dosyaya `<link>` vermeyip tüm görünümü dahili
`<style>` ile tanımlar. Bu nedenle mevcut ana panelde fiilen kullanılmayan legacy CSS
niteliğindedir.

## 8. Veritabanı ve veri yaşam döngüsü

Projede aynı SQLite dosyasında iki farklı kayıt yaklaşımı vardır:

### `detections` tablosu

WebSocket `Pipeline` tarafından kullanılır. Ham plaka yerine HMAC, zaman, track, il kodu,
güven ve bbox saklar. `retention_worker` yalnız bu ORM tablosunu temizler.

### `detection_logs` tablosu

Ana web paneli tarafından kullanılır. `plate_text`, `raw_text`, kamera adı/ID'si, il,
güven, durum ve kaynak tipi ham biçimde saklanır. Arayüzdeki son 50 ve geçmiş araması
buradan gelir. Bu tablo için otomatik retention uygulanmamaktadır.

Windows yolu `C:\ANPR_SYSTEM\data\anpr.db`, Linux yolu
`/opt/anpr-system/data/anpr.db`dır. Kurucular DB, `-wal`, `-shm` dosyaları ve eski
kayıtların HMAC tutarlılığı için pepper değerini korur; kamera config, log, venv ve diğer
runtime verilerini temizler.

## 9. Windows kurulum ve başlatma dosyaları

- `ANPR_KURULUM_WINDOWS.bat`: Kullanıcı giriş noktasıdır. Kendi klasörüne geçer, gerekli
  PowerShell dosyasını kontrol eder, yönetici değilse UAC ile yükseltilmiş CMD içinde
  kendini yeniden açar ve `install_windows.ps1` sonucunu yönetir. Başarıda otomatik kapanır,
  hatada mesajı göstermek için bekler.
- `installer/windows/install_windows.ps1`: Ana Windows kurucusudur. Python adaylarını PATH,
  launcher, registry ve bilinen konumlardan tarar; sağlam x64 Python 3.11 bulamazsa 3.11.9
  indirip sessiz kurar. Eski ANPR süreç/görevlerini ve 8000 port sahibini durdurur; tüm eski
  kısayolları temizler; DB/pepper yedeği alır; `C:\ANPR_SYSTEM` için güvenlik kontrolünden
  sonra eski kurulumu tamamen siler; yeni dosyaları kopyalar; runtime klasörlerine masaüstü
  kullanıcısı için Modify izni verir; venv/paket/preflight hazırlar; kısayol oluşturur;
  backend'i başlatır, HTTP health kontrol eder ve uygulama penceresini açar.
- `installer/windows/create_shortcut_windows.ps1`: Masaüstü ve kullanıcının Startup
  klasörüne `wscript.exe -> launch_anpr_windows.vbs` zincirli `.lnk` oluşturur.
- `installer/windows/launch_anpr_windows.vbs`: PowerShell başlatıcıyı konsolsuz çalıştırır
  ve bitmesini bekler.
- `installer/windows/start_anpr_windows.ps1`: Doğru sürüm backend çalışmıyorsa 8000 portunu
  boşaltır, gizli Uvicorn başlatır ve en fazla 600 saniye bekler. Edge/Chrome'u ayrı
  `data/browser-profile` ile app modunda açar. Aynı anda tek panel penceresine izin verir;
  panelin kimliği doğrulanmış WebSocket bağlantısı kesildiğinde backend güvenli kapanır.
- `ANPR_BASLAT_WINDOWS.bat`: PowerShell başlatıcıya giden yardımcı BAT'tır. Normal kullanıcı
  için esas yol masaüstü kısayoludur.

## 10. Linux kurulum ve başlatma dosyaları

- `ANPR_KURULUM_LINUX.sh`: Windows'taki kök BAT dosyası gibi kullanıcının çalıştırdığı
  tek Linux giriş noktasıdır; gerçek işi `installer/linux/install_linux.sh`ye devreder.
- `installer/linux/install_linux.sh`: `set -Eeuo pipefail`, hata trap'i ve DB güvenlik
  yedeğiyle çalışan ana Linux kurucusudur. Sudo yetkisini bir kez alır, gerçek masaüstü kullanıcısını
  belirler, apt/dpkg kilidini silmeden bekler, Debian/Fedora/Arch paketlerini kurar, uvcvideo
  yükler, kullanıcıyı video/render gruplarına ekler, uyumlu Python 3.11–3.13 seçer. Eski
  servisi/kısayolları durdurur; DB/pepper alır; `/opt/anpr-system` güvenlik kontrolünden sonra
  tamamen siler; yeni kaynağı rsync eder; venv/pip kurar; config ve DB yazılabilirliğini
  test eder; modelleri önceden yükler ve sağlık/USB kamera kontrolü yapar. Masaüstü
  kurulumunda kalıcı systemd birimini devre dışı bırakıp Windows ile aynı pencereye bağlı
  başlatıcıyı kullanır. Grafik oturumu olmayan kurulumda systemd servisini etkinleştirir.
- `installer/linux/anpr.service`: Uvicorn'u kurulum kullanıcısıyla, `/opt/anpr-system`
  çalışma dizininde çalıştıran ekransız/sunucu modu birimidir. `Restart=on-failure`,
  `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`, `ProtectHome=read-only`
  uygular; yalnız data/config/logs yazılabilir.
- `installer/linux/create_desktop_shortcut.sh`: `xdg-user-dir` ile masaüstünü bulur;
  masaüstü, uygulama menüsü ve autostart `.desktop` girdilerini oluşturur; executable ve
  GNOME trusted metadata uygular.
- `installer/linux/start_anpr_linux.sh`: `/proc`, PID kaydı, çalışma dizini, kullanıcı ve
  tam komut satırı üzerinden backend kimliğini doğrular; `flock` ile eşzamanlı açılışları
  sıralar; güvenli token/UUID ile `anpr window-server` başlatır. Chromium tabanlı tarayıcıyı
  ayrı profil ve app modunda açar, yoksa masaüstünün varsayılan tarayıcısına düşer. Aynı
  anda tek panel penceresine izin verir ve son pencere kapanınca backend güvenli kapanır.
- `ANPR_BASLAT_LINUX.sh`: Kurulu/kaynak Linux başlatıcıya yönlendiren kök yardımcı dosyadır.

## 11. Ortak kurulum ve paketleme

- `installer/common/version.json`: Paket sürümünün runtime için öncelikli makine okunur
  kaynağıdır.
- `installer/common/installer_config.json`: Uygulama adı, sürüm, Windows/Linux yolları,
  URL ve otomatik başlatma tercihlerini belgeleyen ortak manifesttir. Mevcut kurucu
  betikleri değerleri doğrudan buradan okumamakta; çoğunu ayrıca sabit tutmaktadır.
- `installer/package/build_release.ps1`: `dist/ANPR_Setup_vX` ağacı oluşturur, kaynakları
  robocopy ile taşır; `.venv`, `.git`, cache, data, logs, gerçek `.env`, DB ve bytecode'u
  dışlar; ardından ZIP üretir.
- `installer/README_INSTALLER.txt`: Manuel Windows PowerShell ve Linux Bash kurulum
  komutları, desteklenen sistemler, VirtualBox ve servis kontrol notlarıdır.

## 12. Dokümantasyon ve kök yardımcı dosyalar

- `README.md`: Genel ürün tanımı, sürümden bağımsız temiz güncelleme politikası, temel
  özellikler, Windows/Linux kurulum, günlük kullanım, RTSP örneği, DB yolları ve güvenlik.
- `CHANGELOG.md`: v1.0.2 ve v1.0.7 özellik geçmişidir; birden fazla ayrı v1.0.7 başlığı
  bulunmaktadır ve bazı eski “kamera ayarları korunur” ifadeleri güncel temiz kurulumla
  uyuşmamaktadır.
- `KULLANIM_KILAVUZU.txt`: Son kullanıcı için kurulum, arayüz, kamera ekleme, adresler,
  loglar ve USB backend davranışını anlatır. Son bölümdeki config/.env korunur ifadesi
  güncel DB-only temiz kurulum politikasıyla eskimiştir.
- `ANPR_KURULUM_NOTU.txt`: Windows/Linux kurulum ve günlük kullanımın kısa özetidir.
- `GUVENLIK_NOTU.txt`: Dağıtıma gerçek parola, `.env`, DB ve log eklenmemesi; RTSP maskesi
  ve plaka verisinin kişisel veri niteliği hakkında kısa uyarıdır.
- `KVKK_AYDINLATMA_METNI.md`: Kurum tarafından doldurulması gereken veri sorumlusu,
  hukuki sebep, aktarım, saklama, ilgili kişi hakları ve tedbirler şablonudur. Ham plaka
  saklanmadığını ve 720 saat sonra silindiğini söyleyen bölümleri ana panelin
  `detection_logs` davranışıyla uyuşmamaktadır.
- `OPTIMIZASYON_RAPORU_2026-07-14.md`: Alınan DB/kod yedekleri, event-loop/model kilidi,
  JPEG decode, tablo cache'i, USB shutdown iyileştirmeleri, ölçümler, testler, riskler ve
  geri dönüş yolunu kaydeden tarihsel teknik rapordur.
- `LICENSE`: MIT lisansıdır; kullanma, değiştirme ve dağıtma izni verir, garanti sunmaz.
- `debug.log`: Chromium Crashpad'in Windows'ta kayıt dosyası açarken aldığı sekiz adet
  `Erişim engellendi (0x5)` mesajını içeren çalışma artefaktıdır. Kaynak değildir ve final
  pakete/log geçmişine dahil edilmemelidir.

## 13. Test dosyası

### `tests/test_performance_safety.py`

Dört güvenlik/performance regresyonunu kapsar:

1. İki Pipeline'ın ortak model kilidiyle aynı anda dedektöre girmediğini doğrular.
2. HTTP inference CPU işinin async event loop'u bloklamadığını gecikme eşiğiyle ölçer.
3. Göreli detection DB yolunun `ANPR_APP_ROOT/data/anpr.db` olduğunu doğrular.
4. `detection_logs` şema kontrolünün cache'lendiğini ve USB kapanışının tüm hub'ları
   bekleyerek bıraktığını doğrular.

Test kapsamı değerli fakat tüm API CRUD yollarını, RTSP reconnect'i, arayüz JavaScript'ini,
kurucuları, Türk plaka parser'ını, OCR confusion'ı, repository retention'ı ve güvenlik
senaryolarını otomatik olarak kapsamamaktadır.

## 14. Kritik teknik bulgular

### 14.1 Ham plaka saklama ile belgeler çelişiyor — yüksek önem

`storage/models.py` ve KVKK metni “ham plaka saklanmaz” yaklaşımındadır; ancak ana web
paneli `detection_logs.plate_text` ve `raw_text` alanlarına ham plaka yazar. Kullanıcının
gördüğü arama geçmişi de bu tablodandır. Bu nedenle mevcut gerçek ürün davranışı için
“ham plaka saklanmaz” beyanı doğru değildir.

### 14.2 Retention ana arayüz geçmişini temizlemiyor — yüksek önem

`ANPR_RETENTION_ENABLED/HOURS` yalnız ORM `detections` tablosuna uygulanır. Ana arayüzün
`detection_logs` tablosu otomatik silinmez. KVKK belgesindeki “süre dolunca kayıtlar
otomatik silinir” ifadesi ana kullanım yolu için geçerli değildir.

### 14.3 Kimlik doğrulama yok — yüksek önem, dağıtım bağlamına bağlı

Kamera CRUD, RTSP durum/snapshot, ham plaka geçmişi ve arama endpoint'lerinde auth yoktur.
Kurucular Uvicorn'u `127.0.0.1`e bağlayarak riski yerel makineyle sınırlar. CLI `serve`
varsayılanı ve Settings host'u `0.0.0.0` olduğundan ağda açılırsa ters proxy/auth/TLS gerekir.

### 14.4 RTSP parolası config dosyasında düz metindir — orta/yüksek önem

Yönetim API'si parolayı ekranda maskeler ama `camera_sources.json` içinde URL düz metindir.
Windows ACL ve Linux servis kullanıcısı/ProtectHome tedbirleri riski azaltır; dosya erişimi
yine yalnız gerekli hesaplarla sınırlandırılmalıdır.

### 14.5 Arayüzde `innerHTML` kullanımı — orta önem

Kamera adı, label, plaka ve il gibi değerler template string ile `innerHTML`e yazılır.
`fixText` karakter düzeltir fakat HTML escape etmez. Kötü niyetli kamera adı/DB girdisi
yerel panelde DOM XSS üretebilir. `textContent` veya merkezi escape fonksiyonu önerilir.

### 14.6 Sürüm çok yerde tekrar ediyor — orta önem

`1.0.7` BAT, PowerShell, Bash, JSON, Python, HTML, README ve kılavuzda ayrı ayrı sabittir.
`version.json` runtime önceliği sağlasa da release hazırlığında bir yeri unutma riski vardır.
Paketleme sırasında tek manifestten dosyaları üretmek/doğrulamak daha güvenlidir.

### 14.7 `_as_bool` JSON stringleri için şaşırtıcı olabilir — düşük/orta önem

`bool("false")` Python'da `True`dır. Normal UI gerçek JSON boolean gönderdiği için sorun
oluşmaz; dışarıdan elle yazılan config'te `"false"` yanlışlıkla aktif sayılabilir.

### 14.8 Doküman sürüm drift'i — orta önem

CHANGELOG/kılavuz eski config koruma politikasını içeriyor; KVKK belgesi retention ve
ham plaka konusunda koddan ayrılmıştır.

### 14.9 Kullanılmayan/legacy parçalar — düşük önem

`static/style.css` güncel panel tarafından linklenmiyor. `sr_min_plate_width` gerçek
super-resolution çalıştırmıyor. `installer_config.json` merkezi manifest gibi görünse de
kurucular tarafından okunmuyor. Bunlar ya bağlanmalı ya da açıkça legacy/gelecek işi olarak
işaretlenmelidir.

## 15. Güvenli iyileştirme öncelik sırası

1. Veri politikası kararı ver: ana panel ham plaka saklayacak mı, yalnız HMAC mı? Kod ve
   KVKK metnini aynı karara getir.
2. `detection_logs` için gerçek saklama süresi/temizleme mekanizması ekle veya otomatik
   silme beyanını kaldır.
3. Ağdan erişim olacaksa auth, TLS reverse proxy ve dar CORS uygula.
4. Arayüzde kullanıcı/DB kaynaklı tüm metinleri `textContent` veya HTML escape ile yaz.
5. Sürümü tek manifestten yönet ve release build'de bütün kopyaları doğrula.
6. Kamera config dosyası izinlerini Windows/Linux'ta test eden otomatik güvenlik testi ekle.
7. API CRUD, parser, confusion, RTSP/USB hata durumları ve retention için test kapsamını artır.
8. Eski belgeleri gerçek kurulum ve veri davranışına göre güncelle.

## 16. Eksiksiz dosya envanteri

Aşağıdaki 70 gerçek dosyanın tamamı bu raporda açıklanmıştır:

```text
.env.example
ANPR_BASLAT_LINUX.sh
ANPR_BASLAT_WINDOWS.bat
ANPR_KURULUM_LINUX.sh
ANPR_KURULUM_NOTU.txt
ANPR_KURULUM_WINDOWS.bat
CHANGELOG.md
config/camera_sources.json
debug.log
GUVENLIK_NOTU.txt
installer/common/installer_config.json
installer/common/version.json
installer/linux/anpr.service
installer/linux/create_desktop_shortcut.sh
installer/linux/install_linux.sh
installer/linux/start_anpr_linux.sh
installer/package/build_release.ps1
installer/README_INSTALLER.txt
installer/windows/create_shortcut_windows.ps1
installer/windows/install_windows.ps1
installer/windows/launch_anpr_windows.vbs
installer/windows/start_anpr_windows.ps1
KULLANIM_KILAVUZU.txt
KVKK_AYDINLATMA_METNI.md
LICENSE
OPTIMIZASYON_RAPORU_2026-07-14.md
pyproject.toml
README.md
requirements.txt
src/anpr/__init__.py
src/anpr/api/__init__.py
src/anpr/api/app.py
src/anpr/api/deps.py
src/anpr/api/middleware.py
src/anpr/api/routes/__init__.py
src/anpr/api/routes/camera_sources.py
src/anpr/api/routes/detection_logs.py
src/anpr/api/routes/detections.py
src/anpr/api/routes/health.py
src/anpr/api/routes/infer.py
src/anpr/api/routes/rtsp_cameras.py
src/anpr/api/routes/stream.py
src/anpr/api/routes/usb_cameras.py
src/anpr/api/static/style.css
src/anpr/api/templates/index.html
src/anpr/camera/__init__.py
src/anpr/camera/sources.py
src/anpr/cli.py
src/anpr/config.py
src/anpr/detector/__init__.py
src/anpr/detector/base.py
src/anpr/detector/fast_alpr.py
src/anpr/logging.py
src/anpr/observability.py
src/anpr/ocr/__init__.py
src/anpr/ocr/base.py
src/anpr/ocr/fast_plate.py
src/anpr/pipeline.py
src/anpr/postprocess/__init__.py
src/anpr/postprocess/confusion.py
src/anpr/postprocess/dewarp.py
src/anpr/postprocess/temporal.py
src/anpr/postprocess/turkish.py
src/anpr/storage/__init__.py
src/anpr/storage/hashing.py
src/anpr/storage/models.py
src/anpr/storage/repository.py
src/anpr/tracker/__init__.py
src/anpr/tracker/iou.py
tests/test_performance_safety.py
```

## 17. Sonuç

Proje, tek makinede çalışan, Windows ve Linux'a kurulabilen, RTSP/USB kamera hub'ları ile
modelleri bir kez yükleyip paylaşan işlevsel bir ANPR ürünüdür. Kamera yaşam döngüsü,
inference lock, atomik config yazımı, temiz kurulum ve systemd sertleştirmesi güçlü
noktalardır. En önemli mimari borç, HMAC tabanlı güvenli kayıt modeli ile ana panelin ham
plaka geçmişinin yan yana bulunması ve belgelerin yalnız güvenli modeli anlatmasıdır.
Üretim veya kurumsal kullanımdan önce veri saklama politikasının tekleştirilmesi,
kimlik doğrulama ve arayüz escape işlemleri öncelikli olmalıdır.
