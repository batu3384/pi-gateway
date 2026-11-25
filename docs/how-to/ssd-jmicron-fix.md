# SSD Boot — Professional Diagnosis and Fix

Updated: 2026-07-11

## Facts (forums + official docs)

1. **SSD / image can be fine on Mac**; Pi USB **bootloader** stage is separate.
2. `usb-storage.quirks` is a **Linux kernel** setting. On the rainbow screen (no kernel) it **does nothing**.
3. YongzhenWeiye = JMicron **JMS583** (`152d:0583`) — known Pi 4 incompatibility ([rpi-eeprom#266](https://github.com/raspberrypi/rpi-eeprom/issues/266)).
4. Bootloader fixes live in **EEPROM**: `USB_MSD_PWR_OFF_TIME=0`, `USB_MSD_DISCOVER_TIMEOUT`, `USB_MSD_STARTUP_DELAY`.

## Done on Mac (`harden-ssd-boot.sh`)

- quirks + rootdelay=25
- quiet/splash removed (boot log visible)
- boot_delay=5, hdmi_force_hotplug, usb_max_current
- ssh + cloud-init check

## Required on Pi — with SD (manual or script)

**Architecture A (SD boot + SSD root):** `BOOT_ORDER=0xf41` (SD first)  
**Architecture B (full USB boot, SD removed):** `BOOT_ORDER=0xf14` (USB first)

Automatic (A):
```bash
CONFIRM_EEPROM_FIX=yes sudo bash ~/pi-gateway/scripts/pi/fix-eeprom-usb-ssd.sh
sudo reboot
```

Manual:
```bash
sudo -E rpi-eeprom-config --edit
```

For architecture A, add / update:

```
BOOT_ORDER=0xf41
USB_MSD_PWR_OFF_TIME=0
USB_MSD_DISCOVER_TIMEOUT=25000
USB_MSD_STARTUP_DELAY=5000
```

Save, `sudo reboot`. Then verify:

```bash
sudo rpi-eeprom-config | grep -E 'BOOT_ORDER|USB_MSD'
```

## Test sequence

1. SD booted → attach SSD → `lsusb` / `lsblk` (disk should appear in Linux)
2. EEPROM script → reboot → verify
3. Remove SD → SSD on USB **2.0** → power on
4. If that fails: ASMedia enclosure or `make install` from SD

## Permanent fix

USB-SATA adapter with ASMedia chipset. 24/7 USB boot with JMicron is not recommended.

## Runtime auto-recovery (hybrid data disk — no new hardware)

Kernel quirk alone is not enough when the bridge flaps after boot. Pi Gateway software path:

1. **Prevent** — cmdline: `usb-storage.quirks=152d:0583:u` (UAS off) + `usbcore.quirks=152d:0583:k` (`USB_QUIRK_NO_LPM`) + `usbcore.autosuspend=-1`. fstab: `nodiscard`. udev: `power/control=on`, USB3 LPM U1/U2 off, `queue/max_sectors_kb=120`, `queue/read_ahead_kb=0` (prevents silent async readahead read corruption on JMS583 BOT + Pi 4B VL805).
2. **Detect** — `ssd_mount_healthy()`: `mountpoint` + timed write probe. `pi-ssd-health.timer` every **90 s** (plus the 5-minute health check). udev starts `pi-ssd-watch.service` on add (`SYSTEMD_WANTS`) and remove (`RUN`).
3. **Soft-reset ladder** — (1) LPM/autosuspend off (2) lazy unmount of a hung mount (`umount -l`) (3) usb-storage unbind/bind (4a) **bus dropout:** disable all USB ports at once (`ssd_usb_port_bus_wide_cycle`, ~15 s off — the Pi 4 has no per-port power switching, so cycling one port does not cut VBUS) (4b) **hang:** cycle the remembered port, then the others in turn (5) delete ghost devices (`device/delete`) (6) xHCI rebind — automatic on a bus dropout. Failed dropout recoveries do not consume the rate limit.
4. **Degraded** — if still dead: `/run/pi-gateway/storage-degraded`, stop app containers, `COMPOSE_RECOVER_MODE=core-dns`. Host `:53` DoT fallback (`pi-gateway-dns-fallback.service`) keeps LAN DNS up while dockerd/overlay is wedged.
5. **Restore** — remount → symlink → full stack.

udev: `host/udev/99-pi-gateway-jmicron.rules`.

**Ceiling:** if the VL805 host controller itself wedges, port cycle may not enumerate — optional `SSD_USB_RESET_REBOOT=true` (default off). Software path is the default; enclosure firmware update is extra, not required.
