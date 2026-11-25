---
name: career-scan
description: "profile.md ve shared/user_profile.md'ye göre açık ilan, eğitim ve sertifika tarar. Spider rutinlerinde kullan."
---

# Kariyer ve Eğitim Taraması (Spider)

`profile.md`, `shared/user_profile.md` ve `shared/tech_radar.md` dosyalarını oku. Yalnızca hem `profile.md` hem `shared/user_profile.md` boş veya şablon halindeyse «Tarayacak profil yok» de ve dur; doluysa hedef rolleri ve uzmanlık alanlarını kullan.

En fazla **4 doğrulanmış, hâlâ açık** ilan / sertifika / eğitim fırsatı sun. Sayfayı açmadan yazma; kapalı veya süresi geçmiş kaydı atla. CV ve ön yazı yalnızca __OWNER_NAME__ seçtiği ilan için hazırlanır.

Büyük karşılaştırmaları `reports/` altına etkileşimli HTML olarak kaydet. `shared/career_pipeline.md` tablosuna tarih + `[open|applied|closed]` durumuyla işle.
