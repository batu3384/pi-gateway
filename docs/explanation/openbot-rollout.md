# OpenBot ve Pi Gateway: 13 özellik için uygulama planı

**Durum:** [İlk sürüm ve gözlem kılavuzu](../how-to/openbot-intel.md). Aşağıdaki
ölçütler hedef durumu tarif eder; tamamlanmış canlı kabul kaydı değildir.
İlk teslimat, beklenen bir geri dönüş
geciktiğinde doğru kişiye tek uyarı önermek. İlk denemede mesaj gönderilmeyecek.
Kapsam mevcut yedi uzman ajanı korur; yeni bot, ayrı yönetim paneli veya sürekli
çalışan bir model gerektirmez.

## Teslimat sırası

| Faz | Kapsam | Kullanıcının göreceği sonuç | Başlamak için |
|---|---|---|---|
| 0 | Veri ve teslimat doğrulaması | Hangi kaynağa ne zaman güvenilebileceği | Salt okunur envanter ve yapay test verisi |
| 1 | H19, H3 | Geciken iş için tek uyarı; odak sırasında toplu özet | Faz 0 |
| 2 | H13, H21, H22 | Ağ olay kaydı, sürüm karşılaştırması, erken uyarı | Faz 0; raporlar Faz 1 ile paralel başlayabilir |
| 3 | H8, H9 | Başvuru sonuçları ve beceri öncelikleri | Faz 0; Spider veri kapsamının ölçülmesi |
| 4 | H18, H10, H14 | Belge paketi, mülakat provası, ders ve görüşme hazırlığı | Faz 1; H13 ölçümleri ve Spider'ın doğrulanmış ilanı |
| 5 | H17 | Siparişten iadeye kadar eksik adımların takibi | Faz 1; Faz 4'ü beklemez |
| 6 | H1, H2 | Gerçekçi kapasite tahmini ve plan senaryoları | H1 süre örnekleri; H2 elle verilen sürelerle daha erken denenebilir |

Faz numaraları teslimat önceliğidir. Faz 0'da mevcut geçmişin yeterliliği
ölçülür. Gerekirse H1 için gönüllü süre kaydı, H21 için sürüm işareti ve H22
için referans ölçümleri erken başlatılır. Veri birikmesi diğer işleri durdurmaz.

## Faz 0 — Başlangıç koşulları

- [Personal Ops](../../scripts/lib/personal-ops.py) üzerinden görev, Gmail,
  takvim, teslimat ve işlem kanıtı kayıtlarının kapsamını, son başarılı kontrolü
  ve gecikmeyi ölç. Ham içerik yerine sayı ve zaman özeti kullan. `task_events`
  çalışma süresini, `execution_runs` tek başına dış işlemin sonucunu kanıtlamaz.
- **A1 ayrı bir operasyon:** Mevcut `personal-ops.db` için ilk canlı şema
  değişikliğinden önce Restic snapshot'ını, Mac kopyasını ve izole geri yüklemeyi
  [geri yükleme kılavuzuyla](../how-to/restore.md) doğrula. Canlı verinin üzerine
  geri yükleme yapma. Bu işlem tasarım ve yerel testler için ön koşul değildir.
- **A3 ayrı bir karar:** `shadow_mode` genel gönderim anahtarı değildir.
  `ingest_mail` içinde belirli DijitalÜni iletilerindeki tekrar davranışını
  etkiler. `dispatch-events` hatırlatma ve Spider aktarımını ayrı yürütür.
  Her iki ayarı sahte taşıyıcıyla dene. Mevcut teslimatları durdurmadan yeni
  kararları izole tut; A3'ü otomatik değiştirme.
- Mevcut [ajan sözleşmelerini](../../config/openbot/ROUTINES.md), zamanlayıcıları,
  gerçek tetikleyicileri ve teslim yollarını eşleştir. OpenBot'un doğrudan
  yanıtlarını, Personal Ops hatırlatmalarını ve Heimdall uyarılarını ayrı say.
  Bir yardımcı komutun varlığını rutinin onu çağırdığına kanıt sayma.
- **Çıkış koşulu:** Test verisinde normal, gecikmiş, kısmi, tekrarlanmış ve
  iptal edilmiş olaylar yeniden oynatılabiliyor. Gerçek taşıyıcı çağrısı ve
  canlı kuyruk yazımı sıfır. Eksik alanlar ve ölçülemeyen kanallar listelenmiş.

## Faz 1 — Beklenen olay ve bildirim

### H19 — Beklenen ama gerçekleşmeyen olaylar

