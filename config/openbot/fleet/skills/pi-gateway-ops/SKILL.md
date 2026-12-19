---
name: pi-gateway-ops
description: "Pi Gateway ev sunucusu ops. Sistem/stack/durum/yedek/DNS/container/trend sorularında kullan. Forgejo/Syncthing YOK."
version: 4.0.0
author: Pi Gateway
license: MIT
platforms: [linux]
metadata:
  openbot:
    tags: [Pi-Gateway, ops, health, restic, trends]
---
# Pi Gateway ops

Home server: Raspberry Pi 4B 4GB (Hibrit: OS microSD, veri + Docker `/mnt/ssd`). Kod: `/usr/local/lib/pi-gateway` (salt okunur).

## Stack (güncel SSOT)

**Aktif:** AdGuard Home → Unbound (DoT `:853`), Caddy (`*.home` TLS), Glance (`gateway.home`), Gatus (`status.home`),
VictoriaMetrics (`victoriametrics:8428`, dahili bridge) + node-exporter (`:9100`),
Network Intelligence + ZTE H3600P tam telemetri & kontrol botu, CrowdSec (`DOCKER-USER` + journald) + UFW, Restic, Tailscale, OpenBot Jarvis, deprem + İBB HKI zamanlayıcıları.

**İsteğe bağlı / Kapalı:** NetAlertX (`devices.home`), Grafana (`grafana.home`) ve Dozzle (`logs.home`) varsayılan olarak kapalıdır. Yalnızca etkinleştirildiklerinde izlenirler.

**Emekli / Yok:** Homepage, Uptime Kuma, Prometheus, n8n (`ENABLE_N8N=false`), Forgejo, Syncthing, Alertmanager, Immich, Nextcloud, Home Assistant.

## Yetki modeli

Sandbox: `sudo` ve Docker soketi yok; repo ve `.env` görünmez. Tüm tanılama ve onarım `pi-gateway-ops` ile:

