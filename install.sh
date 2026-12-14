#!/usr/bin/env bash
# Vega installer for Debian/Armbian (Orange Pi Zero 2W).
# sudo ./install.sh [--tui|--non-interactive] [--modules=LIST] [--offline] [--check]
#   --tui  открыть меню в терминале, в том числе с --check
#   --non-interactive  использовать сохранённый или стандартный набор
#   --modules=LIST  core, default, all или список через запятую
#   bluetooth,smb,mdns,airplay,dlna,oled,panel,mqtt,ldac (ядро включено всегда)
#   --check  только проверка, без установки
#   --offline  подготовка образа без запуска служб и меню
#   VEGA_KEEP_USER_AUDIO=1  сохранить звук других пользователей
#   VEGA_KEEP_SYSTEM_AIRPLAY=1  сохранить отдельную службу Shairport Sync
set -Eeuo pipefail
started=$SECONDS

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OFFLINE=0
CHECK=0
ui=auto
module_request=${VEGA_MODULES-}
for arg in "$@"; do
  case "$arg" in
    --offline) OFFLINE=1 ;;
    --check) CHECK=1 ;;
    --tui|--non-interactive)
      [[ $ui == auto || $ui == "$arg" ]] || { echo "Выберите один режим установки" >&2; exit 2; }
      ui=$arg ;;
    --modules=*) module_request=${arg#*=}
      [[ -n $module_request ]] || { echo "Пустой список модулей" >&2; exit 2; } ;;
    -h|--help)
      sed -n '2,11p' "$0"
      exit 0
      ;;
    *)
      echo "Неизвестный аргумент: $arg" >&2
      exit 2
      ;;
  esac
done

if [[ $CHECK -eq 0 && ${EUID:-$(id -u)} -ne 0 ]]; then
  echo "Запустите установщик от root: sudo ./install.sh" >&2
  exit 1
fi

BT_NAME="${VEGA_BT_NAME:-VEGA-109 BT}"
previous_port=""
if [[ -f /etc/systemd/user/vega.service ]]; then
  previous_port=$(sed -n 's/^Environment=VEGA_PORT=\([0-9]*\)$/\1/p' /etc/systemd/user/vega.service)
fi
PORT="${VEGA_PORT:-${previous_port:-8080}}"
if ! [[ "$PORT" =~ ^[1-9][0-9]{3,4}$ ]] || (( PORT < 1024 || PORT > 65535 )); then
  echo "VEGA_PORT должен быть числом от 1024 до 65535" >&2
  exit 2
fi
export DEBIAN_FRONTEND=noninteractive

heading='' success='' reset=''
if [[ -t 1 && -z ${NO_COLOR:-} ]]; then
  heading=$'\033[1;33m'
  success=$'\033[1;32m'
  reset=$'\033[0m'
fi
log() {
  stage=$1
  printf '\n%s[%3d с] ==> %s%s\n' "$heading" "$((SECONDS-started))" "$stage" "$reset"
}
detail() { printf '[%3d с]     %s\n' "$((SECONDS-started))" "$1"; }
warn() { printf '[%3d с] [!] %s\n' "$((SECONDS-started))" "$1" >&2; }

# Only print our own labels. Command arguments may contain private settings.
step() {
  local label=$1 begin=$SECONDS owner=$BASHPID watcher rc=0
  shift
  detail "$label"
  (
    trap - ERR
    while sleep 5 >/dev/null 2>&1 && kill -0 "$owner" 2>/dev/null; do
      detail "Ждём $((SECONDS-begin)) с — $label"
    done
  ) &
  watcher=$!
  "$@" || rc=$?
  kill "$watcher" 2>/dev/null || true
  wait "$watcher" 2>/dev/null || true
  if (( rc != 0 )); then
    warn "$label — код $rc, прошло $((SECONDS-begin)) с"
    return "$rc"
  fi
  detail "Выполнено за $((SECONDS-begin)) с"
}

quiet() { "$@" >/dev/null 2>&1; }

if (( ! CHECK && ! OFFLINE )); then
  exec 8>/run/vega-control.lock
  flock -n 8 || { warn "Дождитесь завершения операции в панели Vega"; exit 1; }
