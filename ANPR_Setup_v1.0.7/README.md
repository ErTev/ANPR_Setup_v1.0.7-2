# ANPR Plaka Tespit Sistemi

Güncel paket sürümü: **v1.0.7**

## Kurulum ve Güncelleme Politikası

Windows ve Linux kurulumları önceki sürüm numarasından bağımsız çalışır. Kurulum sırasında
eski ANPR servisi, backend süreci, otomatik başlatma kaydı ve masaüstü kısayolları temizlenir;
ardından yeni paket sıfırdan kurulur. Tespit veritabanı korunur ve `/version` çıktısı kurulan
paketin sürümünü gösterir. Bu davranış yalnızca v1.0.3 veya v1.0.7 için değil, sonraki tüm
sürüm güncellemeleri için geçerlidir. Güncelleme sırasında `.env` ayarları ve
`config/camera_sources.json` içindeki kamera tanımları da doğrulanarak korunur.

Bu proje IP kamera veya USB kamera üzerinden canlı plaka tespiti yapan, tespitleri yerel SQLite veritabanına kaydeden ve web arayüzünden yönetilebilen modüler ANPR sistemidir.

## Temel Özellikler

- IP kamera / RTSP kamera desteği
- USB kamera desteği
- Çoklu kamera penceresi
- Açılışta otomatik kamera yerleşimi
- Açılışta otomatik kamera başlatma
- Kamera çalışırken seçim listesinden kamera değiştirme
- Son tespit edilen plakalar listesi
- Plaka geçmişi arama
- Local SQLite veritabanı
- Kesintide kaybolmayan uzak sunucu senkronizasyon kuyruğu
- Saniye cinsinden, sistem genelindeki son plakaya göre cooldown
- Windows tek kurulum BAT dosyası
- Windows oturumunda uygulama penceresiyle birlikte güvenli backend başlatma/kapatma
- Linux systemd servis kurulumu
- Türkçe UTF-8 arayüz

## Windows Kurulum

1. ZIP dosyasını çıkarın.
2. Çıkardığınız `ANPR_Setup_v...` klasörüne girin.
3. `ANPR_KURULUM_WINDOWS.bat` dosyasını bir kere çalıştırın.
4. Kurucu sorduğunda uzak HTTP POST adresini yazın. Yalnızca Enter'a basarsanız
   kurulum yerel modda devam eder ve daha önce kaydedilmiş bir uzak adres varsa temizlenir.
5. Kurulum tamamlanınca masaüstündeki **Plaka Tespit Sistemi** kısayolunu kullanın.

Windows paketi; 64-bit Python 3.11 çalışma ortamını, tüm Python bağımlılıklarını,
gerekli VC++ çalışma DLL'lerini ve iki ONNX modelini kendi içinde taşır. Hedef
bilgisayarda Python kurulumu, `pip`, GitHub erişimi veya internet bağlantısı gerekmez.
Edge/Chrome bulunamazsa Windows'un kayıtlı varsayılan HTTP uygulaması kullanılır.

Kurulumdan sonra her bilgisayar açılışında `.bat` dosyasını yeniden çalıştırmanız gerekmez.
Kullanıcının Windows oturumu açıldığında **Plaka Tespit Sistemi** penceresi otomatik açılır;
backend yalnızca en az bir doğrulanmış ANPR penceresi bağlıyken çalışır. Son uygulama penceresi
kapatıldığında yeniden yükleme/geçici bağlantı kopmalarını tolere etmek için yaklaşık 8 saniye
beklenir, ardından kameralar, senkron işçisi, veritabanı bağlantıları ve backend güvenli biçimde
kapatılır. Masaüstü kısayoluna yeniden basıldığında model ve kameralar yeniden hazırlanır.

Bu pencere-bağımlı davranış Windows başlatıcısına aittir. Linux kurulumu sunucu tipi kullanım
için `anpr.service` systemd servisini arka planda çalıştırmaya devam eder.

## Linux Kurulum

```bash
bash ANPR_KURULUM_LINUX.sh
```

Kurulum; systemd kullanan Debian/Ubuntu, Fedora/RHEL ve Arch tabanlı dağıtımları
destekler. Python 3.11, 3.12 veya 3.13 gerekir. Gerekli sistem paketleri dağıtımın
paket yöneticisiyle otomatik kurulur, mevcut tespit veritabanı korunur
ve `anpr.service` otomatik başlatılır. Ubuntu otomatik güncellemesi paket yöneticisini
kilitlemişse kurucu kilidi silmeden bekler. USB webcam sürücüsü (`uvcvideo`), kullanıcı
izinleri, kalıcı güvenlik anahtarı ve bağlı `/dev/video*` aygıtları da kurulum sırasında
otomatik hazırlanıp kontrol edilir. İlk model hazırlığı tamamlandıktan sonra grafik masaüstünde
web paneli otomatik açılır.

