# AGENTS.md

Vega — headless-проигрыватель для Orange Pi Zero 2W. Читайте `DESIGN.md` перед
изменением аудио- или source-логики.

## Команды

```bash
# тесты (нужен aiohttp; на Debian это python3-aiohttp)
python3 -m pytest        # 47 тестов
cd android && ./build.sh  # нужен Android SDK, собирает dist/vega-109-android.apk

# быстрые проверки
python3 -m compileall -q backend
node --check frontend/app.js

# установка/обновление на плате
sudo ./install.sh
sudo vega-status
sudo vega-logs
```

## Карта

- `backend/vega/devices.py` — `pw-dump` → `UsbDac`, стабильный UID, выбор.
- `backend/vega/audio.py` — PipeWire/pactl/wpctl, silent sink, LADSPA EQ sink,
  формат/частота ЦАПа, громкость, тест.
- `backend/vega/smb.py` + `smb_proto.py` + `smb_mount.py` — SMB-библиотека,
  диалекты/опции и root mount helper.
- `backend/vega/mpv.py` + `player.py` — IPC mpv, очередь, позиция, ReplayGain.
- `backend/vega/nextcloud.py` — Subsonic, auth, потоки, обложки, HMAC-токены.
- `backend/vega/bluetooth.py` — BlueZ D-Bus, bt-agent, AVRCP.
- `backend/vega/sources.py` — чистый арбитраж источников.
- `backend/vega/app.py` — соединение сервисов, API-операции, snapshots.
- `backend/vega/web.py` — aiohttp routes, SSE, auth middleware, прокси.
- `frontend/` — статический UI, без сборщика и CDN.
- `android/` — нативный Android-пульт и build.sh.
- `packaging/` — systemd user unit, bt-agent, WirePlumber, Avahi, Armbian hook.

## Инварианты

1. **Один обработчик Bluetooth-аудио.** Только BlueZ + WirePlumber. Не добавлять
   BlueALSA/PulseAudio-модули; установщик маскирует `bluealsa`.
2. **Один физический выход.** И Nextcloud, и Bluetooth идут на выбранный USB DAC
   (или `vega_silent` при его отсутствии). Не создавать отдельный output для
   телефона.
3. **Стабильная идентичность ЦАП.** Не использовать `card N`, `node.id` или
   `node.name` как личность. Только UID из serial/пути/интерфейса. При смене
   node id тот же UID должен переиспользоваться.
4. **Секреты только на сервере.** API-ключ Nextcloud не отдавать в JSON,
   URL обложек/потоков, логи, diagnostics, тесты. Для браузера — прокси
   `/api/cover`; для mpv — loopback HMAC-token.
5. **Явное действие пользователя важнее автоматики.** Любые изменения арбитража
   должны сохранять это и не приводить к ping-pong источников.
6. **Не трогать `/var/lib/vega` при установке.** Обновление сохраняет state,
   queue, auth, предпочтения. Схемы state менять через обратно совместимый
   `deep_merge`.
7. **Headless.** Сервисы работают в lingering user session без графического
   логина; не добавлять зависимость от X/Wayland/активного seat.
8. **UI без внешних ресурсов.** Никаких CDN, внешних шрифтов и inline JS.
   Динамические данные экранировать (`esc`) или строить через DOM.
9. **Очередь отдельно от state.** Большие очереди не должны писаться в
   `state.json` каждые 3 секунды.
10. **Не логировать query string.** aiohttp access log выключен; ошибки проходят
    через `redact()`.
11. **Эквалайзер — системный, не mpv.** Он живёт в `module-ladspa-sink` поверх
    физического DAC и обслуживает оба источника. Не переносить EQ в mpv.
12. **Формат ЦАПа — device.props + clock.force-rate.** После изменения проверять
    фактический режим через `pw-dump`; неподдерживаемый режим откатывать в Auto.
    Не выдавать запрошенный формат за фактический.
13. **Все треки Nextcloud — search3 с пустым запросом**, как в Feishin;
    `getSongList` только фолбэк, не единственный путь.
14. **UI — «Вега-109» 1985.** Серебристая лицевая панель, тёмный корпус, светлые
    мембранные кнопки, хром, орех; без CDN, внешних шрифтов и тяжёлых фреймворков.
15. **SMB монтирует только root-helper.** Web-процесс не должен получать
    mount-привилегии, `sudoers` или setuid. Пароль SMB не попадает в ответы API,
    diagnostics или журналы.
16. **Две библиотеки независимы.** Nextcloud и SMB не должны ломать друг друга;
    очередь хранит `source` трека. Нельзя угадывать источник по ID.
17. **Android — только пульт.** Клиент не декодирует аудио и не хранит
    библиотеку; все данные и playback остаются на плате.
18. **Один `pw-dump` на refresh.** Используйте кэш `PipeWireAudio._graph`; не
    добавляйте отдельные `pw-dump` в callback'ах и циклах. На Zero 2W лишний
    дамп графа — это проценты CPU; новые опросы делайте не чаще 1–2 с и только
    по событию или по таймауту.

## Тесты

Добавляйте тест при изменении:

- парсинга `pw-dump`, UID или выбора DAC → `test_devices.py`;
- правил источников/grace/прерываний → `test_sources.py`;
- Nextcloud URL/auth/парсинга → `test_nextcloud.py`;
- API/CSRF/сессий/sanitize → `test_web.py`;
- очереди/позиции → `test_player.py`.

Физическую приёмку нельзя заменить юнит-тестами: изменения аудио-тракта проверяйте
по сценарию в `README.md`.