Iron kişisel takibi, Spider kariyer sonucunu, DijitalÜni akademik durumu,
Jarvis teknik kontrolü doğrular. İlk örnek, belirli bir tarihte geri dönüş sözü
verilen mülakattır. Yalnızca açıkça belirtilmiş veya kullanıcıca doğrulanmış
tarihleri kullan; her başvuruyu bekleyen mülakat sayma.

- Beklentiye kaynak referansı, sahibi, beklenen kanıt türü, son tarih, tolerans
  ve sürüm bağla. Tarihi UTC sakla, kullanıcıya İstanbul saatinde göster.
- Son tarih ve tolerans geçtikten sonra ilgili kaynağın bu aralığı kapsayan
  başarılı kontrolü yoksa sonuç **doğrulanamadı** olur. Bu, kaynağın genel sağlık
  kontrolünden geçmiş olmasından daha güçlü bir koşuldur.
- Geç gelen kanıt beklentiyi kapatır. Tarih değişikliği eski uyarıyı geçersiz
  kılar. Gönderimden hemen önce güncel durumu tekrar doğrula.

**Kabul:** Aynı kayıt iki kez işlendiğinde tek beklenti oluşur. Gecikmiş Gmail
taraması yanlış alarm üretmez. Sonradan gelen yanıt, iptal ve tarih değişikliği
eski bildirimi engeller.

### H3 — Dikkat ve bildirim yönetimi

Iron kişisel bildirim politikasını yönetir. Teknik alarmları Jarvis'in mevcut
kanalında bırak. Görev aktarımı ile kullanıcı bildirimini birbirinin yerine
sayma. Başlangıçta yalnızca kontrol edilebilen kanallara politika uygula.

| Durum | Karar |
|---|---|
| Kritik arıza veya gecikirse kaçacak son tarih | Odak modunda da mevcut acil yolu kullan |
| Ders, mülakat, gece veya süreli odak modu | Ertelenebilir olayları mod bitiminde tek özette birleştir |
| Bilgi değişmedi, süresi doldu veya konu kapandı | Tekrar bildirme; denetim için karar nedenini sakla |
| Önceki teslimatın sonucu belirsiz | Teslim kimliğiyle durumu sorgula; körlemesine yeniden gönderme |

**Kabul:** Aynı olay iki kaynaktan geldiğinde güvenilir ortak kimlikle tekilleşir.
Yalnız başlık benzerliği farklı olayları birleştirmez. Mod otomatik biter,
kritik uyarı gecikmez. OpenBot teslim alındısı telefonun okunduğu anlamına gelmez.

## Faz 2 — Jarvis: ağ, sürüm ve eğilimler

### H13 — İnternet kara kutusu

[Mevcut ölçümleri](../../scripts/lib/gateway-probes.py) ve VictoriaMetrics'i
kullan. Arıza geçişi veya kullanıcının zaman işareti etrafında önceki ve sonraki
beşer dakikayı karşılaştır. DNS, modem, dış hedefler, WAN sayaçları ve host
kaynaklarını tek zaman çizelgesinde göster. Sonraki pencere dolmadan rapor ön
değerlendirmedir. Paket içeriği, gezinti geçmişi veya cihaz isimleri kaydedilmez.

**Kabul:** DNS sorunu, modem erişim kaybı ve tek dış hedef hatası birbirinden
ayrılır. Eksik örnek, kapalı ölçüm veya sayaç sıfırlanması kesinti sayılmaz.
Hedef bağlantı başarısı paket kaybı yüzdesine çevrilmez. İstemci ölçümü yoksa
Wi-Fi hakkında kesin hüküm verilmez.

### H21 — Dağıtım sonrası performans karşılaştırması

[Dağıtım kaydını](../adr/011-deploy-releases.md) kullan. `deploy-attempted` ile
başarılı `deployed-version` işaretlerini ayır. Sürüm, zaman, dağıtım türü ve
geri dönüşleri tarihçede tut. 1 saat, 24 saat ve 7 gün sonra benzer saat ve yükte
DNS gecikmesi, bellek, disk yazımı ve rutin başlangıç gecikmesini karşılaştır.

**Kabul:** Başarısız deneme başarılı sürüm sayılmaz. Araya başka sürüm girdiyse
pencere bölünür. Örnek sayısı ve eksik dönemler görünür. İlişki nedensellik
olarak sunulmaz; otomatik geri dönüş yapılmaz.

### H22 — Erken arıza uyarısı

