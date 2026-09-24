# ANPR Güvenli Performans İyileştirme Raporu

Tarih: 14.07.2026

## Alınan yedekler

- Tutarlı SQLite Backup API yedeği:
  `C:\Users\ertug\Desktop\ANPR_Safe_Backups\database_backups\anpr_database_backup_2026-07-14_111459.db`
- Kaynak kod geri dönüş kopyası:
  `C:\Users\ertug\Desktop\ANPR_Safe_Backups\before_optimization_2026-07-14_111459`
- Veritabanı doğrulaması: `PRAGMA integrity_check = ok`
- SHA-256:
  `6d638024478da93bf2599344d172c3c23c46dd789bc52c78b6d019bf7e56a1f9`
- Yedeklenen tablolar ve kayıt sayıları: `detection_logs=119`, `detections=0`
- Proje yedeği doğrulaması: 71 kaynak dosyası kopyalandı ve dosya sayısı eşleşti.

## Tespit edilen sorunlar

1. `/api/v1/infer` CPU ağırlıklı model çalışmasını doğrudan async event loop içinde
   yürütüyordu. Bir inference sırasında sağlık ve kamera durum istekleri bekliyordu.
2. JPEG yükleri Pillow RGB, NumPy ve OpenCV BGR zinciriyle birden fazla kez
   dönüştürülüyordu.
3. HTTP inference ve WebSocket pipeline aynı process-wide detector/OCR örneklerini
   eşzamanlı kullanabiliyordu. Model nesnelerinin güvenli paylaşımı garanti edilmiyordu.
4. `detection_logs` tablosu ve indeksleri her ekleme, listeleme ve arama isteğinde tekrar
   kontrol ediliyordu.
5. Uygulama kapanırken RTSP hub'ları durduruluyor, fakat tüm USB kamera hub'larını
   topluca kapatan bir yaşam döngüsü adımı bulunmuyordu.
6. Canlı Windows kurulumundaki kayıtlı RTSP hedefi `192.168.50.1:554` zaman aşımına
   uğruyor. Bu ağ/cihaz erişimi sorunudur; yazılım tek başına fiziksel görüntü üretemez.
7. Kaynak ağacında `__pycache__` dosyaları var. Kurulum paketleri bunları dışlıyor;
   çalışma özelliği olma ihtimaline karşı bu turda kaynak ağaçtan silinmediler.
8. Mevcut projede ayrı bir yetkili plaka tablosu veya yetkili plaka API akışı bulunamadı.
   Var olmayan bir özelliğe varsayımsal şema eklenmedi.

## Yapılan değişiklikler

- JPEG doğrudan `cv2.imdecode` ile çözülüyor.
- CPU ağırlıklı inference `asyncio.to_thread` ile event loop dışına taşındı.
- HTTP ve WebSocket inference yolları aynı `asyncio.Lock` ile detector/OCR erişimini
  güvenli biçimde sıraya alıyor.
- Pipeline, kilidi yalnız model çalışması sırasında tutuyor; WebSocket gönderimi ve
  veritabanı işlemleri kilidin dışında kalıyor.
- Detection-log tablo/index hazırlığı uygulama başlangıcında bir kez yapılıyor.
- Hesaplanan veritabanı yolu process ömrü boyunca cache ediliyor.
- Uygulama kapanışına bütün USB hub'larını bekleyerek bırakma işlemi eklendi.
- RTSP hub kapanışı thread'in kontrollü bitmesini bekleyebiliyor.
- Veritabanı şeması, tablo veya kolonlar değiştirilmedi; migration uygulanmadı.
- Mevcut kayıtlardan hiçbiri silinmedi.

## Performans sonuçları

| Ölçüm | Önce | Sonra | Değişim |
|---|---:|---:|---:|
| Inference sırasında `/health` gecikmesi | 78,24 ms | 4,60 ms | %94,1 daha düşük |
| JPEG decode ortalaması | 9,786 ms | 3,502 ms | %64,2 daha düşük |
| Tekrarlı history DB hazırlığı + sorgu | 0,6362 ms | 0,5210 ms | %18,1 daha düşük |
| Geçici sunucu sıcak açılışı | ölçülmedi | 2,468 sn | karşılaştırma yok |

