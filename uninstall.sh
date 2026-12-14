#!/usr/bin/env bash
# Remove Vega. By default the settings, queue and Bluetooth pairings are kept.
# Usage: sudo ./uninstall.sh [--purge]
set -Eeuo pipefail

PURGE=0
for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    -h|--help) sed -n '2,4p' "$0"; exit 0 ;;
    *) echo "Неизвестный аргумент: $arg" >&2; exit 2 ;;
  esac
done

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  echo "Запустите: sudo ./uninstall.sh" >&2
  exit 1
fi

exec 8>/run/vega-control.lock
flock -n 8 || { echo "Дождитесь завершения операции в панели Vega" >&2; exit 1; }
if id vega >/dev/null 2>&1; then
  UID_VEGA=$(id -u vega)
  runuser -u vega -- env \
    XDG_RUNTIME_DIR="/run/user/$UID_VEGA" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UID_VEGA/bus" \
    systemctl --user disable --now vega-panel.service vega-mqtt.service vega.service 2>/dev/null || true
fi
systemctl disable vega-ota-recover.service 2>/dev/null || true
rm -f /etc/systemd/system/vega-ota.service /etc/systemd/system/vega-ota-recover.service /usr/local/lib/vega-ota.py /run/vega-ota-job.json
systemctl disable --now vega-control.socket 2>/dev/null || true
rm -f /etc/systemd/system/vega-control.socket /etc/systemd/system/vega-control@.service \
  /etc/systemd/system/vega-add-module.service /run/vega-module-job.json
rm -f /etc/avahi/services/vega.service.paused /etc/avahi/services/vega.service.disabled
systemctl disable --now vega-bt-agent.service 2>/dev/null || true
systemctl disable --now vega-smb-mount.path vega-smb-mount.service 2>/dev/null || true
umount /mnt/vega-smb 2>/dev/null || true
if [[ -x /usr/local/bin/vega-ldac ]]; then
  /usr/local/bin/vega-ldac disable
fi
if [[ -x /usr/local/bin/vega-usb ]] && grep -qsx '# Managed by vega-usb' /etc/systemd/system/mnt-vegausb.mount; then
  /usr/local/bin/vega-usb disable
fi
if [[ -x /usr/local/bin/vega-oled && -f /etc/vega/oled.conf ]]; then
  /usr/local/bin/vega-oled disable
fi
loginctl disable-linger vega >/dev/null 2>&1 || true
rm -f /var/lib/systemd/linger/vega

audio_generator=/etc/systemd/user-generators/vega-user-audio-generator
if [[ -f "$audio_generator" ]]; then
  "$audio_generator" --remove
fi

rm -f /etc/systemd/system/vega-bt-agent.service
rm -f /etc/systemd/system/vega-smb-mount.service
rm -f /etc/systemd/system/vega-smb-mount.path
rm -f /etc/systemd/user/vega.service /etc/systemd/user/vega-update.service
rm -f /etc/systemd/user/vega-panel.service /etc/systemd/user/vega-mqtt.service
rm -f /etc/wireplumber/wireplumber.conf.d/99-vega.conf
rm -f /etc/avahi/services/vega.service
rm -f /usr/local/bin/vega-usb /usr/local/bin/vega-oled /usr/local/bin/vega-status /usr/local/bin/vega-soak /usr/local/bin/vega-restart /usr/local/bin/vega-logs /usr/local/bin/vega-ldac
rm -rf /opt/vega /usr/share/vega
systemctl daemon-reload 2>/dev/null || true

if [[ $PURGE -eq 1 ]]; then
  rm -f /etc/vega/modules.conf /etc/vega/disabled.conf
  rm -rf /var/lib/vega /var/cache/vega
  rm -f /var/lib/systemd/linger/vega
  if id vega >/dev/null 2>&1; then
    userdel vega 2>/dev/null || true
    groupdel vega 2>/dev/null || true
  fi
  echo "Vega удалена вместе с настройками и очередью."
else
  echo "Vega удалена. Настройки, очередь и сопряжения сохранены в /var/lib/vega."
fi
