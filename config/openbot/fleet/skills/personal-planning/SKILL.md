---
name: personal-planning
description: "Iron: geciken geri dönüş, satın alma, süre kaydı, odak ve haftalık plan senaryosu."
---

# Iron: kişisel planlama

`python3 /usr/local/lib/pi-gateway/scripts/lib/personal-ops.py intel KOMUT` kullan.
Parametreli işlem için `--stdin` ile JSON nesnesi ver. Metni shell komutuna ekleme.
`overview` yalnız gözlemdir; kuyruk çalıştırma, bildirimi gönderildi sayma veya
bu sonuçtan proaktif mesaj üretme. `preflight` eksiklerinin sahibini belirt.

- `expect`: Yalnız açıkça vaat edilmiş saat varsa `id` (sabit takma kimlik),
  `owner=iron`, `source=gmail`, `proof`, `deadline`, `grace` (dakika) ver.
  `expectations` ile güncel sürümü al. `evidence`: aynı kimlik, sahip, kaynak,
  kanıt türü, `version`, `since`, `checked`, `receipt` ve `result` gönder.
  İlgili kaydın tüm aralığı tarandıysa `absent`, aksi halde `partial` veya
  `failed`; kanıt geldiyse `found`. Genel senkron başarısı yokluk kanıtı değildir.
- `purchase`: `order`, `item`, `vendor`, `currency`, `total` (kuruş) zorunlu.
  `delivered`, `return_days`, `warranty_until`, `refund_due`, `invoice` yalnız
  doğrulanmışsa. `seller_notice` banka kanıtı değildir. `verified` yalnız kullanıcı
  teyidiyle kümülatif kuruş ve `receipt` ile. `purchases` ile kontrol et.
- `focus`: `mode=focus|night|class|interview` ve bitiş `until`; `normal` kapatır.
  Yalnız politika önizlemesidir, mevcut bildirimleri susturmaz.
- `work`: kullanıcı onaylı `id`, `category`, `actual` (dakika), `finished`,
  isteğe bağlı `estimated`, `deferred`. `capacity` sadece kayıtlı günleri ölçer.
- `simulate`: `added_minutes`, `block`, `rest`, `movable`, `fixed` (start/end),
  `monthly_changes` (para birimi başına aylık fark). Takvimi değiştirme.

Ham e-posta, ad, kart, görüşme bağlantısı veya belge içeriği kaydetme.