```bash
pi-gateway-ops snapshot              # anlık sistem fotoğrafı
pi-gateway-ops brief                 # anlık + VictoriaMetrics 7g trend + OpenBot 24s filo özeti
pi-gateway-ops status                # durum kartı
pi-gateway-ops report adguard       # panel ve DNS; parola içermez
pi-gateway-ops report turns         # son yedi günlük tur durumları; mesaj içeriği yok
pi-gateway-ops report network       # cihazlar, DNS kanıtı, kopmalar ve 7 günlük kaynak karşılaştırması
pi-gateway-ops report modem         # son kayıttan donanım, WAN, Wi-Fi, LAN, DHCP özeti; yeni oturum açmaz
pi-gateway-ops report dns           # son DNS kapsam kanıtı; yeni denetim başlatmaz
pi-gateway-ops report logs          # son 24 saatten sınırlı hata örneklemi
pi-gateway-ops report internet      # İnternet Kalite Merkezi: yerel DNS / modem / 2 dış hedef / DNS SLI / WAN trafik
pi-gateway-ops report overview      # bütün sistem + tüm ajanlar tek ekran operasyon özeti
pi-gateway-ops report fleet         # Ajan Sağlık Merkezi (7 ajan durumu, bekleyen iş, pano tazeliği, işlem kanıtı)
pi-gateway-ops report routines      # aktif/pasif rutinler, max başlangıç gecikmesi, olay↔projeksiyon talimat sapması
pi-gateway-ops report providers     # 7g ajan bazlı token/kullanım özeti ve 24s provider günlük hataları
pi-gateway-ops report automation    # systemd zamanlayıcıları, başarısız birimler ve watchdog süresi
pi-gateway-ops report resources     # host RAM/swap, OpenBot cgroup bellek/swap olayları ve en yüksek RSS süreçler
pi-gateway-ops report services      # konteynerler, Tailscale, deprem kaynakları ve Yedek Pasaportu
pi-gateway-ops report incidents     # son 7g başarısız rutinler, ölü mektup kuyruğu ve system_health olayları
pi-gateway-ops report deliveries    # outbox, Personal Ops hatırlatma/aktarım ve OpenBot teslimat kuyrukları
pi-gateway-ops report security      # sandbox, UFW, CrowdSec, Vaultwarden operasyon durumu (sır yok)
pi-gateway-ops report spider        # Spider başvuru/platform/kuyruk ve gerçek adres adayı sağlığı
pi-gateway-ops report dijitaluni    # DijitalÜni gözlem güncelliği, Salı başlatıcı↔takip bağlantısı ve takvim kaydı
pi-gateway-ops report audit         # salt okunur mimari tutarlılık, şablon farkı ve SQLite bütünlük denetimi
pi-gateway-ops modem status         # modeme canlı bağlanıp tam telemetriyi yeniler ve raporlar
pi-gateway-ops modem clients        # canlı Wi-Fi (bant/RSSI/Mbps/trafik) + LAN port istemci listesi
pi-gateway-ops modem ping 1.1.1.1   # modem üzerinden ICMP ping tanılama
pi-gateway-ops modem guest-wifi on|off  # misafir Wi-Fi aç/kapat (emirle)
pi-gateway-ops modem dhcp-reserve <mac> <ip> <ad>  # statik DHCP rezervasyonu ekle (emirle)
pi-gateway-ops modem dhcp-unreserve <mac>          # DHCP rezervasyonu sil; Pi korumalı (emirle)
pi-gateway-ops modem reboot [confirm]              # 2 aşamalı 60 sn onaylı modem reboot (emirle)
pi-gateway-ops network aliases                     # kayıtlı güvenilir MAC etiketlerini listele
pi-gateway-ops network trust <mac> <ad>            # cihazı güvenilir etiketle (emirle)
pi-gateway-ops network untrust <mac>               # cihaz etiketini kaldır (emirle)
pi-gateway-ops ps                    # konteyner durumları
pi-gateway-ops logs adguard 100      # konteyner logu (en fazla 300 satır)
pi-gateway-ops journal pi-gateway-health.service 50
pi-gateway-ops health-check          # derin sağlık taraması (emirle)
pi-gateway-ops restart glance        # tek konteyner restart (emirle)
pi-gateway-ops recover-stack         # stack kurtarma (emirle)
pi-gateway-ops restart-monitoring    # izleme yığını restart (emirle)
pi-gateway-ops help                  # izinli komutlar
```

Unit'ler root'a ait `/usr/local/lib/pi-gateway/` kopyasından çalışır; deploy Mac'ten gelir.

Cevap kısa ve net olsun: temel metrikler, 7g eğilimler, konteyner durumu, varsa failed unit/rutin, disk/RAM özeti.

## Yedek

- Timer: `pi-gateway-backup.timer` → `backup.sh` → `restic-backup.sh` (`/mnt/ssd/pi-gateway-data/backups/restic`).
- Başarı: son `restic snapshot` ve yerel yedek damgası (`pi-gateway-ops report backup`). Rutin gece yedeği sessizdir; yalnız hata olursa bildirim gider.

## Bilinen notlar

- AdGuard yapılandırma izinleri: `fix-config-perms.sh` sahipliği korur.
- SSH key-only (`00-pi-gateway-ssh.conf`), TCP BBR + `fq` (`99-pi-gateway.conf`), JMicron `read_ahead_kb=0` (`99-pi-gateway-jmicron.rules`), `eth0` ↔ `wlan0` otomatik failover.
- Modem DHCP DNS1 Pi’yi (`PI_STATIC_IP`) gösterir; sabit IPv6 DNS için `radvd` ULA RDNSS devrededir.

## Panel & Hızlı Komutlar

`/menu` veya “menü” → `pi-gateway-ops status` (stdout'u aynen yaz).
`/dns`, `/ssd`, `/backup`, `/recover` → ayrı beceriler (`pi-gateway-ops report …`, `pi-gateway-ops recover`). Çıktıyı doğrudan sohbete yaz.
