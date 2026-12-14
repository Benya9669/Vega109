# Sourced by install.sh before any system changes. Never source the saved list.
module_ids=(bluetooth smb mdns airplay dlna oled panel mqtt ldac)
module_labels=(
  'Bluetooth    A2DP, AVRCP и обложки'
  'SMB          NAS только для чтения'
  'mDNS         Поиск Vega с телефона'
  'AirPlay      Shairport Sync'
  'DLNA         GMediaRender'
  'OLED         SSD1306 по I²C'
  'Панель       GPIO, ИК и TFT'
  'MQTT         Home Assistant'
  'LDAC         Декодер для Bluetooth'
)
module_notes=(
  'BlueZ и WirePlumber. Вход с телефона или ПК.'
  'Сетевые папки Windows и NAS через CIFS.'
  'Без поиска введите IP платы вручную.'
  'Vega управляет приёмником. Нужен Avahi.'
  'Vega управляет приёмником и GStreamer.'
  'Шину и адрес задайте позже через vega-oled.'
  'Нужны настройка линий и ключ пульта.'
  'Нужны адрес брокера и ключ пульта.'
  'ARM64 · PipeWire 1.6.9. Включает Bluetooth.'
)
default_modules=core,bluetooth,smb,mdns,oled
module_file=/etc/vega/modules.conf

has_module() { [[ ,$modules, == *",$1,"* ]]; }

normalize_modules() {
  local item
  local -a requested
  case $1 in
    default) modules=$default_modules; return ;;
    all) local IFS=,; modules="core,${module_ids[*]}"; return ;;
  esac
  [[ $1 =~ ^[a-z]+(,[a-z]+)*$ ]] || return 2
  if [[ ,$1, == *,ldac,* ]]; then set -- "bluetooth,$1"; fi
  IFS=, read -ra requested <<< "$1"
  for item in "${requested[@]}"; do
    [[ $item == core || " ${module_ids[*]} " == *" $item "* ]] || return 2
  done
  modules=core
  for item in "${module_ids[@]}"; do
    if [[ ,$1, == *",$item,"* ]]; then modules+=",$item"; fi
  done
}

read_modules() {
  local saved
  if [[ -n $module_request ]]; then
    normalize_modules "$module_request" || { warn "Некорректный список модулей. См. --help"; return 2; }
  elif [[ -e $module_file ]]; then
    saved=$(<"$module_file")
    if [[ $saved != VEGA_MODULES=core* ]] || ! normalize_modules "${saved#VEGA_MODULES=}"; then
      warn "Проверьте $module_file или укажите --modules=default"
      return 2
    fi
  else
    modules=$default_modules
    # Carry over manually configured extensions from installations before the menu.
    if [[ -f /etc/systemd/user/vega.service ]]; then
      if command -v shairport-sync >/dev/null; then modules+=,airplay; fi
      if command -v gmediarender >/dev/null; then modules+=,dlna; fi
      if [[ -f /etc/vega/panel.conf ]]; then modules+=,panel; fi
      if [[ -f /etc/vega/mqtt.conf ]]; then modules+=,mqtt; fi
    fi
    normalize_modules "$modules"
  fi
}

plan_modules() {
  packages=(python3 python3-cryptography python3-requests python3-socks python3-typing-extensions python3-aiohttp python3-mutagen python3-pil mpv ffmpeg
    pipewire pipewire-pulse wireplumber rtkit tap-plugins pulseaudio-utils alsa-utils
    ca-certificates curl openssl iproute2 dbus-user-session)
  commands=(python3 mpv ffmpeg pactl wpctl pw-dump openssl curl)
  imports=(aiohttp mutagen PIL)
  optional_dependencies
}

optional_dependencies() {
  vega_units=()
  system_units=()
  if has_module bluetooth; then
    packages+=(python3-dbus libspa-0.2-bluetooth bluez bluez-tools bluez-obexd)
    commands+=(bluetoothctl bt-agent)
    imports+=(dbus)
    vega_units+=(vega-bt-agent.service)
    system_units+=(bluetooth.service)
  fi
  if has_module ldac; then
    packages+=(binutils)
    commands+=(readelf)
  fi
  if has_module smb; then
    packages+=(cifs-utils)
    commands+=(mount.cifs)
    vega_units+=(vega-smb-mount.service vega-smb-mount.path)
  fi
  if has_module mdns || has_module airplay; then
    packages+=(avahi-daemon)
    commands+=(avahi-daemon)
    system_units+=(avahi-daemon.service)
  fi
  if has_module airplay; then
    packages+=(shairport-sync)
    commands+=(shairport-sync)
  fi
  if has_module dlna; then
    packages+=(gmediarender gstreamer1.0-pulseaudio gstreamer1.0-plugins-good gstreamer1.0-libav)
    commands+=(gmediarender)
  fi
  if has_module oled || has_module panel; then
    packages+=(acl)
    commands+=(setfacl)
  fi
  if has_module panel; then
    packages+=(python3-libgpiod gpiod python3-evdev)
    imports+=(gpiod evdev)
  fi
  if has_module mqtt; then
    packages+=(python3-paho-mqtt)
    imports+=(paho.mqtt.client)
  fi
}