VirtualBox kullanılıyorsa fiziksel kameranın Windows host tarafından sanal makineye
aktarılması güvenlik nedeniyle Linux kurucusundan yapılamaz. İlk kullanımda VirtualBox
menüsündeki **Aygıtlar > Web Kameraları** bölümünden kamera bir kere seçilmelidir.

Kurulumdan sonra masaüstündeki **Plaka Tespit Sistemi** kısayolunu veya
`./ANPR_BASLAT_LINUX.sh` komutunu kullanabilirsiniz.

## Günlük Kullanım

- Bilgisayarı açın.
- Masaüstündeki **Plaka Tespit Sistemi** kısayoluna basın.
- Panel açıldığında kayıtlı IP kameralar ve algılanan USB kameralar otomatik pencereye yerleşir.
- Kameralar otomatik başlatılır.
- Gerekirse her kamera penceresindeki seçim listesinden başka kamera seçebilirsiniz.
- Son **Plaka Tespit Sistemi** penceresini kapattığınızda Windows backend'i de güvenli biçimde durur.
- Yeniden açtığınızda bekleyen uzak-senkron kuyruğu kaldığı yerden devam eder; cooldown yeniden başlar.

## Kamera Yönetimi

IP kameralar web arayüzündeki **Kamera Yönetimi** ekranından eklenir. Final pakete gerçek kamera şifresi gömülmez.

Örnek RTSP URL:

```text
rtsp://admin:KAMERA_SIFRESI@192.168.50.10:554/Streaming/Channels/102
```

## Veri Saklama

- Windows: `C:\ANPR_SYSTEM\data\anpr.db`
- Linux: `/opt/anpr-system/data/anpr.db`

Yerel kayıt ve uzak gönderim kuyruğu aynı SQLite işlemi içinde yazılır. Uzak sunucu
kapalı olsa bile uygulama açıkken yerel kayıt devam eder. Program penceresi kapatıldığında
bekleyen kuyruk diskte korunur; program veya bilgisayar yeniden başlatıldığında kayıtlar
kaybolmaz ve senkronizasyon kaldığı yerden devam eder.

## Uzak Sunucu Senkronizasyonu

Kurulumdan sonra Windows'ta `C:\ANPR_SYSTEM\.env`, Linux'ta
`/opt/anpr-system/.env` dosyasındaki şu değerleri düzenleyin:

```dotenv
ANPR_PLATE_COOLDOWN_SECONDS=45
ANPR_REMOTE_SYNC_URL=https://sunucu.example/api/detections
ANPR_REMOTE_SYNC_TOKEN=
```

`ANPR_REMOTE_SYNC_URL` boşsa dış HTTP isteği yapılmaz ve yerel sistem normal çalışır.
URL doluysa her kayıt özgün `event_id`, tarih/saat, plaka, kamera, güven ve kaynak
alanlarıyla JSON olarak POST edilir. Token verilirse `Authorization: Bearer ...` başlığı
eklenir. Başarılı yanıt herhangi bir `2xx` durum kodudur; diğer sonuçlar artan bekleme
süresiyle otomatik tekrar denenir. Kuyruk durumu
`/api/v1/detection-logs/sync-status` adresinden görülebilir.

Windows kurucusundaki adres sorusu yalnızca URL'yi ayarlar; gizli token'ı istemez veya
ekrana yazmaz. Adres kurulumda boş bırakılmışsa geliştirici daha sonra
`C:\ANPR_SYSTEM\.env` içindeki `ANPR_REMOTE_SYNC_URL=` satırına geçerli bir `http://`
veya `https://` adresi yazabilir. URL ve token değişiklikleri yaklaşık bir saniye içinde
yeniden başlatma gerektirmeden algılanır. Bekleyen yerel kayıtlar özgün bilgileriyle
otomatik olarak senkronize edilir. URL yeniden boşaltılırsa dış gönderim durur; yerel kayıt
kesintisiz devam eder.

Belirsiz ağ kesintilerinde çift kayıt oluşmaması için uzak sunucu hem JSON içindeki
`event_id` alanını hem de `Idempotency-Key` başlığını kabul etmeli ve `event_id` üzerinde
benzersizlik uygulamalıdır. Aynı olay tekrar gelirse sunucu mevcut kaydı kabul edilmiş
sayarak yine `2xx` dönmelidir.

## Güvenlik

Final ZIP içinde gerçek `.env`, gerçek `anpr.db`, gerçek log dosyaları veya gerçek kamera şifreleri bulunmaz.

## v1.0.7 Notu

Windows kurulum dosyası tamamen çevrimdışı çalışır; paketteki taşınabilir Python
ve yerel model dosyalarını kullanır. Temiz güncellemede mevcut tespit veritabanı,
kamera ayarları ve kullanıcı `.env` değerleri korunur.
