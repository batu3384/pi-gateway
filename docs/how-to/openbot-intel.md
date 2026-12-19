# OpenBot: kişisel planlama ve gözlem

Bu sürümde yeni kararlar **bildirim önerisidir**. `immediate` bile yeni bir ileti
göndermez. Mevcut hatırlatma, Spider aktarımı ve Heimdall uyarıları normal
yollarından devam eder. `shadow_mode` ayarını bu amaçla değiştirmeyin.

## Kurulum ve durdurma

Önce [yedek ve izole geri yüklemeyi](restore.md) doğrulayın. `make deploy-code`
sonrası Pi'de OpenBot'un sahibi olarak çalıştırın. İlk iki komut sadece kontrol eder:

```bash
ops=/usr/local/lib/pi-gateway/scripts/lib/personal-ops.py
career=/usr/local/lib/pi-gateway/scripts/lib/career_intel.py
python3 "$ops" intel overview
python3 ~/pi-gateway/scripts/pi/install-intel-skills.py
```

`install-intel-skills.py --apply` yalnız eksik becerileri `.agents` ve `.claude`
altına ekler. Mevcut bir kopya farklıysa hiçbirine yazmadan durur. Ajan
talimatlarını, zamanlayıcıları veya geçmişi değiştirmez. OpenBot'ta beceri
keşfini ayrıca kontrol edin; dosyanın varlığı çalıştığını kanıtlamaz.

```bash
printf '%s\n' '{"enabled":true}' | python3 "$ops" intel observer --stdin
systemctl is-active pi-personal-reminders.timer
python3 "$ops" intel overview
```

İlk yazmada `personal-ops.db` yanında ayrı `personal-intel.db` oluşur.
Ana veritabanı bu modüle `mode=ro` ile bağlanır. İlk zamanlayıcı turundan
sonra `observer.last_tick` ve `journalctl -u pi-personal-reminders.service`
ile kontrol edin. `observer.history` İstanbul gününe göre **karar değişikliklerini**
sayar, gönderilen mesajları değil. `observe` elle kayıt yapar; `overview`
salt okunurdur. Yeni SQLite dosyası bir sonraki Restic hazırlığında manifestoya
alınır. Önceki yedekler bu dosyayı içermez.

Gözlemi durdurmak için `{"enabled":false}` ile aynı `observer --stdin` çağrısını
yapın. Mevcut zamanlayıcıyı kapatmayın. Kod geri dönüşü ek becerileri ve veriyi
silmez. Yeni gönderim yolu açılmadan önce en az yedi günlük kararları ve
[kabul ölçütlerini](../explanation/openbot-rollout.md) inceleyin.

## Kişisel işlemler

Parametreli komutlar tek bir JSON nesnesini `--stdin` ile okur. Saat dilimi
yoksa İstanbul varsayılır. Kayıtlarda UTC kullanılır. `id`, `receipt`, `vendor`
ve `invoice` alanları için özel içerik yerine sabit takma kimlik kullanın.
Görev sahibi kontrolü uygulama sözleşmesidir, aynı Unix kullanıcısı altında
çalışan ajanlar arasında ek bir işletim sistemi güvenlik sınırı değildir.

| `python3 "$ops" intel` | Girdi ve yorum |
|---|---|
| `expect`, `expectations`, `evidence` | `id`, `owner`, `source`, `proof`, `deadline` ve isteğe bağlı `grace` (dakika). Kanıtta aynı kimlik, sahip, kaynak ve kanıt türüyle `version`, `result`, `receipt`, `checked` gerekir. `absent` için `since` aralığı zorunlu; `partial`, `failed`, `found`, `cancelled` ayrı sonuçlardır. |
| `focus`, `notice` | `mode` ve `until`; `normal` modu kapatır. Bildirim kimliği `id`; opsiyonel `priority`, `due`, `expires`, `status`. `uncertain` ve `delivered` için `receipt` gerekir. Belirsiz sonucu yeniden gönderme önerisine dönüştürmez. |
| `preflight`, `readiness` | Önümüzdeki 30 dakikanın kartları. Aynı kartın değişiklikleri son beş dakikada kaydedilir. `id`, `field` (`link`, `equipment`, `documents`), `status` (`verified`, `missing`) ile elle doğrulanır. Kamera ve mikrofon açılmaz. |
| `purchase`, `purchases` | İlk seferde `order`, `item`, `vendor`, `currency`, `total` (tam sayı kuruş). Sonrasında aynı `order`, `item` ile `delivered`, `return_days`, `warranty_until`, `refund_due`, `seller_notice` veya kümülatif `verified` + `receipt`. Fiyat için `price_watch=true`, `variant` ve aynı varyant/para biriminde `quote` (`total`, `variant`, `currency`). |
| `work`, `capacity` | `id`, `category`, `actual`, `finished`, isteğe bağlı `estimated` ve `deferred`. Süreler dakika. 14 güne yayılan en az 10 gerçek kayıt ve kategori başına en az 3 örnek gerekir. `mae` sırasıyla genel ve kategori medyanının geçmiş tahmin hatasıdır. |
| `simulate` | Bugün dahil yedi gün, 08:00–24:00, geçmiş saatler hariç. `rest` günlük, `movable` toplam esnek süre; `added_minutes` tam `block` sayısına yukarı yuvarlanır. `categories` uygun geçmişten tahmin ekler. `fixed` içinde `start` ve `end`. `monthly_changes` ve `rates` kullanıcı varsayımıdır; tüm kurlar yoksa para birimleri birleştirilmez. |