module_menu() {
  local current=0 confirm=0 key seq i id mark count=${#module_ids[@]} initial=$modules
  local accent='' dim='' focus='' normal='' rows cols
  if [[ -z ${NO_COLOR:-} ]]; then
    accent=$'\033[1;96m'; dim=$'\033[37m'; focus=$'\033[30;106m'; normal=$'\033[0m'
  fi
  # Restore the previous screen on cancel, error and keyboard interrupt.
  trap 'printf "\033[0m\033[?25h\033[?1049l"' EXIT
  trap 'exit 130' INT TERM HUP
  printf '\033[?1049h\033[?25l'
  while :; do
    read -r rows cols < <(stty size) || return 1
    if (( rows == 0 && cols == 0 )); then rows=24; cols=80; fi
    printf '\033[H\033[2J'
    if (( rows < 21 || cols < 54 )); then
      printf 'Нужно 54×21. Увеличьте окно. Q — выход.\n'
    else
      printf '  %sВЕГА 109%s    /    %s    /    TCP %s\n' "$accent" "$normal" "$version" "$PORT"
      printf '  %sПлеер + Web UI + PipeWire + USB-ЦАП + EQ%s\n\n' "$dim" "$normal"
      if (( confirm )); then
        printf '  %sПроверка выбора%s\n' "$accent" "$normal"
      else
        printf '  %sДополнительные модули%s\n' "$accent" "$normal"
      fi
      for i in "${!module_ids[@]}"; do
        mark=' '
        if has_module "${module_ids[i]}"; then mark=x; fi
        if (( !confirm && current == i )); then
          printf ' %s> %d  [%s]  %s %s\n' "$focus" "$((i+1))" "$mark" "${module_labels[i]}" "$normal"
        else
          printf '   %d  [%s]  %s\n' "$((i+1))" "$mark" "${module_labels[i]}"
        fi
      done
      if (( confirm )); then
        if (( CHECK )); then
          printf '\n  Только проверка. Изменений не будет.\n\n\n'
          printf '  %sEnter — проверить%s    Esc — назад\n' "$accent" "$normal"
        else
          printf '\n  Звук прервётся. Очередь останется.\n'
          printf '  Выбранные входы перейдут под управление Vega.\n'
          printf '  Снятые модули отключатся без удаления пакетов.\n'
          if [[ ${VEGA_KEEP_USER_AUDIO:-0} != 1 ]]; then
            printf '  Звук других пользователей будет отключён.\n'
          fi
          printf '  %sEnter — установить%s    Esc — назад\n' "$accent" "$normal"
        fi
      else
        printf '\n  %s%s%s\n\n' "$accent" "${module_notes[current]}" "$normal"
        printf '  ↑ ↓  Выбор    Пробел / 1–9  Переключить\n'
        printf '  0  Только плеер   D  Стандарт   R  Как было\n'
        printf '  Enter  Далее      Q / Esc  Отмена\n'
      fi
    fi
    IFS= read -rsn1 key || exit 130
    if [[ $key == $'\033' ]] && IFS= read -rsn1 -t 0.15 seq; then
      if [[ $seq == '[' || $seq == O ]]; then
        IFS= read -rsn1 -t 0.15 seq || continue
        case $seq in A) key=k ;; B) key=j ;; *) continue ;; esac
      fi
    fi
    case $key in q|Q) exit 130 ;; esac
    if (( rows < 21 || cols < 54 )); then continue; fi
    if (( confirm )); then
      case $key in '') break ;; $'\033'|b|B) confirm=0 ;; esac
      continue
    fi
    case $key in
      k|K) current=$(((current+count-1)%count)) ;;
      j|J) current=$(((current+1)%count)) ;;
      ' '|[1-9])
        if [[ $key != ' ' ]]; then current=$((key-1)); fi
        id=${module_ids[current]}
        if has_module "$id"; then
          modules=${modules/,$id/}
          if [[ $id == bluetooth ]]; then modules=${modules/,ldac/}; fi
        else
          modules+=",$id"
          normalize_modules "$modules"
        fi ;;
      0) modules=core ;;
      d|D) modules=$default_modules ;;
      r|R) modules=$initial ;;
      '') confirm=1 ;;
      $'\033') exit 130 ;;
    esac
  done
  printf '\033[0m\033[?25h\033[?1049l'
  trap - EXIT INT TERM HUP
  normalize_modules "$modules"
}
