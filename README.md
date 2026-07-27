# Sesli Müzik Çalar (Python)

Mikrofonundan Türkçe sesli komutları dinleyip müzik çaların kontrol eden
bir konsol uygulaması.

## Kurulum

```powershell
pip install -r requirements.txt
```

> Not: Ses tanıma (`SpeechRecognition`) internet bağlantısı gerektirir —
> arka planda Google'ın ücretsiz konuşma tanıma servisini kullanır,
> API anahtarı gerekmez.

## Kullanım

1. Çalmak istediğin mp3/wav/ogg dosyalarını script ile aynı klasördeki
   `muzikler` klasörüne koy (program ilk çalıştığında otomatik oluşturur).
2. Çalıştır:

```powershell
python sesli_muzik_calar.py
```

3. Sorulan "müzik klasörü yolu" sorusuna Enter'a basarsan varsayılan
   `muzikler` klasörü kullanılır. İstersen başka bir klasör yolu da
   yazabilirsin.
4. Program mikrofonu dinlemeye başlar, konuş:

| Söylediğin              | Ne olur                     |
|--------------------------|------------------------------|
| "sonraki şarkı"          | Sıradaki parçaya geçer        |
| "önceki şarkı"           | Bir öncekine döner            |
| "sesi arttır"            | Sesi yükseltir                |
| "sesi kıs"                | Sesi azaltır                  |
| "durdur"                  | Duraklatır                    |
| "çal" / "devam et"        | Çalmaya başlar                |
| "sustur"                  | Sessize alır                  |
| "sesi aç"                 | Sessizden çıkarır             |

Çıkmak için terminalde **Ctrl+C**.

## Sorun giderme

- **"Playlist boş" uyarısı**: `muzikler` klasörüne hiç ses dosyası
  koymamışsın demektir. Dosyaları ekleyip programı yeniden başlat.
- **Komutlar anlaşılmıyor**: mikrofonun sesi net alması için gürültüsüz
  bir ortamda, mikrofona yakın ve net konuşmayı dene.
- **"Ses tanıma servisine ulaşılamadı" hatası**: internet bağlantını
  kontrol et, servis internete ihtiyaç duyar.