```bash
printf '%s\n' '{"added_minutes":900,"block":90,"rest":120,"movable":300}' |
  python3 "$ops" intel simulate --stdin
```

Genel Gmail kontrolü tek başına yokluk kanıtı değildir. İlgili taramanın
kapsamı ve sonucu ayrıca kaydedilmelidir. Sipariş, fiyat ve süre kayıtları
kullanıcı veya sorumlu ajan tarafından sağlanır; banka veya yeni bir alışveriş
servisi bağlanmaz. Senaryolar yalnız kayıtlı takvim ve verilen süreleri kapsar.

## Kariyer ve belge

`python3 "$career" cohort` varsayılan olarak 30 günlük başvuru gruplarını
platforma göre karşılaştırır. `--stdin` ile `group` için `month`, `cv`,
`version` veya `role` seçilebilir. `version` dosya referansının özetidir,
içerik eşitliği değildir. Ret de yanıttır; görüntüleme yanıt değildir.

`skills` yalnız aktif ilan özetlerini tarar. Uygunluk hesabı için `known`
ve `reviewed` listesi gerekir. Her kayıtta `platform`, `job`, `canonical_id`,
`required`, `preferred`, `other_conditions_met` bulunur. `hours` isteğe bağlı
beceri-saat eşlemesidir. Bu hesap işe alınma tahmini değildir.

`rehearsal --stdin` için `platform`, `job`, isteğe bağlı `english`, `answer`
ve `project` verin. Yazılı takip sorusu üretir; CV içeriği veya ses kaydı
okumaz. Teknik ve dil değerlendirmesi Spider ile Cipher'a aittir.

`documents --stdin` için `PI_DOCUMENT_ROOT` açıkça seçilmiş bir klasör olmalı.
Örnek: `{"required":{"cv":null},"selected":{"cv":{"name":"cv.pdf"}},"max_bytes":5000000}`.
`null` yerine beklenen SHA-256 verilebilir. `expires` belgeye ait son geçerlilik
tarihidir. Yalnız seçili PDF dosyalarının boyutu, dış biçimi ve sürümü
denetlenir; imza veya içerik doğrulanmaz. `package` verilirse o dizinde yeni
ZIP oluşturulur. Var olan ZIP değişmez; otomatik silme veya yükleme yoktur.

## Jarvis

- `pi-gateway-ops report blackbox [unix-saniyesi]`: son 24 saatteki son
  geçiş veya seçilen zamanın ±5 dakikası. Sonraki süre dolmamışsa `preliminary`.
  VictoriaMetrics 30 saniyede bir okur, ağ ölçümü yaklaşık beş dakikada bir
  güncellenir. Aynı `probe_at` tek ölçümdür. Kısa kesintiler kaçabilir.
- `pi-gateway-ops report performance [sürüm]`: son başarılı sürümü (veya seçilen
  sürümü) 1, 24 ve 168 saat sonra önceki haftayla kıyaslar. Farklı yük, eksik veri
  veya karşılaştırma dönemindeki başarısız dağıtım/geri dönüş denemeleri
  (`mixed_baseline`) karşılaştırmayı sınırlar. DNS p95 (`unique_probes` ile
  yinelenen örnek ayrımı), diğer metrikler medyan; rutin gecikmesi en yüksek değerdir.
- `pi-gateway-ops report forecast`: en az 14 tam UTC günü, iki ardışık
  üç günlük pencere. Tek seferlik kalıcı seviye artışı `step_shift`, %90 üzeri
  sabit disk doluluğu `critical_plateau`, sürekli artış `rising` olarak ayrılır.
  `transition` rapor sonucudur, otomatik alarm değildir. Tekrar okunan aynı günün
  sonucunu ikinci olay olarak saymayın.
