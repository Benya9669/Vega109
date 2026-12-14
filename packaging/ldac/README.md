# Приём LDAC на Vega

Для приёма LDAC нужны PipeWire 1.6.x и плагин с декодером. Собирайте плагин
на ARM64 из исходников той же версии PipeWire, что установлена на плате.
Скрипт собирает один SPA-плагин с общей реализацией кодера, декодера и ABR
от open-vela. Библиотеки LDAC из системы в плагин не подгружаются.

Для PipeWire **1.6.9** готовый архив ARM64 лежит в
[`dist/vega-ldac-pipewire-1.6.9-arm64.tgz`](../../dist/vega-ldac-pipewire-1.6.9-arm64.tgz).
Распакуйте его и передайте полученный каталог в `vega-ldac enable`.
Для других версий 1.6.x соберите плагин по инструкции ниже.

## Версия PipeWire

На плате проверьте `pipewire --version`. Если установлена ветка 1.4.x, сначала
обновите согласованный набор пакетов из `trixie-backports` в отдельное окно
обслуживания. Для настроенного репозитория Debian 13 проверьте план APT.

```bash
apt-get --simulate install -t trixie-backports \
  pipewire pipewire-pulse wireplumber libspa-0.2-bluetooth
```

Проверьте версии и список удаляемых пакетов в выводе перед установкой. Для
согласованного набора выполните ту же команду с `sudo` и без `--simulate`.
Повторно проверьте версию PipeWire. Используйте её для сборки и пересобирайте
плагин после обновления PipeWire. [Пакеты Debian для ARM64](https://packages.debian.org/trixie-backports/arm64/pipewire)

## Сборка

На ARM64 с той же версией Debian, что на плате, нужны `build-essential`,
`binutils` и `libbluetooth-dev`. Для примера используем PipeWire **1.6.9** и
open-vela LDAC **2.0.72** (`5b4bf66096ba0d69615efb2422ba3d023c34c2fd`).
Загрузите и распакуйте исходники в рабочую папку. Для иной версии PipeWire
используйте соответствующий релиз и его контрольную сумму.

```bash
curl -fL https://codeload.github.com/PipeWire/pipewire/tar.gz/refs/tags/1.6.9 -o pipewire-1.6.9.tar.gz
curl -fL https://codeload.github.com/open-vela/external_libldac/tar.gz/5b4bf66096ba0d69615efb2422ba3d023c34c2fd -o ldac-2.0.72.tar.gz
sha256sum -c <<'EOF'
dbc3624cf71215c26a22fc98f6f71f7b8599f5f6b415eab4a5c90ca96c170c7c  pipewire-1.6.9.tar.gz
1dcba4070f2dcca4dce70751506f6f623b141b259ca850abb2dd7d0aea1b8305  ldac-2.0.72.tar.gz
EOF
tar -xzf pipewire-1.6.9.tar.gz
tar -xzf ldac-2.0.72.tar.gz
bash packaging/ldac/build.sh pipewire-1.6.9 \
  external_libldac-5b4bf66096ba0d69615efb2422ba3d023c34c2fd ./vega-ldac-build
```

`build.sh` читает локальные деревья исходников, проверяет наличие символов
кодера и декодера и создаёт новый каталог `vega-ldac-build`. В нём находятся
`libspa-codec-bluez5-ldac.so`, `pipewire-version` и файлы лицензий. Можно
передать исходники локально и собрать без сети. Сборка не требует root и не
меняет установленный PipeWire. [Исходники плагина PipeWire](https://github.com/PipeWire/pipewire/blob/1.6.9/spa/plugins/bluez5/meson.build#L124-L139) · [Исходники LDAC](https://github.com/open-vela/external_libldac) · [Совместная сборка кодера и декодера](https://github.com/NixOS/nixpkgs/issues/511056)

## Включение и проверка

Обновите Vega штатным установщиком и передайте на плату каталог результата.
Для проверки архитектуры и символов плагина плате нужен `readelf` из пакета
`binutils`, даже если сборка выполнялась на другом компьютере.

Включите плагин и проверьте состояние.

```bash
sudo vega-ldac enable ./vega-ldac-build
vega-ldac status
```

После включения переподключите телефон и запустите музыку. Веб-пульт и Android
показывают кодек, который PipeWire видит у работающего входного потока. Для
подтверждения приёма нужен индикатор **LDAC** во время фактического
воспроизведения звука через USB-ЦАП. Выбор зависит от телефона. Профиль A2DP
оставляет возможность согласовать SBC, SBC-XQ, AAC, aptX или aptX HD, если
они доступны обеим сторонам.

Команда отключения убирает плагин из сессии Vega.

```bash
sudo vega-ldac disable
```
