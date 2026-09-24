# v1.0.7

- Windows kurulumuna otomatik Python 3.11 kontrolü eklendi.
- Uygun Python yoksa veya mevcut Python bozuksa Python 3.11 kurulum sırasında otomatik yüklenir.
- Kurulum başında eski ANPR backend süreçleri, 8000 portundaki eski süreç ve eski zamanlanmış görev kapatılır.
- Eski veya bozuk `.venv` algılanırsa yeniden oluşturulur.
- Mevcut kamera ayarları, `.env` ve `data/anpr.db` korunur.

# v1.0.7

- USB/webcam görüntüsü tarayıcı iznine bağlı kalmadan backend/OpenCV üzerinden otomatik açılır hale getirildi.
- Webcam canlı görüntüsü ve tespiti için `/api/v1/usb-cameras` MJPEG/snapshot endpointleri eklendi.
- Program açılır açılmaz mevcut USB/IP kameralar pencereye yerleşip otomatik başlatılır.
- Pencere altındaki kamera seçimi korunur; seçim değişince pencere yeni kamerayı otomatik başlatır.
- Türkçe arayüz metinleri ve açıklamalar tekrar UTF-8 olarak temizlendi.

# Değişiklik Geçmişi

## v1.0.7

- Arayüzdeki Türkçe karakterler ve kullanıcıya görünen metinler yeniden temizlendi.
- Kamera pencereleri açılışta mevcut kaynaklara göre otomatik oluşturulacak şekilde güçlendirildi.
- Kayıtlı aktif IP kameralar ve algılanan USB kameralar açılışta otomatik başlatılır hale getirildi.
- Her kamera penceresindeki seçim listesi çalışırken de kullanılabilir hale getirildi.
- Pencerede kamera seçimi değiştirildiğinde mevcut kamera durdurulur ve yeni seçilen kamera otomatik başlatılır.
- Üst alana otomatik başlatma durum bilgisi eklendi.
- Kullanılmayan test, Docker, eski yedek HTML ve geliştirme dosyaları final paketten çıkarıldı.
- Kullanım kılavuzu güncellendi.

## v1.0.2

- Windows kurulumunda otomatik backend başlatma görevi eklendi.
- Masaüstü kısayolu backend kapalıysa backend'i başlatacak şekilde düzenlendi.
- IP kamera tespit mantığı backend snapshot endpoint'i üzerinden yapılacak şekilde korundu.
- Güvenli boş camera_sources.json pakete eklendi.
- Gerçek .env, gerçek veritabanı ve gerçek kamera şifreleri pakete alınmadı.
