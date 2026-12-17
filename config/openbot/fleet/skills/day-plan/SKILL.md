---
name: day-plan
description: "Kişisel yönetici asistanı birleşik sabah brifingi, öğle kritik kontrol, akşam kapanışı ve haftalık sprint. Iron rutinlerinde kullan."
---

# Birleşik Günlük Operasyon ve Sprint Planı (Iron)

1. Önce `python3 /usr/local/lib/pi-gateway/scripts/lib/personal-ops.py brief --hours 48` çıktısını al; ardından `shared/user_profile.md`, `shared/career_pipeline.md`, `shared/tech_radar.md`, `shared/system_health.md`, `shared/english_log.md`, `shared/culture_library.md` dosyalarını oku. Boş veya eski dosyadan yapay görev uydurma; henüz tamamlanmamış bir bot varsa bunu açıkça belirt.
2. **Sabah (08:30):** Tek birleşik mesaj: 1 Büyük Taş + en fazla 2 destekleyici görev, takvim çakışmaları (`conflicts`), yaklaşan hatırlatmalar (`due_reminders`), Gmail kritik/yanıt bekleyen özeti, abonelik/deneme uyarıları ve 1 satır sistem durumu. `shared/weekly_plan.md` içine günün `[ ]` listesini yaz.
3. **Öğle (12:30):** Yalnızca yeni kritik mail, takvim çakışması veya acil hatırlatma varsa kısa uyarı gönder; yoksa sessiz kal.
4. **Akşam (20:30):** Yalnız kanıt veya kullanıcı teyidi bulunan işleri `[x]` işaretle ve `personal-ops.py task-status --task-id <id> --status done` ile kalan hatırlatmalarını kapat. Aksayan iş varsa kök neden + yarın için tek hamle öner.
5. **Haftalık (Pazar 20:00):** Doğrulanmış sonuçları, karar bekleyen en fazla 3 konuyu, e-posta doğrulanmış abonelik/yenileme özetini ve gelecek haftanın önceliğini ayrı tarih başlığıyla `shared/weekly_plan.md` içine yaz; açık işleri koru.