Yeni test sunucusunda ortalama inference HTTP süresi 100,83 ms ölçüldü. Bu değer canlı
sunucudaki 86,56 ms ile aynı process/yük koşullarında ölçülmediği için hızlanma veya
yavaşlama yüzdesi olarak yorumlanmadı. Güvenilir sonuç, event-loop yanıt verebilirliğindeki
ölçülmüş iyileşmedir.

CPU ve RAM için eş koşullu önce/sonra uzun süreli örnekleme yapılmadığından yüzdesel sonuç
verilmedi.

## Test sonuçları

- Python compile: başarılı
- Ruff (değiştirilen dosyalar): başarılı
- Dört performans/güvenlik birim testi: başarılı
- Backend başlangıcı ve modelin tek sefer yüklenmesi: başarılı
- Web panel HTTP yanıtı: başarılı (`98.654` bayt)
- Geçici SQLite bağlantısı ve detection-log tablo hazırlığı: başarılı
- Detection log ekleme, son kayıt ve plaka arama: başarılı
- IP kamera ekleme, listeleme, aktif/pasif yapma ve silme: başarılı
- Erişilemeyen RTSP hedefinde backend'in çalışmaya devam etmesi: başarılı
- WebSocket bağlanma/kapanma ve aktif sayaç değerinin sıfıra dönmesi: başarılı
- Kontrollü uygulama kapanışı: başarılı
- Canlı USB snapshot: başarılı (`69.102` bayt)
- Canlı veritabanı son bütünlük kontrolü: `ok`, 119 kayıt korunuyor
- Fiziksel RTSP görüntü testi: başarısız/engelli; `192.168.50.1:554` erişilemiyor

## Korunan özellikler

- USB ve RTSP/IP kamera API'leri
- Çoklu kamera ve kamera yönetimi
- HTTP inference, OCR ve Türk plaka ayrıştırma
- WebSocket streaming pipeline, bounded queue ve eski kare düşürme davranışı
- Tespit geçmişi, tarih/kamera filtreleri ve plaka arama
- Yerel SQLite veritabanı ve offline çalışma
- Windows/Linux kurulum yapısı ve mevcut environment/config yaklaşımı
- Modelin uygulama başlangıcında bir kez yüklenmesi

## Riskler ve öneriler

1. Gerçek RTSP başarı testi için kameranın gerçek IP'si ve açık RTSP portu gereklidir.
2. Plaka aramasındaki normalize edilmiş `LIKE %...%` ifadesi indeks kullanamaz. Veri çok
   büyürse normalize kolon + migration değerlendirilebilir; bu turda risk nedeniyle
   şema değiştirilmedi.
3. SQLite WAL modu eşzamanlı yazma yükü büyüdüğünde değerlendirilebilir. Mevcut küçük
   veri/yazma hacmi için migration niteliğinde ayar değişikliği yapılmadı.
4. Tam Ruff taraması Türkçe metinlerdeki `ı` karakteri ve önceden var olan biçim sorunları
   nedeniyle hata veriyor. Bunlar performans değişikliğine karıştırılmadı.
5. Değişikliklerin canlı `C:\ANPR_SYSTEM` kurulumuna geçmesi için Windows kurulum dosyası
   yeniden çalıştırılmalıdır. Temiz kurulum mevcut politika gereği kamera config'ini
   sıfırlar; veritabanını korur.

## Geri dönüş

1. Uygulamayı kapat.
2. Kaynak kodu
   `C:\Users\ertug\Desktop\ANPR_Safe_Backups\before_optimization_2026-07-14_111459`
   klasöründen geri kopyala.
3. Veritabanı geri dönüşü gerekirse mevcut DB'yi ayrıca sakladıktan sonra doğrulanmış
   `anpr_database_backup_2026-07-14_111459.db` dosyasını kullan.
4. Geri yüklenen veritabanında `PRAGMA integrity_check` çalıştır ve sonuç `ok` olmadan
   servisi başlatma.