İlk kapsam disk doluluk eğilimi, düşük yükte OpenBot belleği ve ağ olaylarının
sıklığıdır. Mevcut kritik eşiklerin yerine geçmez. Başlangıç önerisi: en az
14 geçerli günlük özet, benzer yükte karşılaştırma ve birden fazla pencerede
doğrulama. Veri seyrekse tahmin yerine son ölçümü göster.

**Kabul:** Tek sıçrama, yeniden başlatma ve veri boşluğu kalıcı bozulma sayılmaz.
Sürekli kötüleşme tek uyarı, normale dönüş tek kapanış üretir. Donanımın kesin
arıza tarihi verilmez.

## Faz 3 — Spider: kariyer verisinden karar üretme

### H8 — Başvuru ve geri dönüş analizi

Mevcut `career-stats` dağılımını başvuru tarihi, hedef rol, platform, CV sürümü
ve doğrulanmış sonuçlarla genişlet. İlk karşılaştırmada örneğin 30 günlük eşit
takip süresi kullan. Görüntüleme, yanıt, mülakat, ret ve geri çekilmeyi ayır.
Yinelenen ilan ile bir ilana ait birden fazla durum olayını ayrı ele al.

**Kabul:** Her oranda pay, payda, gözlem süresi ve eksik veri gösterilir. Yeni
başvurular olgun gruba katılmaz; yanıtsız başvuru ret değildir. Küçük gruplar
otomatik olarak en başarılı CV veya platform ilan edilmez.

### H9 — Beceri yatırım analizi

Spider ilanlardaki zorunlu ve tercih edilen becerileri ayırır. Mevcut profille
eşleşmeyen ilanlardan tek bir beceri eklendiğinde diğer zorunlu koşulları da
karşılayanları sayar. Falcon eğitim seçenekleri sunar; Iron yalnızca seçilen
hedefi planlar. Çalışma saati için kullanıcı tahmini veya aralık kullanılır.

**Kabul:** Aynı ilan iki platformda iki kez sayılmaz. İki eksiği olan ilan tek
beceriyle uygun görünmez. Yetersiz ilan metni ve doğrulanmamış profil belirtilir.
Ek ilan uyumu işe alınma olasılığı veya garanti gelir gibi sunulmaz.

## Faz 4 — Belgeden görüşmeye ve derse hazırlık

### H18 — Belge ve başvuru paketi

Spider kariyer, DijitalÜni akademik belge listesini yönetir. Kullanıcının
seçtiği klasörlerde belge türü, sürüm, son geçerlilik, boyut ve dosya adı
kurallarını denetle. Önce eksik listesi, istenirse ayrı geçici paket hazırla.
Orijinalleri değiştirme. Ortak hafızaya belge içeriği değil uygunluk özeti gider.

**Kabul:** Eski CV, eksik belge, boyut aşımı ve izinli klasör dışındaki bağlantı
yakalanır. Kullanıcı seçmeden belge eklenmez; otomatik yükleme veya gönderme yoktur.

### H10 — Gerçekçi mülakat provası

Spider ilanı, gönderilen CV sürümünü ve izinli proje örneklerini eşleştirir.
Teknik ve insan kaynakları sorularını hazırlar. Cipher İngilizce pratiğini ve
cevaba bağlı takip sorularını yönetir. İlk sürüm yazılıdır; sesli prova ayrı,
isteğe bağlı Mac aşamasıdır.

**Kabul:** Her kişiselleştirilmiş sorunun kaynağı bellidir. Eksik CV'den deneyim
uydurulmaz. Geri bildirim teknik doğruluk, anlatım ve dil olarak ayrılır.
Pratik puanı işe alınma tahmini değildir.

### H14 — Ders ve mülakat ön kontrolü

Iron doğrulanmış takvimden tek hazırlık kartı oluşturur. Başlangıç önerisi:
30 dakika önce kontrol et, 5 dakika önce yalnızca değişiklik veya kritik eksik
bildir. Dersin durumunu DijitalÜni, görüşme ve evrakı Spider, ağ sağlığını Jarvis
sağlar. Cipher provası isteğe bağlıdır. İstemci yardımcısı olmadan kamera,
mikrofon ve pil **kontrol edilmedi** görünür.

**Kabul:** Erteleme eski hazırlığı iptal eder. Geç eklenen etkinlik tek güncel
kontrol alır. Aynı etkinliğin mevcut hatırlatmasıyla çifte bildirim oluşmaz.
Dersin başlatıcı ve takip rutinleri korunur; ön kontrol ikinci tarayıcı açmaz,
görüşmeye katılmaz, kamera veya mikrofonu çalıştırmaz.