fi

log "Проверяем комплект Vega"
trap 'rc=$?; if (( BASH_SUBSHELL == 0 )); then warn "Сбой на этапе «$stage», строка $LINENO, код $rc"; fi; exit "$rc"' ERR
[[ -s "$ROOT/backend/vega/__init__.py" ]] || { warn "Неполный комплект, нет backend/vega/__init__.py"; exit 1; }
version=$(sed -n 's/^__version__ = "\([0-9a-z.-]*\)"$/\1/p' "$ROOT/backend/vega/__init__.py")
detail "Версия пакета ${version:-не определена}, порт $PORT"
if (( CHECK )); then detail "Только проверка, без установки"; fi
if (( OFFLINE )); then detail "Подготовка образа без запуска служб"; fi

if [[ -r /etc/os-release ]]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  if [[ "${ID:-}" != "debian" && "${ID_LIKE:-}" != *debian* ]]; then
    warn "Проект рассчитан на Debian/Armbian. Обнаружено: ${PRETTY_NAME:-unknown}."
  fi
fi

if [[ $OFFLINE -eq 0 ]]; then
  detail "Проверяем, кто слушает TCP-порт $PORT"
  if ! command -v ss >/dev/null; then
    warn "Для проверки порта установите iproute2"
    exit 1
  fi
  listeners=$(ss -H -ltnp "sport = :$PORT")
  if [[ -n "$listeners" ]]; then
    uid_vega=$(id -u vega 2>/dev/null || true)
    pid=""
    if [[ $EUID -eq 0 && -n "$uid_vega" && -S /run/user/$uid_vega/bus ]]; then
      pid=$(runuser -u vega -- env XDG_RUNTIME_DIR="/run/user/$uid_vega" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid_vega/bus" \
        systemctl --user show -p MainPID --value vega.service)
    fi
    while IFS= read -r line; do
      if [[ ! "$pid" =~ ^[1-9][0-9]*$ || "$line" != *"pid=$pid,"* ]]; then
        warn "Порт $PORT занят другим процессом. Выберите свободный VEGA_PORT."
        exit 1
      fi
    done <<< "$listeners"
    detail "Порт занят текущей службой Vega, PID $pid"
  else
    detail "Порт свободен"
  fi
fi

for file in packaging/ota.py packaging/ota.sha256 packaging/system-abi packaging/systemd/vega-ota.service \
            packaging/systemd/vega-ota-recover.service packaging/add-module.sh packaging/module-setup.sh packaging/systemd/vega-add-module.service \
            packaging/systemd/vega-bt-agent.service packaging/systemd/vega-smb-mount.service \
            packaging/systemd/vega-smb-mount.path packaging/wireplumber/99-vega.conf packaging/avahi/vega.service \
            packaging/control.py packaging/systemd/vega-control.socket packaging/systemd/vega-control@.service \
            backend/vega/__main__.py frontend/index.html frontend/sw.js packaging/systemd/vega.service \
            packaging/systemd/vega-panel.service packaging/systemd/vega-mqtt.service \
            packaging/panel.py packaging/vega_local.py packaging/vega_tft.py packaging/vega_mqtt.py \
            packaging/systemd/vega-update.service packaging/app-abi scripts/vega-status scripts/vega-mdns; do
  [[ -s "$ROOT/$file" ]] || { warn "Неполный комплект, нет $file"; exit 1; }
done
[[ -s $ROOT/packaging/install-modules.sh ]] || { warn "Нет packaging/install-modules.sh"; exit 1; }
# shellcheck source=packaging/install-modules.sh
source "$ROOT/packaging/install-modules.sh"
source "$ROOT/packaging/module-setup.sh"
if [[ -f $ROOT/packaging/vega-update.pub ]]; then
  (cd "$ROOT/packaging" && sha256sum --status -c ota.sha256) ||
    { warn "Ключ OTA не соответствует сборке"; exit 1; }
  if [[ -e /etc/vega/ota.pub ]] && ! cmp -s /etc/vega/ota.pub "$ROOT/packaging/vega-update.pub"; then
    warn "На плате закреплён другой ключ OTA. Замена отменена."
    exit 1
  fi
else
  warn "Сборка без ключа OTA. Для первой установки используйте подписанный выпуск GitHub."
fi
read_modules
if [[ $ui == --tui || ( $ui == auto && $CHECK == 0 && $OFFLINE == 0 && -z $module_request && -t 0 && -t 1 ) ]]; then
  if [[ ! -t 0 || ! -t 1 || $OFFLINE == 1 ]]; then
    warn "Для --tui нужен терминал (ssh -t) без --offline. Для скрипта укажите --modules=..."
    exit 2
  fi
  # Windows OpenSSH can allocate a real PTY without sending TERM.
  if [[ ${TERM:-dumb} == dumb ]]; then export TERM=xterm-256color; fi
  module_menu
fi
ldac_bundle="$ROOT/dist/vega-ldac-pipewire-1.6.9-arm64.tgz"
if has_module ldac; then
  verify_ldac
  if ! bash "$ROOT/scripts/vega-ldac" --compatible; then
    warn "LDAC требует Debian ARM64 и PipeWire 1.6.9. Проверим ещё раз после установки пакетов. Автоперехода на backports нет."
  fi
fi
plan_modules
for unit in "${vega_units[@]}"; do
  [[ -s "$ROOT/packaging/systemd/$unit" ]] || { warn "Неполный комплект, нет $unit"; exit 1; }
done
if has_module bluetooth && [[ ! -s "$ROOT/packaging/wireplumber/99-vega.conf" ]]; then
  warn "Нет профиля WirePlumber для Bluetooth"
  exit 1
fi
if has_module mdns && [[ ! -s "$ROOT/packaging/avahi/vega.service" ]]; then
  warn "Нет описания службы Vega для Avahi"
  exit 1
fi
detail "Модули Vega — $modules"
detail "Пакеты APT — ${packages[*]}"
if has_module airplay && [[ ${VEGA_KEEP_SYSTEM_AIRPLAY:-0} == 1 ]]; then
  warn "Отдельный AirPlay сохранится. Пока он запущен, приёмник Vega недоступен."
fi
if [[ $CHECK -eq 1 ]]; then
  log "Комплект файлов проверен, порт $PORT, offline=$OFFLINE. Изменений нет."
  exit 0
fi

if [[ "${VEGA_SKIP_APT:-0}" != "1" ]]; then
  log "Устанавливаем системные зависимости"
  detail "Обновляем список пакетов APT"
  apt-get update
  detail "Устанавливаем зависимости выбранных модулей"
  apt-get install -y --no-install-recommends "${packages[@]}"
else
  detail "Пропускаем APT по VEGA_SKIP_APT=1"
fi

detail "Проверяем системные команды и модули Python"
for required in "${commands[@]}"; do
  command -v "$required" >/dev/null || { warn "Не найдена команда $required"; exit 1; }
done
python3 -c 'import importlib, sys
for name in sys.argv[1:]:
    importlib.import_module(name)' "${imports[@]}"
detail "Зависимости найдены"

log "Проверяем конфликтующие аудиослужбы"
if has_module dlna && [[ -f /usr/lib/systemd/system/gmediarender.service || -f /etc/systemd/system/gmediarender.service || -f /etc/init.d/gmediarender ]]; then
  if (( OFFLINE )); then
    step "Отключение отдельного DLNA в образе" systemctl --root=/ disable gmediarender.service
  else
    step "Передаём управление DLNA плееру Vega" systemctl disable --now gmediarender.service
  fi
fi
if ! has_module airplay; then
  detail "Отдельные службы AirPlay остаются без изменений"
elif [[ ${VEGA_KEEP_SYSTEM_AIRPLAY:-0} == 1 ]]; then
  detail "Сохраняем отдельную службу AirPlay по VEGA_KEEP_SYSTEM_AIRPLAY=1"
elif [[ -f /usr/lib/systemd/system/shairport-sync.service || -f /etc/systemd/system/shairport-sync.service || -f /etc/init.d/shairport-sync ]]; then
  # Vega starts its own shairport-sync process with the current PipeWire sink.
  if (( OFFLINE )); then
    step "Отключение автозапуска отдельного AirPlay в образе" systemctl --root=/ disable shairport-sync.service
  else
    step "Передаём управление AirPlay плееру Vega" systemctl disable --now shairport-sync.service
  fi
fi
if [[ $OFFLINE -eq 0 ]]; then
  if [[ ${VEGA_KEEP_USER_AUDIO:-0} != 1 ]]; then
    detail "Отключаем системный PulseAudio, если он установлен"
    systemctl disable --now pulseaudio.service pulseaudio.socket 2>/dev/null || true
  fi
fi
if has_module bluetooth; then
  disable_bluealsa
fi

log "Создаём пользователя и каталоги"
if ! getent group audio >/dev/null; then groupadd --system audio; fi
if has_module bluetooth && ! getent group bluetooth >/dev/null; then groupadd --system bluetooth; fi
if ! getent group vega >/dev/null; then groupadd --system vega; fi
if ! id vega >/dev/null 2>&1; then
  detail "Создаём системную учётную запись vega"
  useradd --system --home-dir /var/lib/vega --shell /usr/sbin/nologin --gid vega vega
else
  detail "Используем существующую учётную запись vega"
fi
detail "Проверяем группы и права на каталоги"
usermod -aG audio vega
if has_module bluetooth; then usermod -aG bluetooth vega; fi

install -d -o vega -g vega -m 0700 /var/lib/vega
install -d -o vega -g vega -m 0700 /var/cache/vega /var/cache/vega/covers
install -d -m 0755 /opt/vega/backend /usr/share/vega/www
install -d -m 0755 /etc/systemd/user /etc/wireplumber/wireplumber.conf.d
if has_module mdns; then install -d -m 0755 /etc/avahi/services; fi

run_vega() {
  local uid
  uid=$(id -u vega)
  runuser -u vega -- env \
    XDG_RUNTIME_DIR="/run/user/$uid" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
    "$@"
}

if [[ $OFFLINE -eq 0 && -S /run/user/$(id -u vega)/bus ]]; then
  log "Останавливаем предыдущую версию"
  step "Остановка vega.service" quiet run_vega systemctl --user stop vega.service ||
    warn "Служба могла отсутствовать, продолжаем установку"
fi

log "Копируем Vega"
detail "Обновляем сервер в /opt/vega/backend, настройки и очередь остаются в /var/lib/vega"
rm -rf /opt/vega/backend/vega
install -d -m 0755 /opt/vega/backend/vega
cp -a "$ROOT/backend/vega/." /opt/vega/backend/vega/
find /opt/vega/backend -type d -name __pycache__ -prune -exec rm -rf {} +
find /opt/vega/backend -type f -name '*.pyc' -delete
detail "Обновляем веб-интерфейс и локальные шрифты в /usr/share/vega/www"
rm -rf /usr/share/vega/www/*
cp -a "$ROOT/frontend/." /usr/share/vega/www/
# Optional panel and MQTT units are enabled explicitly by the owner.
install -d -m 0755 /opt/vega/panel
for file in panel.py vega_local.py vega_tft.py vega_mqtt.py; do
  install -m 0644 "$ROOT/packaging/$file" "/opt/vega/panel/$file"
done
for component in panel mqtt; do
  install -m 0644 "$ROOT/packaging/systemd/vega-$component.service" "/etc/systemd/user/vega-$component.service"
done
install -m 0644 "$ROOT/README.md" /opt/vega/README.md
if [[ -f "$ROOT/DESIGN.md" ]]; then
  install -m 0644 "$ROOT/DESIGN.md" /opt/vega/DESIGN.md
fi
chown -R root:root /opt/vega /usr/share/vega
chmod -R a+rX /opt/vega /usr/share/vega

detail "Устанавливаем службы systemd и утилиты диагностики"
install -d -m 0755 /etc/vega
# Keep only the trusted templates and scripts for adding optional components.
kit=/opt/vega/modules
install -d -m 0755 "$kit"/{packaging/{systemd,wireplumber,avahi},dist,scripts}
install -m 0644 "$ROOT"/packaging/{install-modules,module-setup,add-module}.sh "$kit/packaging/"
install -m 0644 "$ROOT"/packaging/systemd/{vega-bt-agent.service,vega-smb-mount.service,vega-smb-mount.path} "$kit/packaging/systemd/"
install -m 0644 "$ROOT/packaging/wireplumber/99-vega.conf" "$kit/packaging/wireplumber/"
install -m 0644 "$ROOT/packaging/avahi/vega.service" "$kit/packaging/avahi/"
install -m 0644 "$ROOT/scripts/vega-mdns" "$kit/scripts/"
if [[ -f $ldac_bundle ]]; then install -m 0644 "$ldac_bundle" "$kit/dist/"; fi
install -m 0644 "$ROOT/packaging/systemd/vega-add-module.service" /etc/systemd/system/
sed -i "s/VEGA_PORT=8080/VEGA_PORT=$PORT/" /etc/systemd/system/vega-add-module.service
if [[ ${VEGA_KEEP_SYSTEM_AIRPLAY:-0} == 1 ]]; then
  touch /etc/vega/keep-system-airplay
elif [[ -f /etc/vega/keep-system-airplay ]]; then
  mv -f /etc/vega/keep-system-airplay /etc/vega/keep-system-airplay.disabled
fi
install -m 0644 "$ROOT/packaging/control.py" /opt/vega/control.py
install -D -m 0644 "$ROOT/packaging/ota.py" /usr/local/lib/vega-ota.py
install -m 0644 "$ROOT"/packaging/systemd/vega-ota{,-recover}.service /etc/systemd/system/
sed -i "s/VEGA_PORT=8080/VEGA_PORT=$PORT/" /etc/systemd/system/vega-ota.service
sed -i "s/@VEGA_UID@/$(id -u vega)/" /etc/systemd/system/vega-ota-recover.service
if [[ -f $ROOT/packaging/vega-update.pub ]]; then
  install -m 0644 "$ROOT/packaging/vega-update.pub" /etc/vega/ota.pub
fi
install -m 0644 "$ROOT/packaging/systemd/vega-control.socket" "$ROOT/packaging/systemd/vega-control@.service" /etc/systemd/system/
if [[ ! -e /etc/vega/disabled.conf ]]; then
  printf 'VEGA_DISABLED=\n' > /etc/vega/disabled.conf
  chmod 0644 /etc/vega/disabled.conf
fi
ldac_previous=0
if grep -qsE ',ldac(,|$)' "$module_file"; then ldac_previous=1; fi
if has_module ldac && ! bash "$ROOT/scripts/vega-ldac" --compatible; then
  warn "Пропускаем локальный LDAC. Версия PipeWire или архитектура не подходит. См. packaging/ldac/README.md"
  modules=${modules/,ldac/}
  ldac_previous=0
fi
module_tmp=$(mktemp /etc/vega/modules.conf.XXXXXX)
printf 'VEGA_MODULES=%s\n' "$modules" > "$module_tmp"
chmod 0644 "$module_tmp"
mv -fT -- "$module_tmp" "$module_file"

# Only stop Vega-owned units. BlueZ and Avahi may have other consumers.
disable_vega_unit() {
  local unit=$1
  [[ -f /etc/systemd/system/$unit ]] || return 0
  if (( OFFLINE )); then
    systemctl --root=/ disable "$unit"
  else
    step "Отключение $unit" systemctl disable --now "$unit"
  fi
}
if ! has_module bluetooth; then disable_vega_unit vega-bt-agent.service; fi
if ! has_module smb; then
  disable_vega_unit vega-smb-mount.path
  disable_vega_unit vega-smb-mount.service
  if (( ! OFFLINE )) && mountpoint -q /mnt/vega-smb; then
    warn "Существующее подключение /mnt/vega-smb сохранено до перезагрузки. Vega его не использует."
  fi
fi
install -m 0644 "$ROOT/packaging/systemd/vega-update.service" /etc/systemd/user/vega-update.service
install -m 0644 "$ROOT/packaging/systemd/vega.service" /etc/systemd/user/vega.service
for unit in "${vega_units[@]}"; do
  install -m 0644 "$ROOT/packaging/systemd/$unit" "/etc/systemd/system/$unit"
done
# Keep the Bluetooth monitor off in Vega's session even if BlueZ is preinstalled.
bt_profile=/var/lib/vega/.config/wireplumber/wireplumber.conf.d/zz-vega-no-bt.conf
if has_module bluetooth; then
  install -m 0644 "$ROOT/packaging/wireplumber/99-vega.conf" /etc/wireplumber/wireplumber.conf.d/99-vega.conf
  if [[ -f $bt_profile ]]; then runuser -u vega -- unlink "$bt_profile"; fi
else
  runuser -u vega -- mkdir -p "${bt_profile%/*}"
  printf '%s\n' 'wireplumber.profiles = { main = { monitor.bluez = disabled } }' |
    runuser -u vega -- tee "$bt_profile" >/dev/null
  if [[ -f /etc/wireplumber/wireplumber.conf.d/99-vega.conf ]]; then
    mv --backup=numbered /etc/wireplumber/wireplumber.conf.d/99-vega.conf /etc/wireplumber/wireplumber.conf.d/99-vega.conf.disabled
  fi
fi
install -m 0755 "$ROOT/scripts/vega-soak" /usr/local/bin/vega-soak
install -m 0755 "$ROOT/scripts/vega-usb" /usr/local/bin/vega-usb
install -m 0755 "$ROOT/scripts/vega-oled" /usr/local/bin/vega-oled
install -m 0755 "$ROOT/scripts/vega-status" /usr/local/bin/vega-status
install -m 0755 "$ROOT/scripts/vega-restart" /usr/local/bin/vega-restart
install -m 0755 "$ROOT/scripts/vega-logs" /usr/local/bin/vega-logs
install -m 0755 "$ROOT/scripts/vega-ldac" /usr/local/bin/vega-ldac

if has_module ldac; then
  setup_ldac
elif (( ldac_previous )) && [[ -L /etc/systemd/user-generators/vega-ldac-generator ]]; then
  step "Отключение локального декодера LDAC" /usr/local/bin/vega-ldac disable
fi

# Keep all Vega units and the optional Avahi advertisement on the same port.
sed -i "s/VEGA_PORT=8080/VEGA_PORT=$PORT/" /etc/systemd/user/vega.service /etc/systemd/user/vega-update.service \
  /etc/systemd/user/vega-panel.service /etc/systemd/user/vega-mqtt.service
if has_module mdns; then
  setup_mdns
elif [[ -f /etc/avahi/services/vega.service ]]; then
  mv --backup=numbered /etc/avahi/services/vega.service /etc/avahi/services/vega.service.disabled
fi

if has_module bluetooth; then
  setup_bluez
fi

python3 -IB /opt/vega/control.py reconcile
log "Настраиваем доступ к звуку для пользователя vega"
audio_generator=/etc/systemd/user-generators/vega-user-audio-generator
if [[ ${VEGA_KEEP_USER_AUDIO:-0} != 1 ]]; then
  detail "Устанавливаем правило против захвата ЦАП другими пользовательскими сессиями"
  install -D -m 0755 "$ROOT/packaging/systemd/vega-user-audio-generator" "$audio_generator"
  if [[ $OFFLINE -eq 0 ]]; then
    step "Остановка конкурирующих аудиослужб в активных сессиях" "$audio_generator" --reload-and-stop
  fi
else
  detail "Оставляем аудиослужбы других пользователей по VEGA_KEEP_USER_AUDIO=1"
fi
if [[ ${VEGA_KEEP_USER_AUDIO:-0} == 1 && -f "$audio_generator" ]]; then
  if [[ $OFFLINE -eq 0 ]]; then
    "$audio_generator" --remove
  else
    rm -f -- "$audio_generator"
  fi
fi

if [[ $OFFLINE -eq 0 ]]; then
  log "Запускаем системные службы"
  step "Перечитывание конфигурации systemd" systemctl daemon-reload
  step "Восстановление Vega после прерванного обновления" systemctl enable vega-ota-recover.service
  step "Локальное управление модулями" systemctl enable --now vega-control.socket
  step "Проверка RTKit через системную шину D-Bus" runuser -u vega -- \
    busctl --system --timeout=8s get-property org.freedesktop.RealtimeKit1 \
    /org/freedesktop/RealtimeKit1 org.freedesktop.RealtimeKit1 MaxRealtimePriority ||
    warn "RTKit недоступен. Проверьте пакет rtkit и журнал rtkit-daemon.service."
  if has_module bluetooth; then
    if command -v rfkill >/dev/null 2>&1; then rfkill unblock bluetooth 2>/dev/null || true; fi
    step "Автозапуск Bluetooth (bluetooth.service)" systemctl enable bluetooth.service
    step "Перезапуск Bluetooth (bluetooth.service)" systemctl restart bluetooth.service
    step "Запуск агента сопряжения (vega-bt-agent.service)" systemctl enable --now vega-bt-agent.service
  fi
  if has_module smb; then
    step "Автозапуск обработчика SMB (vega-smb-mount.service и .path)" systemctl enable vega-smb-mount.service vega-smb-mount.path
    step "Наблюдение за запросами SMB (vega-smb-mount.path)" systemctl restart vega-smb-mount.path
  fi
  if has_module mdns || has_module airplay; then
    step "Запуск Avahi для сетевого поиска" systemctl enable --now avahi-daemon.service
  fi

  log "Запускаем пользовательскую сессию vega без графического входа"
  UID_VEGA=$(id -u vega)
  step "Работа после выхода из SSH (loginctl enable-linger vega)" quiet loginctl enable-linger vega || true
  step "Запуск user@$UID_VEGA.service" quiet systemctl start "user@$UID_VEGA.service" || true
  wait_for_bus() {
    local attempt
    for ((attempt=1; attempt<=100; attempt++)); do
      [[ -S "/run/user/$UID_VEGA/bus" ]] && return 0
      sleep 0.2
    done
    [[ -S "/run/user/$UID_VEGA/bus" ]]
  }
  health_url="http://127.0.0.1:$PORT/api/health"
  wait_for_http() {
    local attempt
    for ((attempt=1; attempt<=40; attempt++)); do
      quiet curl -fsS --max-time 2 "$health_url" && return 0
      sleep 0.5
    done
    return 1
  }
  if ! step "Ожидание D-Bus в /run/user/$UID_VEGA/bus" wait_for_bus; then
    warn "User manager vega не запустился. Проверьте loginctl enable-linger vega."
  else
    log "Запускаем PipeWire и WirePlumber"
    step "Перечитывание служб пользователя vega" run_vega systemctl --user daemon-reload
    step "Автозапуск PipeWire, pipewire-pulse и WirePlumber" run_vega systemctl --user enable pipewire.socket pipewire-pulse.socket wireplumber.service
    step "Перезапуск сокетов pipewire.socket и pipewire-pulse.socket" run_vega systemctl --user restart pipewire.socket pipewire-pulse.socket
    step "Перезапуск wireplumber.service" quiet run_vega systemctl --user restart wireplumber.service ||
      step "Повторный запуск wireplumber.service" run_vega systemctl --user start wireplumber.service

    log "Запускаем Vega"
    step "Автозапуск vega.service" run_vega systemctl --user enable vega.service
    step "Перезапуск vega.service" run_vega systemctl --user restart vega.service
    step "Ожидание ответа $health_url" wait_for_http ||
      warn "Проверим веб-интерфейс ещё раз после запуска служб"
  fi

  if has_module bluetooth; then
    # Set the adapter alias once the daemon is up; failure is not fatal (no
    # adapter yet, rfkill, or a freshly flashed image without a BT device).
    log "Настраиваем Bluetooth-адаптер"
    sleep 1
    step "Включение адаптера" quiet bluetoothctl power on || warn "Адаптер недоступен, продолжаем установку"
    step "Назначение имени приёмника" quiet bluetoothctl system-alias "$BT_NAME" || true
    step "Закрытие окна сопряжения" quiet bluetoothctl pairable off || true
    step "Отключение видимости до нового сопряжения" quiet bluetoothctl discoverable off || true
  fi
  if ! step "Итоговая проверка $health_url" quiet curl -fsS --max-time 5 "$health_url"; then
    warn "Веб-интерфейс не поднялся. Диагностика: journalctl _SYSTEMD_USER_UNIT=vega.service -n 100"
    exit 1
  fi
else
  log "Включаем автозапуск Vega, PipeWire и выбранных модулей в образе"
  systemctl --root=/ enable vega-control.socket vega-ota-recover.service
  # Offline image build: enable units without a running systemd, create the
  # linger marker and user-level wants symlinks for the first boot.
  if (( ${#vega_units[@]} )); then
    SYSTEMD_OFFLINE=1 systemctl enable "${vega_units[@]}" || warn "Проверяем ссылки автозапуска Vega вручную"
  fi
  install -d -m 0755 /etc/systemd/system/multi-user.target.wants
  for unit in "${vega_units[@]}"; do
    if [[ ! -e "/etc/systemd/system/multi-user.target.wants/$unit" ]]; then
      ln -sf "/etc/systemd/system/$unit" "/etc/systemd/system/multi-user.target.wants/$unit"
    fi
  done
  if (( ${#system_units[@]} )); then
    SYSTEMD_OFFLINE=1 systemctl enable "${system_units[@]}" || warn "Проверяем ссылки автозапуска служб вручную"
  fi
  for unit in "${system_units[@]}"; do
    if [[ ! -e "/etc/systemd/system/multi-user.target.wants/$unit" ]]; then
      for dir in /usr/lib/systemd/system /lib/systemd/system; do
        if [[ -f "$dir/$unit" ]]; then
          ln -sf "$dir/$unit" "/etc/systemd/system/multi-user.target.wants/$unit"
          break
        fi
      done
    fi
  done
  install -d -m 0755 /var/lib/systemd/linger
  touch /var/lib/systemd/linger/vega
  install -d -o vega -g vega -m 0700 \
    /var/lib/vega/.config/systemd/user/default.target.wants \
    /var/lib/vega/.config/systemd/user/sockets.target.wants
  ln -sf /etc/systemd/user/vega.service /var/lib/vega/.config/systemd/user/default.target.wants/vega.service
  ln -sf /usr/lib/systemd/user/wireplumber.service /var/lib/vega/.config/systemd/user/default.target.wants/wireplumber.service
  ln -sf /usr/lib/systemd/user/pipewire.socket /var/lib/vega/.config/systemd/user/sockets.target.wants/pipewire.socket
  ln -sf /usr/lib/systemd/user/pipewire-pulse.socket /var/lib/vega/.config/systemd/user/sockets.target.wants/pipewire-pulse.socket
  chown -R vega:vega /var/lib/vega/.config
fi

if has_module smb; then
  detail "Готовим каталог запросов SMB /run/vega-smb"
  install -d -o vega -g vega -m 0755 /run/vega-smb
fi
detail "Состав установки сохранён в $module_file"
if has_module oled; then detail "Проверка шины дисплея — sudo vega-oled status"; fi
if has_module panel || has_module mqtt; then detail "Настройка панели и MQTT описана в INTEGRATIONS.md"; fi

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  detail "UFW активен, разрешаем TCP-порт $PORT"
  ufw allow "$PORT/tcp" >/dev/null 2>&1 || true
fi

if (( OFFLINE )); then
  log "Подготовка образа завершена. Проверьте службы после загрузки платы."
  exit 0
fi
IP=$(hostname -I 2>/dev/null | awk '{for(i=1;i<=NF;i++) if ($i ~ /^[0-9.]+$/) {print $i; exit}}') || IP=""
HOST=$(hostname -s 2>/dev/null || hostname)
log "Готово. Vega ${version:-} отвечает на порту $PORT"
if [[ -n "$IP" ]]; then
  printf 'Адрес для браузера и Android: %shttp://%s:%s%s\n' "$success" "$IP" "$PORT" "$reset"
else
  warn "IPv4 платы не найден. Проверьте подключение к сети."
fi
if has_module mdns; then
  printf 'mDNS:          %shttp://%s.local:%s%s\n' "$success" "$HOST" "$PORT" "$reset"
fi
printf 'Диагностика:   sudo vega-status\n'
printf 'Первый вход: задайте пароль в браузере.\n'
