---
name: culture-file
description: "Kaynakları doğrulanmış beş ayrı hikâyeyi çevrimdışı bir A4 sayısında yayımlar."
---

# Kültür ve bilim dergisi

Geçmiş konuları kontrol et. Her hikâye için gerçek bir soru, birincil kaynak ve açıklayıcı görsel seç. Tarihleri, sayıları, paydaları ve karşılaştırma gruplarını ana metinle tablolarda karşılaştır. İddiaları numaralı kaynak notlarına bağla; doğrulanmayan alıntı ve rakamları çıkar. Görselin kaynağını ve kullanım hakkını kontrol et. Veri görsellerinde ölçek ve birim göster.

1. Salı taslak, cumartesi yayın günüdür. İki turda da İstanbul saatine göre o haftanın cumartesi tarihini kullan. Çevrimdışı HTML taslağını `output/<YYYY-MM-DD>-kesit/monograf.html` olarak sakla. Harici görsel ve font kullanma. Salı PDF üretmeden dur. Cumartesi taslak eksikse veya sayı daha önce gönderildiyse tekrar yayımlama.
2. Cumartesi A4 editoryal PDF üret:
```bash
sayi="output/$(TZ=Europe/Istanbul date +%F)-kesit"
bash /usr/local/lib/pi-gateway/scripts/pi/render-ultron-pdf.sh "$sayi/monograf.html" "$sayi/monograf.pdf" "Kesit"
```
3. `pdftotext` ile her sayfanın metnini, `pdfinfo -url` ile kaynak bağlantılarını kontrol et. Beş ayrı konuda beş doğrulanabilir kaynak yoksa dur. Her sayfayı taşma, gereksiz boşluk, okunabilirlik ve görsel uyumu açısından kontrol et. Hata varsa taslağı yayımlama. Başarıda `shared/culture_library.md` dosyasına sayı tarihini, konuları ve PDF yolunu bir kez ekle.
4. Sohbette uzun makale basma: 2–3 cümle keskin tez özeti + PDF dosyasını ilet.
