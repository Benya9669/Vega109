# Shared by the full installer and the add-only module service.
disable_bluealsa() {
  if (( ! OFFLINE )); then
    detail "Останавливаем BlueALSA, если он установлен"
    systemctl disable --now bluealsa.service bluealsa-aplay.service 2>/dev/null || true
  fi
  for unit in bluealsa.service bluealsa-aplay.service; do
    systemctl mask "$unit" 2>/dev/null || true
  done
}

setup_bluez() {
  log "Настраиваем BlueZ"
  BLUETOOTH_CONF=/etc/bluetooth/main.conf
  if [[ -f "$BLUETOOTH_CONF" && ! -f "${BLUETOOTH_CONF}.vega-original" ]]; then
    detail "Сохраняем исходную конфигурацию BlueZ в main.conf.vega-original"
    cp -a "$BLUETOOTH_CONF" "${BLUETOOTH_CONF}.vega-original"
  fi
  detail "Настраиваем имя Bluetooth-приёмника и окно сопряжения на 120 с"
  python3 - "$BLUETOOTH_CONF" "$BT_NAME" <<'PY'
import configparser
import os
import sys
import tempfile

path, name = sys.argv[1], sys.argv[2]
parser = configparser.RawConfigParser(interpolation=None, strict=False)
parser.optionxform = str
if os.path.exists(path):
    parser.read(path, encoding="utf-8")
for section in ("General", "Policy"):
    if not parser.has_section(section):
        parser.add_section(section)
parser.set("General", "Name", name)
# MediaPlayer1.ObexPort and Track.ImgHandle are experimental on Debian 13.
parser.set("General", "Experimental", "true")
parser.set("General", "Class", "0x240414")
parser.set("General", "ControllerMode", "dual")
parser.set("General", "DiscoverableTimeout", "120")
parser.set("General", "PairableTimeout", "120")
parser.set("General", "FastConnectable", "true")
parser.set("General", "JustWorksRepairing", "always")
parser.set("General", "AutoEnable", "true")
parser.set("Policy", "AutoEnable", "true")
fd, tmp = tempfile.mkstemp(prefix="main.conf.", dir=os.path.dirname(path))
os.close(fd)
with open(tmp, "w", encoding="utf-8") as fh:
    parser.write(fh)
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PY
}

verify_ldac() {
  printf '%s  %s\n' '460439c07f788d63e6012697ceb614b11c36887c4dc137d8235788e973a34a43' "$ldac_bundle" | sha256sum --check --status ||
    { warn "Архив LDAC отсутствует или повреждён"; exit 1; }
}

setup_ldac() {
  log "Проверяем и подключаем декодер LDAC 1.6.9"
  (
    stage_ldac=$(mktemp -d)
    trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$stage_ldac"' EXIT
    tar -xzf "$ldac_bundle" --no-same-owner -C "$stage_ldac"
    /usr/local/bin/vega-ldac enable "$stage_ldac/vega-ldac-pipewire-1.6.9-arm64"
  )
}

setup_mdns() {
  install -m 0644 "$ROOT/packaging/avahi/vega.service" /etc/avahi/services/vega.service
  sed -i "s#<port>8080</port>#<port>$PORT</port>#" /etc/avahi/services/vega.service

  log "Настраиваем поиск Vega в сетях с IPv6"
  mdns_args=(--apply --if-unset)
  if (( OFFLINE )); then mdns_args+=(--offline); fi
  step "Публикация IPv4 через IPv6 mDNS (Avahi)" python3 "$ROOT/scripts/vega-mdns" "${mdns_args[@]}" ||
    warn "Не удалось настроить поиск по IPv6. В пульте можно ввести IPv4 вручную."
}
