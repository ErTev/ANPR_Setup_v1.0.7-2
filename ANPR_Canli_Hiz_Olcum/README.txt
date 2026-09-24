ANPR CANLI HIZ OLCUMU
=====================

Bu uygulama ana ANPR projesinden bagimsizdir. Ana projenin kaynak kodunu,
ayarlarini, veritabanini, cooldown kuralini veya kamera kayitlarini degistirmez.

Kullanilan modeller:
- Tespit: yolo-v9-t-384-license-plate-end2end
- OCR: cct-s-v2-global-model

Calisma:
1. Masaustundeki "ANPR Canli Hiz Olcumu" kisayoluna cift tiklayin.
2. Arayuzde USB kamera numarasini veya RTSP adresini girin.
3. BASLAT ile olcumu baslatin. DURDUR ile kamerayi kapatin.
4. SIFIRLA ile tum performans sayaclarini sifirlayin.

RTSP veya farkli USB kamera:
- settings.json icindeki camera_source degerini degistirin.
- USB kamera 1 icin: "camera_source": 1
- RTSP icin: "camera_source": "rtsp://kullanici:sifre@adres/akim"

Olcumler:
- Tespit canli kare/sn: kamerali gercek akis hizi
- Tespit model kare/sn: sadece model calisma suresine gore kapasite
- Tespit/sn: modelin buldugu toplam kutu hizi
- OCR canli kirpim/sn: canli akista OCR'a giden plaka hizi
- OCR model kirpim/sn: sadece OCR model suresine gore kapasite
- Basarili/sn: metin donen OCR sonucu hizi
- Ortalama ve P95: model gecikmeleri

Bu uygulamada cooldown, ayni plakayi engelleme, kare atlama, veritabani kaydi,
takip veya zamansal oylama yoktur. Her kamera karesi islenir ve bulunan her
plaka OCR'a gonderilir.

Not: Bazi USB kamera suruculeri ayni fiziksel kamerayi iki programa ayni anda
actirmaz. Bu uygulama kaynakli bir kisit degildir. RTSP kameralar genellikle
birden fazla istemciyi destekler.
