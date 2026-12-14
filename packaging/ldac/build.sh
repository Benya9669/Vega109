#!/usr/bin/env bash
# Build a single LDAC encoder/decoder SPA plugin from local source trees.
set -euo pipefail

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

if [[ $# -ne 3 ]]; then
  fail "Использование: bash $0 ИСХОДНИКИ_PIPEWIRE_1.6 ИСХОДНИКИ_OPEN_VELA_LDAC КАТАЛОГ_РЕЗУЛЬТАТА"
fi

compiler=${CC:-cc}
for tool in "$compiler" awk grep install mktemp readelf sed; do
  command -v "$tool" >/dev/null || fail "Требуется $tool"
done

pipewire=$(cd -- "$1" && pwd -P)
ldac=$(cd -- "$2" && pwd -P)
bluez="$pipewire/spa/plugins/bluez5"
plugin=libspa-codec-bluez5-ldac.so
ldac_commit=5b4bf66096ba0d69615efb2422ba3d023c34c2fd

version=$(sed -n "1,10s/^[[:space:]]*version[[:space:]]*:[[:space:]]*'\([^']*\)'.*/\1/p" "$pipewire/meson.build")
[[ $version =~ ^1\.6\.[0-9]+$ ]] || fail "Требуются исходники релиза PipeWire 1.6.x"
grep -Fq -- '-DENABLE_LDAC_DEC' "$bluez/meson.build" || fail "В исходниках PipeWire отсутствует сборка декодера LDAC"

if [[ -e "$ldac/.git" ]]; then
  command -v git >/dev/null || fail "Требуется git для проверки исходников LDAC"
  [[ $(git -C "$ldac" rev-parse HEAD) == "$ldac_commit" ]] || fail "Требуется ревизия LDAC $ldac_commit"
  git -C "$ldac" diff --quiet HEAD -- || fail "В исходниках LDAC есть локальные изменения"
fi
ldac_version=$(awk '/^#define LDACBT_LIB_VER_/ {v = v sep ($3+0); sep = "."} END {print v}' "$ldac/src/ldacBT_api.c")
[[ $ldac_version == 2.0.72 ]] || fail "Требуется open-vela LDAC 2.0.72"

[[ ! -e "$3" && ! -L "$3" ]] || fail "Каталог результата уже существует: $3"
work=$(mktemp -d)
cleanup() {
  rm -f -- "$work/ldacBT_abr.h" "$work/ldacBT_abr.c" "$work/exports.map" "$work/$plugin"
  rmdir -- "$work"
}
trap cleanup EXIT

# PipeWire uses the upstream no-argument ABR interface. In this build ABR
# links to the same LDAC implementation as the encoder and decoder.
for file in inc/ldacBT_abr.h src/ldacBT_abr.c; do
  sed 's/ldac_ABR_get_handle(const char \*libpath)/ldac_ABR_get_handle(void)/' \
    "$ldac/abr/$file" > "$work/${file##*/}"
done
cat > "$work/exports.map" <<'EOF'
{
  global: spa_handle_factory_enum; spa_log_topic_enum;
  local: *;
};
EOF

# The PipeWire 1.6 meson target compiles these two BlueZ codec files with
# CODEC_PLUGIN, ENABLE_LDAC_ABR and ENABLE_LDAC_DEC. Link the unified LDAC
# sources into that target so symbols cannot bind to a different encoder.
"$compiler" -std=gnu11 -O2 -fPIC -shared \
  -D_REENTRANT -DCODEC_PLUGIN -DENABLE_LDAC_ABR -DENABLE_LDAC_DEC \
  -I"$pipewire/spa/include" -I"$pipewire/spa/include-private" \
  -I"$ldac/inc" -I"$work" \
  "$bluez/a2dp-codec-ldac.c" "$bluez/media-codecs.c" \
  "$ldac/src/ldacBT.c" "$ldac/src/ldaclib.c" "$work/ldacBT_abr.c" \
  -Wl,--version-script,"$work/exports.map" -Wl,-soname,"$plugin" \
  -Wl,-z,defs,-z,relro,-z,now -lm -o "$work/$plugin"

symbols=$(LC_ALL=C readelf --wide --syms "$work/$plugin")
for symbol in spa_handle_factory_enum ldacBT_encode ldacBT_decode ldac_ABR_get_handle; do
  awk -v symbol="$symbol" '$7 != "UND" && $8 == symbol {found = 1} END {exit !found}' <<< "$symbols" ||
    fail "В плагине отсутствует $symbol"
done

mkdir -- "$3"
install -m 0644 -- "$work/$plugin" "$3/$plugin"
install -m 0644 -- "$pipewire/COPYING" "$3/LICENSE.pipewire"
install -m 0644 -- "$ldac/LICENSE" "$3/LICENSE.ldac"
install -m 0644 -- "$ldac/NOTICE" "$3/NOTICE.ldac"
printf '%s\n' "$version" > "$3/pipewire-version"
printf 'Плагин LDAC RX/TX для PipeWire %s: %s/%s\n' "$version" "$3" "$plugin"
