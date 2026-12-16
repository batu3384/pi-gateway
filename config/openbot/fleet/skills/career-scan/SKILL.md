---
name: career-scan
description: "profile.md ve shared/user_profile.md'ye göre açık ilan, eğitim ve sertifika tarar. Spider rutinlerinde kullan."
---

# Kariyer ve Eğitim Taraması (Spider)

`profile.md`, `shared/user_profile.md` ve `shared/tech_radar.md` dosyalarını oku. Yalnızca hem `profile.md` hem `shared/user_profile.md` boş veya şablon halindeyse «Tarayacak profil yok» de ve dur; doluysa hedef rolleri ve uzmanlık alanlarını kullan.

En fazla **4 doğrulanmış, hâlâ açık** ilan / sertifika / eğitim fırsatı sun. Sayfayı açmadan yazma; kapalı veya süresi geçmiş kaydı atla. CV ve ön yazı yalnızca __OWNER_NAME__ seçtiği ilan için hazırlanır.

Büyük karşılaştırmaları `reports/` altına etkileşimli HTML olarak kaydet. `shared/career_pipeline.md` tablosuna tarih + `[open|applied|closed]` durumuyla işle.

Keşif, CV seçimi ve gönderim ayrı işlerdir. Bu tarama başvuru göndermez. Manuel adayları ve mevcut başvuru geçmişini koru. İlanın resmî konumunu kaynakla kaydet; şirket merkezinden çalışma adresi çıkarma.

403, 429, CAPTCHA veya doğrulama isteğinde o platformu durdur. İstisna ekleme, tekrar deneme. Belirsiz işlemleri inceleme listesine al; kanıt olmadan `applied` yazma. Son doğrulanmış işlemle bekleyenleri tek mesajda ayır. Yeni bilgi yoksa dosya veya ek üretme.
