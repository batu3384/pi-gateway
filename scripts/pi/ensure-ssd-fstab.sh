#!/usr/bin/env bash
# /mnt/ssd fstab satirini dogrular — silinirse veya yanlissa duzeltir
set -euo pipefail
export PATH="/usr/sbin:/sbin:${PATH}"
MOUNT="/mnt/ssd"
LABEL="pi-data"
LOG_TAG="pi-gateway-fstab"
log() {
  logger -t "$LOG_TAG" "$*"
  echo "[ensure-fstab] $*"
}
run_root() {
  if [[ "${EUID}" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}
root_disk() {
  local src pk
  src="$(findmnt -n -o SOURCE / 2>/dev/null || true)"
  pk="$(lsblk -no PKNAME "$src" 2>/dev/null | head -1 || true)"
  if [[ -n "$pk" ]]; then
    echo "/dev/${pk}"
    return 0
  fi
  if [[ "$src" == /dev/mmcblk* || "$src" == /dev/nvme* ]]; then
    echo "$src" | sed -E 's/p[0-9]+$//'
  else
    echo "$src" | sed -E 's/[0-9]+$//'
  fi
}
partition_id() {
  local part="$1"
  local id
  id="$(blkid -o value -s PARTUUID "$part" 2>/dev/null || true)"
  if [[ -n "$id" ]]; then
    echo "PARTUUID=${id}"
    return 0
  fi
  id="$(blkid -o value -s UUID "$part" 2>/dev/null || true)"
  [[ -n "$id" ]] || return 1
  echo "UUID=${id}"
}
find_ssd_partition() {
  local by_label root base dev part existing_id expected_part
  export PATH="/usr/sbin:/sbin:${PATH}"
  by_label="$(blkid -L "$LABEL" 2>/dev/null || true)"
  if [[ -n "$by_label" && -b "$by_label" ]]; then
    echo "$by_label"
    return 0
  fi
  existing_id="$(fstab_entry_id || true)"
  if [[ -n "$existing_id" ]]; then
    expected_part="$(blkid "$existing_id" -o device 2>/dev/null || true)"
    if [[ -n "$expected_part" && -b "$expected_part" ]]; then
      echo "$expected_part"
      return 0
    fi
    log "WARN: fstab kimligi mevcut diski gostermiyor — yeniden aranacak"
  fi
  root="$(root_disk)"
  for dev in /dev/sd[a-z] /dev/sd[a-z][a-z]; do
    [[ -b "$dev" ]] || continue
    base="$(basename "$dev")"
    [[ "$root" == *"$base"* ]] && continue
    part="${dev}1"
    [[ -b "$part" ]] || continue
    grep -qx "$LABEL" < <(blkid -o value -s LABEL "$part" 2>/dev/null) || continue
    grep -qx ext4 < <(blkid -o value -s TYPE "$part" 2>/dev/null) || continue
    echo "$part"
    return 0
  done
  for dev in /dev/nvme*n*; do
    [[ -b "$dev" ]] || continue
    [[ "$dev" =~ p[0-9]+$ ]] && continue
    base="$(basename "$dev")"
    [[ "$root" == *"$base"* ]] && continue
    part="${dev}p1"
    [[ -b "$part" ]] || continue
    grep -qx "$LABEL" < <(blkid -o value -s LABEL "$part" 2>/dev/null) || continue
    grep -qx ext4 < <(blkid -o value -s TYPE "$part" 2>/dev/null) || continue
    echo "$part"
    return 0
  done
  return 1
}
fstab_entry_id() {
  awk -v mnt="$MOUNT" '$1 !~ /^#/ && $2 == mnt {print $1; exit}' /etc/fstab 2>/dev/null
}
fstab_entry_matches() {
  local part="$1"
  local current expected
  expected="$(partition_id "$part")" || return 1
  current="$(fstab_entry_id || true)"
  [[ -n "$current" && "$current" == "$expected" ]]
}
write_fstab_entry() {
  local part="$1"
  local entry id_spec existing tmp_fstab
  id_spec="$(partition_id "$part")" || {
    log "WARN: partition kimligi alinamadi: $part"
    return 1
  }
  entry="${id_spec} ${MOUNT} ext4 defaults,noatime,nodiscard,nofail,x-systemd.device-timeout=30 0 2"
  if fstab_entry_matches "$part" \
    && awk -v mnt="$MOUNT" '$1 !~ /^#/ && $2 == mnt && $4 ~ /(^|,)nodiscard(,|$)/ { found=1 } END { exit !found }' /etc/fstab; then
    log "fstab OK ($MOUNT -> $part)"
    return 0
  fi
  existing="$(fstab_entry_id || true)"
  tmp_fstab="$(mktemp)"
  if [[ -n "$existing" ]]; then
    log "fstab guncelleniyor (eski satir degisiyor)"
    awk -v mnt="$MOUNT" '!($1 !~ /^#/ && $2 == mnt)' /etc/fstab >"$tmp_fstab"
  else
    log "fstab ekleniyor: $entry"
    cat /etc/fstab >"$tmp_fstab"
  fi
  printf '%s\n' "$entry" >>"$tmp_fstab"
  run_root cp -a /etc/fstab /etc/fstab.bak 2>/dev/null || true
  run_root install -o root -g root -m 644 "$tmp_fstab" /etc/fstab
  rm -f "$tmp_fstab"
  run_root systemctl daemon-reload 2>/dev/null || true
  log "fstab guncellendi"
}
# SD root standart satirlari (/, /boot/firmware) kaybolmus olabilir (Temmuz migrasyonu).
# /boot/firmware mount degilse kernel/firmware apt guncellemesi boot bolumune yazamaz,
# ssd_quirk_present cmdline.txt'yi bulamaz (sahte WARN).
ensure_sd_root_entries() {
  local root_src boot_part root_id boot_id
  root_src="$(findmnt -n -o SOURCE / 2>/dev/null || true)"
  [[ "$root_src" == /dev/mmcblk* ]] || return 0
  boot_part="${root_src%p*}p1"
  [[ -b "$boot_part" ]] || return 0
  if ! awk '$2 == "/" && $1 !~ /^#/ {f=1} END {exit !f}' /etc/fstab; then
    root_id="$(partition_id "$root_src")" || return 0
    run_root bash -c "echo '${root_id} / ext4 defaults,noatime 0 1' >> /etc/fstab"
    log "fstab / satiri eklendi (${root_id})"
  fi
  if [[ -d /boot/firmware ]] \
    && ! awk '$2 == "/boot/firmware" && $1 !~ /^#/ {f=1} END {exit !f}' /etc/fstab; then
    boot_id="$(partition_id "$boot_part")" || return 0
    run_root bash -c "echo '${boot_id} /boot/firmware vfat defaults 0 2' >> /etc/fstab"
    log "fstab /boot/firmware satiri eklendi (${boot_id})"
    run_root systemctl daemon-reload 2>/dev/null || true
    mountpoint -q /boot/firmware || run_root mount /boot/firmware 2>/dev/null \
      || log "WARN: /boot/firmware mount basarisiz"
  fi
}
main() {
  REMOTE_DIR="${REMOTE_DIR:-/home/${SUDO_USER:-${USER:-pi}}/pi-gateway}"
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  _PG_ENV_LIB="${SCRIPT_DIR}/../lib/env-file.sh"
  PG_SCRIPT_NAME="$(basename "$0")"
  # shellcheck source=../lib/env-file.sh
  source "${_PG_ENV_LIB:?}"
  read_remote_dotenv || { echo "[${PG_SCRIPT_NAME:-script}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
  STORAGE_TYPE="${STORAGE_TYPE:-hybrid}"
  if [[ "$STORAGE_TYPE" == "ssd-root" || "$STORAGE_TYPE" == "ssd" ]]; then
    log "STORAGE_TYPE=${STORAGE_TYPE} — ayri /mnt/ssd fstab gerekmez, atlandi"
    exit 0
  fi
  ensure_sd_root_entries || log "WARN: SD root fstab satirlari kontrol edilemedi"
  local part attempt
  local max_attempts="${ENSURE_FSTAB_MAX_ATTEMPTS:-15}"
  [[ "$max_attempts" =~ ^[0-9]+$ ]] || max_attempts=15
  (( max_attempts < 1 )) && max_attempts=1
  for attempt in $(seq 1 "$max_attempts"); do
    if part="$(find_ssd_partition)"; then
      write_fstab_entry "$part"
      exit 0
    fi
    if (( attempt < max_attempts )); then
      log "USB veri diski henuz yok — deneme $attempt/$max_attempts"
      sleep 2
    fi
  done
  log "HATA: USB veri diski bulunamadi ($max_attempts deneme)"
  # DNS degraded: fstab zaten nofail olabilir; deploy'u kilitleme
  if [[ "${DNS_DEGRADED_ON_SSD_LOSS:-true}" == "true" || "${STORAGE_FALLBACK_SD:-false}" == "true" ]]; then
    log "WARN: SSD yok — DNS_DEGRADED izinli, fstab atlandi (disk takilinca ensure-fstab tekrar dener)"
    exit 0
  fi
  exit 1
}
main "$@"
