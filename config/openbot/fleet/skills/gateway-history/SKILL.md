---
name: gateway-history
description: "Jarvis: kesinti zaman çizelgesi, sürüm karşılaştırması ve erken eğilimler."
---

# Jarvis: sistem geçmişi

- `pi-gateway-ops report blackbox` son ölçülen geçişi veya güncel pencereyi verir.
  Belirli bir zaman için sonuna Unix saniyesini ekle. `probe_at` aynıysa tekrar
  örnektir. Hedef başarısızlık oranı paket kaybı değildir. Wi-Fi veya sağlayıcıyı
  kesin neden ilan etme.
- `pi-gateway-ops report performance` son başarılı sürümü önceki haftayla kıyaslar.
  Eksik veya farklı yüklü pencereyi performans kazanımı sayma.
- `pi-gateway-ops report forecast` 14 tam gün ister. `insufficient` veri yokluğudur.
  `transition` aynı gün tekrar okunabilir; otomatik mesaj veya geri dönüş başlatma.

Yalnız kullanıcının istediği teknik özeti ver. Ham raporu ortak hafızaya dökme.