## Faz 5 — Iron: satın alma sonrası takip

### H17 — Teslimat, iade, garanti ve fiyat

Sipariş, kalem, teslimat, iade talebi, kargo kabulü ve para iadesini ayrı
kanıtlarla ilişkilendir. H19 ile vaat edilen ama kaydı gelmeyen adımları izle.
Satıcı koşulları ve ilgili başlangıç tarihi bilinmiyorsa kesin son tarih verme.
Fiyat takibini yalnızca seçilen ürün, aynı varyant ve karşılaştırılabilir toplam
bedel için ekle. Banka erişimi veya otomatik iade talebi gerekmez.

**Kabul:** İki kalemli siparişte tek ürünün iadesi diğerini kapatmaz. Kısmi
geri ödeme tam iade sayılmaz. Satıcının geri ödeme bildirimi, banka hesabına
para geçtiğinin kanıtı değildir.

## Faz 6 — Iron: gerçekçi plan ve senaryolar

### H1 — Kişisel kapasite modeli

Görev türü, tahmini süre, isteğe bağlı gerçek çalışma süresi, erteleme ve
tamamlama bilgisini kullan. Görevin açılışı ile kapanışı arasındaki bekleme
süresini çalışma sayma. Mevcut takvim çakışması hesabına boş zaman bloklarını
ve kapasite aralığını ekle. Ekran, klavye veya uygulama takibi yapılmaz.

**Kabul:** Veri azsa kullanıcının süreleriyle başla. Önerilen ilk eşik, en az
iki haftaya yayılan 10 süre kaydıdır. Benzer görevlerde yeterli veri yoksa
kişiselleştirilmiş tahmin verme. Geçmiş haftaları sırayla tahmin ederek basit
medyanla kıyasla; daha karmaşık model ancak tahmin hatası azalırsa kullanılır.

### H2 — Karar simülatörü

Mevcut planla haftalık staj, çalışma, yeni proje ve abonelik senaryolarını
karşılaştır. Sabit saatleri, taşınabilir görevleri, bölünemeyen çalışma sürelerini
ve dinlenme payını ayır. Para birimlerini doğrulanmış kur olmadan toplama.
Kullanıcı varsayımlarını ölçülen veriden ayrı göster.

**Kabul:** Toplamda yeterli zaman olsa da kesintisiz blok yoksa sonuç bunu
gösterir. Aynı girdiler aynı sonucu üretir. Simülasyon öncesi ve sonrası görev,
takvim, abonelik ve teslimat kayıtları aynıdır. Uygulama ayrı onay gerektirir.

## Ortak doğrulama ve geri dönüş

1. **Yerel test:** Yapay SQLite kayıtları, sabit saat, sahte taşıyıcı ve kayıtlı
   metrik örnekleriyle her özelliğin kabul senaryolarını çalıştır. Uygulama
   değişikliklerinde `make test`, Ruff ve ilgili ShellCheck kontrollerini uygula.
2. **Gözlem:** Yeni önerileri teslimat kuyruğuna yazmadan mevcut sonuçlarla
   karşılaştır. İlk hedef yedi gün; nadir olaylar için gerçek olay beklemek yerine
   kayıtlı senaryoları da çalıştır. CPU, bellek, disk yazımı, gecikme ve ek ajan
   çağrılarını başlangıç değerleriyle karşılaştır.
3. **Kademeli açılış:** Önce tek olay türü. Gerçek bildirim, veri geçişi ve canlı
   rutin değişikliği için kapsamı ayrıca onayla. Mevcut dakikalık teslimat
   kapasitesini yük altında sınamadan toplu iş ekleme. OpenBot rutinlerini kendi
   yönetim arayüzünden güncelle; kullanıcı çalışma alanlarını topluca değiştirme.
4. **Canlı kontrol:** `verify-openbot-fleet.sh`, `--check-runtime`,
   `--check-parity`, `sync-health`, `report deliveries`, `report audit` ve
   etkilenen akışın sonuç kanıtını kontrol et. Jarvis'e yalnızca toplu teknik
   durum ver. Ham e-posta, CV, sipariş ve görüşme içeriğini metriklere yazma.
5. **Durdurma koşulları:** Kaybolan kritik uyarı, çift teslimat, yanlış ajan,
   özel veri sızıntısı veya DNS/OpenBot hizmetinde gerileme olursa yalnızca yeni
   özelliği devreden çıkar. Mevcut kuyruğu koru, belirsiz teslimatları yeniden
   göndermeden önce uzlaştır. Kod geri dönüşü veritabanı geri yüklemesi değildir.
