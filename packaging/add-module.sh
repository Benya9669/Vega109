#!/usr/bin/env bash
# Runs only from the root-owned installer kit. Never interpret client package names.
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export DEBIAN_FRONTEND=noninteractive
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/packaging/install-modules.sh"
source "$ROOT/packaging/module-setup.sh"
[[ $# == 2 && $2 =~ ^[a-z]+$ && " ${module_ids[*]} spotify " == *" $2 "* ]] || exit 2
modules=core,$2
PORT=${VEGA_PORT:-8080}
[[ $PORT =~ ^[1-9][0-9]{3,4}$ ]] && (( PORT >= 1024 && PORT <= 65535 )) || exit 2
OFFLINE=0
BT_NAME="VEGA-109 BT"
ldac_bundle="$ROOT/dist/vega-ldac-pipewire-1.6.9-arm64.tgz"
packages=() commands=() imports=()
optional_dependencies
if has_module spotify; then packages+=(librespot); commands+=(librespot); fi

log() { printf '%s\n' "$1"; }
detail() { log "$1"; }
warn() { log "$1" >&2; }
step() { shift; "$@"; }

case "$1" in
  plan)
    printf '%s\n' "${packages[@]}"
    exit 0 ;;
  refresh|packages|setup) [[ $EUID == 0 ]] || exit 1 ;;
  *) exit 2 ;;
esac
if has_module ldac; then
  verify_ldac
  /usr/local/bin/vega-ldac --compatible
fi
if [[ $1 == refresh ]]; then
  exec apt-get -o Acquire::Retries=2 -o Acquire::http::Timeout=30 -o APT::Update::Error-Mode=any update
fi
if [[ $1 == packages ]]; then
  exec apt-get -o DPkg::Lock::Timeout=60 -o Acquire::Retries=2 -o Acquire::http::Timeout=30 \
    -o Dpkg::Options::=--force-confold install -y --no-install-recommends --no-remove --no-upgrade "${packages[@]}"
fi

for name in "${commands[@]}"; do command -v "$name" >/dev/null; done
python3 -IB -c 'import importlib,sys
for name in sys.argv[1:]:
    importlib.import_module(name)' "${imports[@]}"

for unit in "${vega_units[@]}"; do
  install -m 0644 "$ROOT/packaging/systemd/$unit" "/etc/systemd/system/$unit"
done
if has_module bluetooth; then
  disable_bluealsa
  getent group bluetooth >/dev/null || groupadd --system bluetooth
  usermod -aG bluetooth vega
  install -D -m 0644 "$ROOT/packaging/wireplumber/99-vega.conf" /etc/wireplumber/wireplumber.conf.d/99-vega.conf
  setup_bluez
  if command -v rfkill >/dev/null; then rfkill unblock bluetooth || warn "Проверьте rfkill"; fi
elif has_module smb; then
  install -d -o vega -g vega -m 0755 /run/vega-smb
elif has_module mdns; then
  install -d -m 0755 /etc/avahi/services
  setup_mdns
elif has_module ldac; then
  setup_ldac
fi
systemctl daemon-reload
case "$2" in
  airplay) receiver=shairport-sync ;;
  dlna) receiver=gmediarender ;;
  spotify) receiver=librespot ;;
  *) receiver="" ;;
esac
if [[ -n $receiver && ( -f /usr/lib/systemd/system/$receiver.service ||
      -f /etc/systemd/system/$receiver.service || -f /etc/init.d/$receiver ) ]]; then
  systemctl disable --now "$receiver.service"
fi
for unit in "${system_units[@]}"; do
  systemctl enable --now "$unit"
done
if has_module bluetooth; then systemctl restart bluetooth.service; fi
for unit in "${vega_units[@]}"; do systemctl enable "$unit"; done
