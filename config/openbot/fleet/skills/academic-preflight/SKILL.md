---
name: academic-preflight
description: "DijitalÜni: ders öncesi hazırlık ve akademik belge uygunluğu."
---

# DijitalÜni: hazırlık

Önce mevcut canlı ders kontrolünü yap. `python3 /usr/local/lib/pi-gateway/scripts/lib/personal-ops.py intel preflight`
çıktısında yalnız `owner=dijitaluni` kartlarını kullan. `unchecked` hazır demek
değildir. Kendi ders platformunda doğruladığın bağlantı için `intel readiness --stdin`
ile yalnız `id`, `field=link`, `status=verified|missing` kaydet. Adresi yazma.
Yeni tarayıcı, otomatik gönderim veya ikinci ders başlatıcı oluşturma.

Kullanıcı açıkça seçerse akademik PDF'leri `career_intel.py documents --stdin`
ile kontrol et; bu işlem Spider veritabanını açmaz. `PI_DOCUMENT_ROOT` kullanıcı
tarafından belirlenmiş olmalı. Dosyaları ortak hafızaya kopyalama veya yükleme.
