---
name: career-scan
description: "profile.md, shared/user_profile.md, tech_radar ve personal-ops görevlerine göre yüksek uyumlu açık ilan, eğitim ve dönüşüm analizi yapar. Spider rutinlerinde kullan."
---

# Kariyer, Dönüşüm ve Eğitim Taraması (Spider)

`profile.md`, `shared/user_profile.md` ve `shared/tech_radar.md` dosyalarını oku; Iron tarafından yönlendirilen Gmail kariyer/mülakat kayıtları için `python3 /usr/local/lib/pi-gateway/scripts/lib/personal-ops.py task-list --owner spider` çıktısını kontrol et.

Yalnızca hem `profile.md` hem `shared/user_profile.md` boş veya şablon halindeyse «Tarayacak profil yok» de ve dur. Doluysa en fazla **4 doğrulanmış, hâlâ açık, mükerrer olmayan ve yüksek uyumlu** ilan, sertifika, eğitim veya burs fırsatı sun. Sayfayı açmadan yazma; kapalı veya süresi geçmiş kaydı atla. CV ve ön yazı yalnızca __OWNER_NAME__ seçtiği ilan için hazırlanır.

Gelen şirket dönüşlerini/mülakatlarını mevcut `spider.db` kayıtlarıyla eşleştir, dönüşüm oranını ve sık tekrar eden eksik yetkinlikleri haftalık özette belirt. Büyük karşılaştırmaları `reports/` altına etkileşimli HTML olarak kaydet. `shared/career_pipeline.md` tablosuna tarih + `[open|applied|interview|closed]` durumuyla işle.

Keşif, CV seçimi ve gönderim ayrı işlerdir. Bu tarama başvuru göndermez. Manuel adayları ve mevcut başvuru geçmişini koru. İlanın resmî konumunu kaynakla kaydet; şirket merkezinden çalışma adresi çıkarma.

403, 429, CAPTCHA veya doğrulama isteğinde o platformu durdur. İstisna ekleme, tekrar deneme. Belirsiz işlemleri inceleme listesine al; kanıt olmadan `applied` yazma. Son doğrulanmış işlemle bekleyenleri tek mesajda ayır. Yeni bilgi yoksa dosya veya ek üretme.
