"use strict";

function fileState() {
  return {path:"",data:null,loading:false,error:"",tab:"browse",all:[],offset:0,hasMore:true,allLoading:false};
}

const isFiles = source => ["smb","usb","webdav"].includes(source);
const libraryLabel = source => source === "yandex" ? "Яндекс Музыка" : source === "webdav" ? "WebDAV" : source === "podcast" ? "Подкасты" : source === "usb" ? "USB" : source === "smb" ? "SMB" : "Nextcloud";

const App = {
  snapshot: null,
  queue: null,
  view: "now",
  eventSource: null,
  sseOk: false,
  lastStateAt: 0,
  interacting: false,
  volumeTimer: null,
  searchTimer: null,
  queueFetching: false,
  queueLimit: 300,
  settingsDirty: false,
  settingsSig: "",
  settingsBuilt: false,
  authMode: "login",
  booted: false,
  lib: {
    tab: "tracks",
    source: "nextcloud",
    loaded: { tracks: false, albums: false, artists: false, playlists: false },
    data: { tracks: [], albums: [], artists: [], playlists: [] },
    hasMore: { tracks: true, albums: true, artists: true, playlists: false },
    loading: false,
    query: "",
    search: null,
    searchLoading: false,
    detail: null,
    detailLoading: false,
    activeTracks: [],
    error: { tracks: "", albums: "", artists: "", playlists: "" },
    smb: fileState(),
    usb: fileState(),
    webdav: fileState(),
  },
  smbSettings: null,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function icon(name) {
  return `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

function formatTime(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(value / 3600);
  const m = Math.floor((value % 3600) / 60);
  const s = value % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}

function plural(n, one, few, many) {
  const value = Math.abs(Number(n) || 0) % 100;
  const last = value % 10;
  if (value > 10 && value < 20) return many;
  if (last === 1) return one;
  if (last >= 2 && last <= 4) return few;
  return many;
}

function coverUrl(id, size = 500) {
  return id ? `/api/cover/${encodeURIComponent(id)}?size=${size}` : "";
}

function coverMarkup(id, size = 500, alt = "") {
  const image = id ? `<img class="cover-image" src="${coverUrl(id, size)}" alt="${esc(alt)}" loading="${size >= 700 ? "eager" : "lazy"}">` : "";
  return `${image}<span class="cover-placeholder" aria-hidden="true"></span>`;
}

function sourceLabel(active) {
  if (active === "radio") return "Радио";
  if (active === "airplay") return "AirPlay";
  if (active === "dlna") return "DLNA";
  if (active === "spotify") return "Spotify Connect";
  if (active === "nextcloud") return "Nextcloud";
  if (active === "bluetooth") return "Bluetooth";
  return "Нет источника";
}

function sourceIcon(active) {
  if (active === "radio") return "radio";
  if (["spotify", "airplay", "dlna"].includes(active)) return "inputs";
  if (active === "nextcloud") return "cloud";
  if (active === "bluetooth") return "bt";
  return "speaker";
}

async function api(path, options = {}) {
  const method = options.method || "GET";
  const headers = Object.assign({}, options.headers || {});
  let body = options.body;
  if (body !== undefined && typeof body !== "string") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  if (method !== "GET" && method !== "HEAD") headers["X-Vega-Request"] = "1";
  const response = await fetch(path, {
    method,
    headers,
    body,
    credentials: "same-origin",
    cache: "no-store",
  });
  let data = null;
  const type = response.headers.get("content-type") || "";
  if (type.includes("application/json")) {
    data = await response.json().catch(() => null);
  } else {
    data = await response.text().catch(() => "");
  }
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/api/auth/")) {
      showAuth("login");
    }
    const err = data && data.error ? data.error : {};
    const error = new Error(err.message || `HTTP ${response.status}`);
    error.status = response.status;
    error.hint = err.hint || "";
    error.code = err.code || "";
    throw error;
  }
  return data;
}

function toast(message, kind = "", timeout = 4200) {
  const root = $("#toast-root");
  if (!root) return;
  if(kind==="success") root.querySelector(".toast.success")?.remove();
  const node = document.createElement("div");
  node.className = `toast ${kind}`.trim();
  node.textContent = message;
  root.appendChild(node);
  setTimeout(() => {
    node.style.opacity = "0";
    node.style.transform = "translateY(6px)";
    setTimeout(() => node.remove(), 220);
  }, timeout);
}

function handleError(error) {
  if (!error) return;
  const message = error.hint ? `${error.message}. ${error.hint}` : error.message;
  toast(message, "error", 6000);
}

function rangeStyle(input, percent) {
  input.style.setProperty("--pct", `${Math.max(0, Math.min(100, percent))}%`);
}

// --------------------------------------------------------------- auth

async function initAuth() {
  try {
    const status = await api("/api/auth/status");
    $("#boot-screen").hidden = true;
    if (!status.setup) {
      showAuth("setup");
    } else if (!status.authenticated) {
      showAuth("login");
    } else {
      await startApp();
    }
  } catch (error) {
    $("#boot-screen").hidden = true;
    showAuth("login");
    toast(`Не удалось связаться с Вегой: ${error.message}`, "error", 7000);
  }
}

function showAuth(mode) {
  $("#ambient").close();
  closeLyrics();
  $("#player-details").close();
  App.authMode = mode;
  if (App.eventSource) {
    App.eventSource.close();
    App.eventSource = null;
  }
  $("#app").hidden = true;
  syncMeter();
  $("#auth-screen").hidden = false;
  $("#auth-title").textContent = mode === "setup" ? "Первый запуск" : "Вход";
  $("#auth-subtitle").textContent = mode === "setup"
    ? "Задайте пароль для управления Вегой из домашней сети."
    : "Введите пароль, чтобы управлять проигрывателем.";
  $("#auth-confirm-field").hidden = mode !== "setup";
  $("#auth-confirm").required = mode === "setup";
  $("#auth-submit").textContent = mode === "setup" ? "Настроить Вегу" : "Войти";
  $("#auth-password").autocomplete = mode === "setup" ? "new-password" : "current-password";
  $("#auth-password").value = "";
  $("#auth-confirm").value = "";
  $("#auth-error").hidden = true;
  setTimeout(() => $("#auth-password").focus(), 80);
}

async function submitAuth(event) {
  event.preventDefault();
  const password = $("#auth-password").value;
  const confirm = $("#auth-confirm").value;
  const errorBox = $("#auth-error");
  const button = $("#auth-submit");
  errorBox.hidden = true;
  if (App.authMode === "setup" && password !== confirm) {
    errorBox.textContent = "Пароли не совпадают";
    errorBox.hidden = false;
    return;
  }
  button.disabled = true;
  const oldLabel = button.textContent;
  button.textContent = App.authMode === "setup" ? "Настраиваем…" : "Проверяем…";
  try {
    await api(App.authMode === "setup" ? "/api/auth/setup" : "/api/auth/login", {
      method: "POST",
      body: { password },
    });
    $("#auth-screen").hidden = true;
    await startApp();
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  } finally {
    button.disabled = false;
    button.textContent = oldLabel;
  }
}

// --------------------------------------------------------------- app boot

async function startApp() {
  $("#auth-screen").hidden = true;
  $("#boot-screen").hidden = true;
  $("#app").hidden = false;
  App.booted = true;
  try {
    const [snapshot, queue] = await Promise.all([api("/api/state"), api("/api/queue")]);
    App.lastStateAt = performance.now();
    applyQueue(queue);
    applySnapshot(snapshot);
    connectEvents();
    showView("now", true);
    loadLibraryTab("tracks", true).catch(() => {});
  } catch (error) {
    handleError(error);
  }
  setInterval(tickProgress, 500);
  setInterval(tickPairing, 1000);
}

function connectEvents() {
  if (App.eventSource) App.eventSource.close();
  const source = new EventSource("/api/events");
  App.eventSource = source;
  source.addEventListener("state", (event) => {
    try {
      const snapshot = JSON.parse(event.data);
      applySnapshot(snapshot);
      setSse(true);
    } catch (error) {
      console.error(error);
    }
  });
  source.onerror = () => {
    setSse(false);
    if (App.eventSource && App.eventSource.readyState === EventSource.CLOSED) {
      setTimeout(() => {
        if (App.booted && !$("#app").hidden) connectEvents();
      }, 4000);
    }
  };
  source.onopen = () => setSse(true);
}

function setSse(ok) {
  if (App.sseOk === ok) return;
  App.sseOk = ok;
  for (const dot of [$("#sse-dot"), $("#sse-dot-mobile")]) {
    if (!dot) continue;
    dot.classList.toggle("online", ok);
    dot.classList.toggle("offline", !ok);
  }
}

function moduleEnabled(name, s=App.snapshot) {
  if (name==="bt") name="bluetooth";
  if (name==="cloud") name="nextcloud";
  if (name==="spotify") return !!s?.music?.available?.spotify;
  return s?.modules?.[name] !== false && s?.[name]?.enabled !== false;
}

function applySnapshot(snapshot) {
  if (!snapshot) return;
  const changed=App.snapshot && JSON.stringify(App.snapshot.modules)!==JSON.stringify(snapshot.modules);
  App.snapshot = snapshot;
  for(const name of ["smb","nextcloud"]) $(`[data-lib-source="${name}"]`).hidden=!moduleEnabled(name);
  if (!moduleEnabled(App.lib.source)) setLibrarySource("collection");
  if (changed) {
    for (const id of ["#library-chooser","#music-dialog"]) $(id)?.close();
    App.lib.smb=fileState();
    if (App.lib.source==="collection" && App.view==="library") loadCollection();
    if (App.panel && !moduleEnabled(App.panel)) App.settingsDirty=false;
  }
  const subscriptions=$("#music-dialog[open] [data-air-page=podcasts] .episodes");
  if (subscriptions && subscriptions.revision!==undefined &&
      subscriptions.revision!==snapshot.music?.podcasts && !$("#pod-url")?.value &&
      subscriptions.parentElement.ariaBusy!=="true") {
    podcasts();
  }
  const indexStatus=$("#index-status");
  if (indexStatus) indexStatus.textContent=snapshot.index_status||"";
  App.lastStateAt = performance.now();
  $('[data-lib-source="usb"]').hidden = !moduleEnabled("usb") || !snapshot.usb;
  const dav=snapshot.webdav;
  $('[data-lib-source="webdav"]').hidden=!moduleEnabled("webdav") || !dav?.configured;
  const ymEnabled=moduleEnabled("yandex") && !!snapshot.yandex;
  $("#library-sources [data-action=yandex]").hidden=!ymEnabled;
  if (App.view==="yandex") {
    if (!ymEnabled) showView("library");
    else syncYandex(snapshot.yandex);
  }
  $("#library-sources").classList.toggle("with-dav",!!dav?.configured||ymEnabled);
  if (App.davRevision!==dav?.revision) {
    App.davRevision=dav?.revision;
    App.lib.webdav=fileState();
    if (App.lib.source==="webdav") setLibrarySource(dav?.configured?"webdav":"nextcloud");
    if (App.view==="settings" && App.playbackSettings && !App.settingsDirty) loadSettingsData();
  }
  if (App.usbRevision !== snapshot.usb?.revision) {
    App.usbRevision = snapshot.usb?.revision;
    App.lib.usb = fileState();
    if (App.lib.source === "usb") {
      App.lib.activeTracks = [];
      if (App.view === "library") setLibrarySource("usb");
    } else if (App.lib.source === "collection" && App.view === "library") loadCollection();
  }
  const smbSig = snapshot.smb ? JSON.stringify(snapshot.smb) : "";
  if (smbSig !== App._smbSig) {
    App._smbSig = smbSig;
    if (App.view === "library" && App.lib.source === "smb") renderLibrary();
  }
  if (snapshot.smb && App.smbSettings) {
    App.smbSettings = {
      ...App.smbSettings,
      status: snapshot.smb.status,
      mounted: snapshot.smb.mounted,
      error: snapshot.smb.error,
      active_version: snapshot.smb.active_version || "",
    };
  }
  if (!App.queue || snapshot.queue_revision !== App.queue.revision) {
    fetchQueue().catch(() => {});
  }
  renderChrome();
  if ($("#player-details").open) renderPlayerDetails();
  if (App.view === "now" && !App.interacting) renderNow();
  if (App.view === "queue" && dragIndex === null) renderQueue();
  if (App.view === "settings") maybeRenderSettings();
  const issue=$("#music-error");
  if (issue && snapshot.music?.error) issue.textContent=snapshot.music.error;
}

function applyQueue(queue) {
  if (!queue) return;
  if (App.queue && queue.revision < App.queue.revision) return;
  App.queue = queue;
  renderChrome();
  if (App.view === "queue" && dragIndex === null) renderQueue();
}

async function fetchQueue() {
  if (App.queueFetching) return;
  App.queueFetching = true;
  try {
    const queue = await api("/api/queue");
    applyQueue(queue);
  } finally {
    App.queueFetching = false;
  }
}

function renderAll() {
  renderChrome();
  renderNow();
  if (App.view === "queue" && dragIndex === null) renderQueue();
}

function currentDisplayTrack() {
  const s = App.snapshot;
  if (!s) return null;
  if (s.source.active === "bluetooth") {
    const info = s.bluetooth.avrcp && s.bluetooth.avrcp.track;
    if (!info || (!info.title && !info.cover_art)) return null;
    return {
      id: null,
      title: info.title || "Bluetooth",
      artist: info.artist || "",
      album: info.album || "",
      cover_art: info.cover_art || null,
    };
  }
  if (s.music?.active) return {title:s.music.label,artist:s.music.active==="radio"?"Интернет-радио":"Управление на отправителе"};
  return s.player.track;
}

function renderChrome() {
  const s = App.snapshot;
  if (!s) return;
  const active = s.source.active;
  const source = active === "nextcloud" ? libraryLabel(s.player.track?.source) : sourceLabel(active);
  $("#sidebar-source").textContent = `Источник: ${source}`;
  $("#mobile-source").textContent = source;
  const dac = s.output.active;
  $("#sidebar-dac").textContent = dac ? dac.description : "USB-ЦАП не подключён";
  $("#sidebar-version").textContent = `Вега ${s.version || ""}`;
  const count = s.queue_length || 0;
  for (const id of ["queue-badge", "queue-badge-mobile"]) {
    const el = $(`#${id}`);
    if (!el) continue;
    el.hidden = !count;
    el.textContent = count > 999 ? "999+" : String(count);
  }
  renderMini();
  if (!App.sseOk) setSse(false);
}

function renderMini() {
  const s = App.snapshot;
  const mini = $("#mini-player");
  if (!mini) return;
  const track = currentDisplayTrack();
  const btStream = s && s.source.active === "bluetooth" && s.bluetooth.streaming;
  const show = App.view !== "now" && App.view !== "settings" && (!!track || btStream);
  mini.hidden = !show;
  if (!show) return;
  const cover = $("#mini-cover");
  const coverId = (track && track.cover_art) || "";
  if (cover.dataset.cover !== String(coverId)) {
    cover.innerHTML = coverMarkup(coverId, 96, track ? track.title : "");
    cover.dataset.cover = String(coverId);
  }
  $("#mini-title").textContent = track ? (track.title || "Без названия") : "Bluetooth-поток";
  $("#mini-artist").textContent = track ? (track.artist || track.album || "") : "Звук идёт с телефона";
  const playing = isActuallyPlaying();
  $("#mini-play").innerHTML = icon(playing ? "pause" : "play");
  $("#mini-play").disabled = !canControlPlayback();
}

function isActuallyPlaying() {
  const s = App.snapshot;
  if (!s) return false;
  if (s.source.active === "bluetooth") {
    return !!s.bluetooth.avrcp && s.bluetooth.avrcp.status === "playing";
  }
  return !!s.player.playing;
}

function canControlPlayback() {
  const s = App.snapshot;
  if (!s) return false;
  if (s.source.active === "bluetooth") return !!s.bluetooth.avrcp && s.bluetooth.avrcp.available;
  return !s.music?.active && !!s.player.track && !!s.output.active;
}

function bluetoothCodecLabel(codec) {
  switch (codec) {
    case "sbc": return "SBC";
    case "sbc_xq": return "SBC-XQ";
    case "aac": return "AAC";
    case "aptx": return "aptX";
    case "aptx_hd": return "aptX HD";
    case "ldac": return "LDAC";
    default: return typeof codec === "string" ? codec : "";
  }
}

function artworkStatus(bt) {
  return "Обложка · " + ({ready:"получена по Bluetooth",waiting:"ожидаем данные от плеера",unavailable:"не удалось получить"}[bt.avrcp?.artwork] ||
    (bt.connected?"источник не сообщил о поддержке":"нужно подключение"));
}

function bluetoothCodecStatus(bt) {
  const codec = bluetoothCodecLabel(bt.codec);
  if (codec) return `Кодек входящего потока · ${codec}`;
  if (bt.streaming) return "Кодек входящего потока пока не определён";
  return bt.connected ? "Запустите музыку на телефоне, чтобы увидеть кодек" : "Подключите телефон для проверки кодека";
}

function audioFileDetails(track, audioInfo) {
  if (audioInfo === undefined) {
    const suffix = typeof track.suffix === "string" ? track.suffix.trim().replace(/^\.+/, "").toUpperCase() : "";
    audioInfo = { format: suffix, bitrate: track.bitrate };
  }
  const { format, bit_depth: bits, bitrate, sample_rate: sampleRate } = audioInfo || {};
  const positiveInteger = (value) => Number.isInteger(value) && value > 0;
  return [
    typeof format === "string" ? format.trim() : "",
    positiveInteger(bits) ? `${bits} бит` : "",
    positiveInteger(bitrate) ? `${bitrate} кбит/с` : "",
    positiveInteger(sampleRate) ? `${(sampleRate / 1000).toLocaleString("ru-RU")} кГц` : "",
  ].filter(Boolean).join(" · ");
}

// --------------------------------------------------------------- now playing

function noticeFor(snapshot) {
  const notices = snapshot.notices || [];
  if (snapshot.music?.error && !snapshot.player.playing && !snapshot.bluetooth.streaming)
    return {kind:"warn",title:"Эфир остановлен",text:snapshot.music.error};
  const has = (name) => notices.includes(name);
  if (has("no_dac")) {
    return { kind: "alert", title: "Подключите USB-ЦАП", text: moduleEnabled("bluetooth") ? "Вега ждёт USB-аудиовыход. Bluetooth-соединение с телефоном сохранится." : "Вега ждёт USB-аудиовыход." };
  }
  if (has("route_error")) {
    return { kind: "alert", title: "Не удалось выбрать выход", text: "Проверьте PipeWire в диагностике и попробуйте обновить список устройств." };
  }
  if (has("muted")) {
    return { kind: "warn", title: "Звук выключен", text: "Нажмите на динамик, чтобы вернуть звук." };
  }
  if (has("playback_error")) {
    return { kind: "alert", title: "Ошибка воспроизведения", text: snapshot.player.error || "Проверьте подключение к источнику." };
  }
  if (has("bluetooth_idle")) {
    return { kind: "warn", title: "Телефон подключён, но не передаёт звук", text: "Включите музыку на телефоне или вернитесь к медиатеке." };
  }
  if (has("nextcloud_offline") && snapshot.source.active === "nextcloud" && snapshot.player.track?.source === "nextcloud") {
    return { kind: "warn", title: "Nextcloud недоступен", text: moduleEnabled("bluetooth") ? "Bluetooth продолжает работать. Очередь и позиция сохранены." : "Очередь и позиция сохранены." };
  }
  if (has("queue_empty") && snapshot.source.active === "nextcloud") {
    return { kind: "", title: "Очередь пуста", text: moduleEnabled("bluetooth") ? "Выберите музыку в библиотеке или включите Bluetooth." : "Выберите музыку в библиотеке." };
  }
  if (has("paused") && snapshot.player.track && snapshot.source.active === "nextcloud") {
    return { kind: "", title: "Пауза", text: "Нажмите Play, чтобы продолжить с сохранённого места." };
  }
  if (has("preferred_missing")) {
    return { kind: "warn", title: "Закреплённый ЦАП не найден", text: "Звук направлен на резервное USB-устройство." };
  }
  if (has("starting")) {
    return { kind: "", title: "Вега запускается", text: moduleEnabled("bluetooth") ? "Проверяем USB-аудио и Bluetooth. Web UI уже доступен." : "Проверяем USB-аудио." };
  }
  return null;
}

function playbackProgress(s, elapsed) {
  const bt = s.source.active === "bluetooth";
  const media = bt ? (s.bluetooth.avrcp || {}) : s.player;
  const duration = Number((!bt && media.duration) || media.track?.duration || 0);
  const playing = bt ? media.status === "playing" : media.playing;
  const known = !bt || (Number.isFinite(media.position) && media.position >= 0);
  const start = bt ? media.position / 1000 : Number(media.position || 0);
  const seconds = known ? start + (playing ? Math.max(0, elapsed) : 0) : 0;
  const position = duration > 0 ? Math.min(duration, seconds) : seconds;
  return { duration, position, known, pct: duration > 0 ? position * 100 / duration : 0 };
}

function renderNow() {
  const host = $("#now-content");
  const s = App.snapshot;
  // Keep the native slider under the pointer during server updates.
  if (!host || host.querySelector("#volume-range:active")) return;
  if (!s) {
    host.innerHTML = `<div class="loading-block"><div class="skeleton"></div><div class="skeleton"></div></div>`;
    return;
  }
  const p = s.player;
  const out = s.output.active;
  const bt = s.bluetooth;
  const active = s.source.active;
  const track = currentDisplayTrack();
  const bluetoothControl = active === "bluetooth";
  const btControls = bluetoothControl && bt.avrcp && bt.avrcp.available;
  const playing = isActuallyPlaying();
  const { duration, position, known, pct } = playbackProgress(s, (performance.now() - App.lastStateAt) / 1000);
  const external = !!s.music?.active;
  const notice = external && !s.volume.muted ? null : noticeFor(s);
  const canPlay = canControlPlayback();
  const mode = external ? "" : s.source.mode || "auto";
  const fileSource = active === "nextcloud" && !!track?.source && track.source !== "nextcloud";
  const sourceText = fileSource ? libraryLabel(track.source) : sourceLabel(active);
  const btCodec = bluetoothCodecLabel(bt.codec);
  const sourcePill = `<span class="source-pill ${active !== "none" ? "live" : ""}">${icon(fileSource ? "library" : sourceIcon(active))}<span>${sourceText}</span></span>`;
  const btPill = bt.connected
    ? `<span class="source-pill ${bt.streaming ? "live" : ""}">${icon("bt")}<span>${bt.streaming ? "Телефон передаёт" : "Телефон подключён"}${btCodec ? ` · ${esc(btCodec)}` : ""}</span></span>`
    : "";
  const continueBar = s.interruption && s.interruption.available
    ? `<div class="continue-bar">
        <div>
          <strong>${s.interruption.reason === "dac" ? "ЦАП снова подключён" : "Телефон закончил передачу"}</strong>
          <small>Пауза на ${formatTime(s.interruption.position || p.position)} · очередь сохранена</small>
        </div>
        <button class="button primary small" data-action="resume-nextcloud">Продолжить ${libraryLabel(p.track?.source)}</button>
      </div>`
    : "";
  const noticeIcon = notice
    ? (notice.title.includes("USB") ? "usb" : notice.title.includes("Nextcloud") ? "cloud" : notice.title.includes("Bluetooth") || notice.title.includes("Телефон") ? "bt" : "speaker")
    : "speaker";
  const noticeHtml = notice
    ? `<div class="notice-box ${notice.kind}">${icon(noticeIcon)}<div><strong>${esc(notice.title)}</strong>${esc(notice.text)}</div></div>`
    : "";
  const repeatIcon = p.repeat === "one" ? "repeat-one" : "repeat";
  const controlsDisabled = !canPlay || (bluetoothControl && !btControls);
  const btNoMetadata = bluetoothControl && !track;
  const title = track
    ? track.title
    : btNoMetadata
      ? (bt.streaming ? "Bluetooth-поток" : "Ожидание телефона")
      : "Тишина";
  const artist = track
    ? (track.artist || "")
    : btNoMetadata
      ? (bt.fault ? "Проверьте маршрут звука" : bt.streaming ? "Телефон передаёт" : "Телефон подключён")
      : "";
  const album = track
    ? (track.album || "")
    : btNoMetadata && !btControls
      ? "Управление — на телефоне"
      : "";
  const fileInfo = track && !external && !bluetoothControl ? audioFileDetails(track, p.audio_info) : "";
  const eyebrow = external ? sourceLabel(active) : bluetoothControl
    ? (bt.streaming ? "Bluetooth-поток" : "Bluetooth")
    : track
      ? (track.album ? "Сейчас играет" : libraryLabel(track.source))
      : "Вега готова";
  const emptyMessage = !moduleEnabled("bluetooth") ? "Выберите трек в библиотеке или откройте «Эфир»." : s.nextcloud.configured
    ? "Выберите трек в библиотеке или подключите телефон по Bluetooth."
    : "Подключите Nextcloud Music в настройках или включите Bluetooth-приёмник.";
  const coverId = String((track && track.cover_art) || "");
  if ($("#ambient").open) {
    const art=$("#ambient .cover-xl");
    if (art.dataset.cover!==coverId) {
      art.innerHTML=coverMarkup(coverId,700);
      art.dataset.cover=coverId;
    }
    $("#ambient strong").textContent=title;
    $("#ambient .ambient-artist").textContent=artist || sourceText;
  }
  const previousCover = $(".cover-xl", host);
  const reuseCover = previousCover && previousCover.dataset.cover === coverId;
  const cover = reuseCover ? "" : coverMarkup(coverId, 700, title);
  const showProgress = !external && (bluetoothControl ? known || duration > 0 : !!track);
  const showTransport = !external && (!!track || btControls);
  let emptyBlock = "";
  if (!track && !bluetoothControl) {
    emptyBlock = `<div class="now-empty">
      <p class="muted">${esc(emptyMessage)}</p>
      <div class="form-row">
        <button class="button" data-view="library">Открыть библиотеку</button>
        <button class="button ghost" data-view="settings">Подключить источники</button>
      </div>
    </div>`;
  }
  host.innerHTML = `
    <div class="now-hero">
      <div class="engraving"><strong>Vega</strong><span>Stereo Network Player &nbsp; <b>109</b></span>
        <button class="expand desktop-info" data-action="player-info" aria-label="Сведения о плеере и текст песни">•••</button>
        <button data-action="fullscreen" class="expand" title="На весь экран" aria-label="На весь экран">⛶</button>
      </div>
      <div class="now-art-wrap">

        <div class="cover-xl" data-cover="${esc(coverId)}">${cover}</div>
      </div>
      <div class="now-copy">
        <div class="instrument">
          <button class="meter-glass" title="Шкала / спектр" data-action="meter-mode" aria-label="Сменить вид индикатора">
            <canvas id="output-meter" width="800" height="172"></canvas>
          </button>
          <button class="range-switch" data-action="sensitivity" aria-label="Чувствительность индикатора" aria-pressed="${sensitive}">
            <span>range</span><i></i><b>${sensitive?"×0.01":"×1"}</b>
          </button>
        </div>
        <div class="mobile-controls">
        <div class="now-topline">
          <div class="form-row" style="gap:7px;flex:0 1 auto">${sourcePill}${btPill}</div>
          <div class="source-switch" role="group" aria-label="Режим источника">
            <button class="${mode === "auto" ? "active" : ""}" data-action="source-mode" data-mode="auto">Авто</button>
            <button class="${mode === "nextcloud" ? "active" : ""}" data-action="library-choose">Медиатека</button>
            <button ${moduleEnabled("bluetooth")?"":"hidden"} class="${mode === "bluetooth" ? "active" : ""}" data-action="source-mode" data-mode="bluetooth">Bluetooth</button>
            <button class="${external?"active":""}" data-action="music-open">Эфир</button>
          </div>
        </div>
        ${bt.fault ? '<div class="notice-box warn">Проверьте вход Bluetooth и выход на ЦАП.</div>' : ""}
        ${continueBar}
        ${noticeHtml}
        <div class="now-eyebrow">${esc(eyebrow)} ${track && !external && !bluetoothControl ? '<button data-action="favorite" class="star" title="Добавить в избранное или убрать" aria-label="Изменить избранное">☆</button>' : ""}</div>
        <h1 class="now-track" id="now-title">${esc(title)}</h1>
        ${artist ? `<div class="now-artist">${esc(artist)}</div>` : ""}
        ${album ? `<div class="now-album${fileInfo ? " has-file-info" : ""}">${esc(album)}</div>` : ""}
        ${fileInfo ? `<div class="now-file">Файл · ${esc(fileInfo)}</div>` : ""}
        ${emptyBlock}
        ${showProgress ? `
          <div class="seek-block">
            <input id="seek-range" class="range${bluetoothControl && known && duration > 0 ? " bt-progress" : ""}" type="range" min="0" max="${Math.max(1, duration)}" step="${bluetoothControl ? "any" : "1"}"
              value="${Math.min(position, Math.max(1, duration))}" style="--pct:${pct}%" ${bluetoothControl || duration <= 0 ? "disabled" : ""}
              aria-label="${bluetoothControl ? "Bluetooth. Перемотка на устройстве-источнике" : "Позиция трека"}">
            <div class="seek-times"><span id="seek-current">${known ? formatTime(position) : "—:——"}</span><span>${duration > 0 ? formatTime(duration) : "—:——"}</span></div>
          </div>
        ` : ""}
        ${external ? `<div class="transport"><button class="button" data-action="music-open">${active==="radio"?"Станции":"Входы"}</button><button class="button primary" data-action="music" data-op="stop">Остановить</button></div>` : ""}
        ${showTransport ? `
          <div class="transport">
            ${!bluetoothControl ? `<button class="side ${p.shuffle ? "active" : ""}" data-action="toggle-shuffle" title="Перемешивание" aria-label="Перемешивание">${icon("shuffle")}</button>` : ""}
            <button class="step" data-action="previous" aria-label="Предыдущий трек" ${controlsDisabled ? "disabled" : ""}>${icon("prev")}</button>
            <button class="play" data-action="play-toggle" aria-label="${playing ? "Пауза" : "Играть"}" ${!canPlay ? "disabled" : ""}>${icon(playing ? "pause" : "play")}</button>
            <button class="step" data-action="next" aria-label="Следующий трек" ${controlsDisabled ? "disabled" : ""}>${icon("next")}</button>
            ${!bluetoothControl ? `<button class="side ${p.repeat !== "off" ? "active" : ""}" data-action="cycle-repeat" title="Повтор" aria-label="Повтор">${icon(repeatIcon)}</button>` : ""}
          </div>
        ` : ""}
        <div class="volume-row">
          <button class="icon-button" data-action="toggle-mute" aria-label="${s.volume.muted ? "Включить звук" : "Выключить звук"}">${icon(s.volume.muted ? "mute" : "volume")}</button>
          <input id="volume-range" class="range" type="range" min="0" max="${s.volume.max||100}" step="1" value="${s.volume.percent}" style="--pct:${100*s.volume.percent/(s.volume.max||100)}%" aria-label="Громкость">
          <span class="volume-value" id="volume-value">${s.volume.percent}%</span>
        </div>
        <div class="now-dac">
          ${icon("usb")}
          ${out ? `<strong>${esc(out.description)}</strong><span>· USB-ЦАП</span>` : `<span>USB-ЦАП не подключён</span>`}
        </div>
        <div class="signal-path">${signalPath(s)}</div>
        <div class="utility">
          <span>${s.sleep_until ? "Сон · "+Math.max(1,Math.ceil((s.sleep_until-s.server_time)/60))+" мин" : "Таймер сна"}</span>
          ${[15,30,60,0].map(n=>`<button data-action="timer" data-min="${n}">${n||"Выкл"}</button>`).join("")}
          ${out ? '<button data-action="repair-output">Восстановить звук</button>' : ""}
          ${bt.connected_device?.paired ? `<button data-action="bt-reconnect" data-address="${esc(bt.connected_device.address)}">Переподключить BT</button>` : ""}
        </div>
        ${(track || bluetoothControl) ? `<div class="now-stats">
          <div class="now-stat"><small>Очередь</small><span>${s.queue_length} ${plural(s.queue_length, "трек", "трека", "треков")}</span></div>
          <div class="now-stat"><small>Режим</small><span>${mode === "auto" ? "Авто" : mode === "nextcloud" ? "Медиатека" : "Bluetooth"}</span></div>
          <div class="now-stat" ${moduleEnabled("bluetooth")?"":"hidden"}><small>Bluetooth</small><span>${bt.connected ? (bt.streaming ? "передаёт" : "подключён") : "нет"}</span></div>
        </div>` : ""}
        </div>
      </div>
    </div>`;
  syncMeter();
  if (reuseCover) {
    $(".cover-xl", host).replaceWith(previousCover);
    const image = $(".cover-image", previousCover);
    if (image && image.alt !== title) image.alt = title;
  }
}

let lyricView = null;
function closeLyrics() {
  lyricView = null;
  $("#lyrics").close();
  $(".lyric-lines").replaceChildren();
}
function lyricTrack(s) {
  const track = s?.player.track;
  return s?.lyrics && s.source.active==="nextcloud" && !s.music?.active &&
    !["yandex", "podcast"].includes(track?.source) ? track : null;
}
function tickLyrics() {
  const view=lyricView;
  if (!view) return;
  const s=App.snapshot, track=lyricTrack(s);
  if (!$("#lyrics").open || track?.id!==view.id || track.source!==view.source) return closeLyrics();
  const ms=playbackProgress(s,(performance.now()-App.lastStateAt)/1000).position*1000;
  let index=-1;
  while (index+1<view.lines.length && view.lines[index+1].ms<=ms) index++;
  if (index===view.index) return;
  const list=$(".lyric-lines"), row=list.children[index];
  list.children[view.index]?.removeAttribute("aria-current");
  view.index=index;
  if (!row) return;
  row.setAttribute("aria-current","true");
  if (performance.now()>view.hold) list.scrollTop+=row.getBoundingClientRect().top-list.getBoundingClientRect().top+(row.offsetHeight-list.clientHeight)/2;
}
async function openLyrics() {
  const track=lyricTrack(App.snapshot);
  if (!track) return;
  const view=lyricView={source:track.source,id:track.id,lines:[],index:-1,hold:0};
  $("#player-details").close();
  const dialog=$("#lyrics"), list=$(".lyric-lines");
  $("#lyrics p").textContent=track.title;
  list.textContent="Загрузка…";
  list.onwheel=list.ontouchstart=()=>{view.hold=performance.now()+4000;};
  dialog.showModal();
  try {
    const data=await api("/api/player/lyrics");
    if (view!==lyricView) return;
    if (data.id!==view.id || data.source!==view.source) return closeLyrics();
    view.lines=data.lines;
    list.textContent=data.lines.length ? "" : "Синхронизированный текст не найден";
    for (const [index,line] of data.lines.entries()) {
      const row=document.createElement("button");
      row.dataset.action="lyric-seek";
      row.dataset.index=index;
      row.textContent=line.text || "♪";
      row.title=formatTime(line.ms/1000);
      list.append(row);
    }
    tickLyrics();
  } catch (error) {
    if (view===lyricView) list.textContent=error.message;
  }
}
function tickProgress() {
  tickLyrics();
  if (!App.snapshot || App.view !== "now" || App.interacting) return;
  const s = App.snapshot;
  if (s.music?.active || !isActuallyPlaying()) return;
  const { duration, position, known, pct } = playbackProgress(s, (performance.now() - App.lastStateAt) / 1000);
  if (!known || (duration <= 0 && s.source.active !== "bluetooth")) return;
  const input = $("#seek-range");
  const label = $("#seek-current");
  if (input && duration > 0) {
    input.value = String(position);
    rangeStyle(input, pct);
  }
  if (label) label.textContent = formatTime(position);
}

function tickPairing() {
  const el = $("#bt-pair-countdown");
  if (!el || !App.snapshot) return;
  const until = App.snapshot.bluetooth.pairing_until || 0;
  const left = Math.max(0, Math.ceil(until - Date.now() / 1000));
  el.textContent = left > 0 ? `Окно сопряжения: ${left} с` : "Сопряжение выключено";
}

// --------------------------------------------------------------- library

async function loadLibraryTab(tab, reset = false) {
  const lib = App.lib;
  if (!App.snapshot) return;
  if (!moduleEnabled("nextcloud")) return;
  if (!App.snapshot.nextcloud.configured) {
    lib.loaded[tab] = true;
    renderLibrary();
    return;
  }
  if (lib.loading) return;
  if (!reset) {
    if (tab === "playlists" && lib.loaded.playlists) return;
    if (lib.loaded[tab] && !lib.hasMore[tab]) return;
  }
  lib.loading = true;
  if (reset) {
    lib.data[tab] = [];
    lib.loaded[tab] = false;
    lib.hasMore[tab] = true;
    lib.error[tab] = "";
    if (tab === "tracks") lib.activeTracks = [];
  }
  renderLibrary();
  try {
    const offset = lib.data[tab].length;
    let data;
    if (tab === "tracks") {
      data = await api(`/api/library/tracks?offset=${offset}&limit=100`);
      lib.data.tracks = lib.data.tracks.concat(data.items || []);
      lib.activeTracks = lib.data.tracks;
      lib.hasMore.tracks = !!data.has_more;
    } else if (tab === "albums") {
      data = await api(`/api/library/albums?offset=${offset}&limit=60`);
      lib.data.albums = lib.data.albums.concat(data.items || []);
      lib.hasMore.albums = !!data.has_more;
    } else if (tab === "artists") {
      data = await api(`/api/library/artists?offset=${offset}&limit=100`);
      lib.data.artists = lib.data.artists.concat(data.items || []);
      lib.hasMore.artists = !!data.has_more;
    } else if (tab === "playlists") {
      data = await api("/api/library/playlists");
      lib.data.playlists = data.items || [];
      lib.hasMore.playlists = false;
    }
    lib.loaded[tab] = true;
  } catch (error) {
    lib.error[tab] = error.hint ? `${error.message}. ${error.hint}` : error.message;
    lib.loaded[tab] = true;
    if (error.status !== 401) handleError(error);
  } finally {
    lib.loading = false;
    renderLibrary();
  }
}

function showLibraryRoot(tab) {
  App.lib.tab = tab;
  App.lib.detail = null;
  App.lib.search = null;
  App.lib.query = "";
  const search = $("#library-search");
  if (search) search.value = "";
  $$("#library-tabs .tab").forEach((el) => el.classList.toggle("active", el.dataset.libTab === tab));
  renderLibrary();
  if (!App.lib.loaded[tab]) loadLibraryTab(tab);
}

function setLibrarySource(source) {
  if (!moduleEnabled(source)) source="collection";
  if (!["nextcloud", "smb", "usb", "webdav", "collection"].includes(source)) return;
  App.lib.source = source;
  $$(".library-source").forEach((button) => {
    button.classList.toggle("active", button.dataset.libSource === source);
  });
  const toolbar = $("#library-toolbar");
  if (toolbar) toolbar.hidden = source !== "nextcloud";
  const eyebrow = $("#library-eyebrow");
  if (eyebrow) eyebrow.textContent = source === "webdav" ? "WebDAV" : source === "usb" ? "USB-накопитель" : source === "smb" ? "SMB / NAS" : "Nextcloud Music";
  if (source === "collection") {
    eyebrow.textContent = "Моя музыка";
    renderCollection($("#library-content"));
    loadCollection(); return;
  }
  if (isFiles(source)) {
    const smb = App.snapshot?.[source];
    if (smb && smb.configured && (App.lib.source==="webdav" || smb.status === "online") && !App.lib[App.lib.source].data && !App.lib[App.lib.source].loading && App.lib[App.lib.source].tab === "browse") {
      loadFileFolder(App.lib[App.lib.source].path || "");
    } else {
      renderLibrary();
    }
  } else {
    renderLibrary();
    if (!App.lib.loaded[App.lib.tab]) loadLibraryTab(App.lib.tab);
  }
}

async function loadFileFolder(path = "") {
  const source = App.lib.source;
  if (!isFiles(source)) return;
  const lib = App.lib[source];
  const smb = App.snapshot?.[source];
  if (!smb || !smb.configured) {
    lib.data = null;
    renderLibrary();
    return;
  }
  if (lib.loading) return;
  lib.loading = true;
  lib.error = "";
  lib.tab = "browse";
  renderLibrary();
  try {
    const data = await api("/api/"+source+"/browse"+`?path=${encodeURIComponent(path || "")}`);
    lib.path = data.path || "";
    lib.data = data;
    lib.error = "";
  } catch (error) {
    lib.error = error.hint ? `${error.message}. ${error.hint}` : error.message;
  } finally {
    lib.loading = false;
    renderLibrary();
  }
}

async function loadFileTracks(reset = false) {
  const source = App.lib.source;
  if (!isFiles(source)) return;
  const lib = App.lib[source];
  const smb = App.snapshot?.[source];
  if (!smb || !smb.configured) {
    renderLibrary();
    return;
  }
  if (lib.allLoading) return;
  if (reset) {
    lib.all = [];
    lib.offset = 0;
    lib.hasMore = true;
    lib.error = "";
  }
  lib.tab = "all";
  lib.allLoading = true;
  renderLibrary();
  try {
    const data = await api("/api/"+source+"/tracks"+`?offset=${lib.offset}&limit=100`);
    lib.all = lib.all.concat(data.items || []);
    lib.offset = lib.all.length;
    lib.hasMore = !!data.has_more;
  } catch (error) {
    lib.error = error.hint ? `${error.message}. ${error.hint}` : error.message;
  } finally {
    lib.allLoading = false;
    renderLibrary();
  }
}

function renderFiles(host) {
  const usb = App.lib.source === "usb";
  const dav = App.lib.source === "webdav";
  const smb = App.snapshot?.[App.lib.source] || {};
  const lib = App.lib[App.lib.source];
  if (usb && !smb.mounted) {
    host.innerHTML = `<div class="empty-state">${icon("folder")}
      <h3>${smb.configured?"Подключите USB-накопитель":"USB-библиотека не настроена"}</h3>
      <p>${smb.configured?"После подключения выбранного диска папки появятся автоматически.":"На плате выберите раздел по UUID через sudo vega-usb enable UUID. Доступ только для чтения."}</p></div>`;
    return;
  }
  if (!smb.configured) {
    host.innerHTML = `<div class="empty-state">${icon("folder")}
      <h3>SMB-библиотека не подключена</h3>
      <p>Укажите SMB-ссылку на NAS, пользователя и пароль. Nextcloud при этом продолжает работать отдельно.</p>
      <button class="button primary" data-view="settings">Настроить SMB</button>
    </div>`;
    return;
  }
  if (!dav && smb.status !== "online") {
    const error = lib.error || smb.error || "SMB-шара сейчас недоступна";
    host.innerHTML = `<div class="empty-state">${icon("folder")}
      <h3>SMB-шара не смонтирована</h3>
      <p>${esc(error)}</p>
      <div class="form-row" style="justify-content:center">
        <button class="button" data-action="smb-reconnect">Подключить заново</button>
        <button class="button ghost" data-view="settings">Настройки SMB</button>
      </div>
    </div>`;
    return;
  }

  const data = lib.data;
  const tabs = `<div class="smb-toolbar">
    <button class="tab ${lib.tab === "browse" ? "active" : ""}" data-action="smb-tab" data-tab="browse">Папки</button>
    <button class="tab ${lib.tab === "all" ? "active" : ""}" data-action="smb-tab" data-tab="all">Все треки</button>
    <span class="smb-note">${dav?"WebDAV · только чтение":usb ? "USB · только чтение" : esc(smb.mountpoint || "SMB")}</span>
  </div>`;

  if (lib.tab === "all") {
    if (lib.allLoading && !lib.all.length) {
      host.innerHTML = tabs + `<div class="loading-block"><div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div></div>`;
      return;
    }
    const more = lib.hasMore
      ? `<div class="load-more"><button class="button ghost" data-action="smb-all-more" ${lib.allLoading ? "disabled" : ""}>${lib.allLoading ? "Загружаем…" : "Показать ещё"}</button></div>`
      : "";
    host.innerHTML = tabs + (lib.error ? `<p class="form-error">${esc(lib.error)}</p>` : "") +
      (lib.all.length ? renderTrackList(lib.all) : `<div class="empty-state">${icon("folder")}<h3>Аудиофайлов нет</h3><p>Нет поддерживаемых файлов.</p></div>`) + more;
    return;
  }

  if (lib.loading && !data) {
    host.innerHTML = tabs + `<div class="loading-block"><div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div></div>`;
    return;
  }
  if (lib.error) {
    host.innerHTML = tabs + `<div class="empty-state">${icon("folder")}<h3>Ошибка ${libraryLabel(App.lib.source)}</h3><p>${esc(lib.error)}</p>
      <button class="button" data-action="${usb||dav?"smb-refresh":"smb-reconnect"}">Повторить</button></div>`;
    return;
  }
  if (!data) {
    host.innerHTML = tabs;
    return;
  }

  const crumbs = [{ name: libraryLabel(App.lib.source), path: "" }].concat(data.breadcrumbs || []);
  const crumbHtml = crumbs.map((crumb, index) => {
    const sep = index ? " / " : "";
    return `${sep}<button data-action="smb-open" data-path="${esc(crumb.path)}">${esc(crumb.name)}</button>`;
  }).join("");
  const up = data.path
    ? `<button class="button ghost small" data-action="smb-open" data-path="${esc(data.parent || "")}">${icon("back")} Наверх</button>`
    : "";
  const playFolder = (data.tracks || []).length
    ? `<button class="button small" data-action="smb-play-folder">${icon("play")} Играть папку</button>`
    : "";
  const dirs = (data.dirs || []).map((dir) => `<button class="smb-folder" data-action="smb-open" data-path="${esc(dir.path)}">
      <span class="smb-folder-icon">${icon("folder")}</span>
      <span style="flex:1;min-width:0"><strong>${esc(dir.name)}</strong><small>Папка</small></span>
      ${icon("next2")}
    </button>`).join("");
  const tracks = (data.tracks || []).length
    ? `<div style="margin-top:16px">${renderTrackList(data.tracks)}</div>`
    : (data.dirs || []).length ? "" : `<div class="smb-empty">В этой папке нет аудиофайлов.</div>`;

  host.innerHTML = `${tabs}
    <div class="smb-toolbar">
      <div class="smb-path">${crumbHtml}</div>
      <span style="flex:1"></span>${up}${playFolder}
      <button class="button ghost small" data-action="smb-refresh">${icon("refresh")}</button>
    </div>
    ${lib.error ? `<p class="form-error">${esc(lib.error)}</p>` : ""}
    <div>${dirs}</div>
    ${tracks}`;
}

async function saveSmbForm() {
  const url = $("#smb-url").value.trim();
  const username = $("#smb-user").value.trim();
  const password = $("#smb-pass").value;
  const domain = $("#smb-domain").value.trim();
  const version = $("#smb-version").value;
  const button = $("[data-action=smb-save]");
  if (!url) {
    toast("Укажите SMB-ссылку", "error");
    return;
  }
  if (button) {
    button.disabled = true;
    button.textContent = "ПОДКЛЮЧАЕМ…";
  }
  try {
    const result = await api("/api/settings/smb", {
      method: "POST",
      body: { url, username, password, domain, version },
    });
    App.smbSettings = result;
    if (App.snapshot) App.snapshot.smb = result;
    App.settingsDirty = false;
    if (result.status === "online") {
      toast("SMB-библиотека подключена", "success");
      App.lib.smb.data = null;
      if (App.lib.source === "smb") loadFileFolder("");
    } else {
      toast(result.error || "SMB сохранён, но шара не смонтирована", "error", 6000);
    }
    renderSettings();
  } catch (error) {
    handleError(error);
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "ПОДКЛЮЧИТЬ SMB";
    }
  }
}

async function clearSmb() {
  const yes = await confirmModal("Отключить SMB?", "Шара будет размонтирована. Настройки Nextcloud и очередь не затрагиваются.", "Отключить");
  if (!yes) return;
  try {
    const result = await api("/api/settings/smb/clear", { method: "POST" });
    App.smbSettings = result;
    if (App.snapshot) App.snapshot.smb = result;
    App.lib.smb.data = null;
    App.lib.smb.all = [];
    toast("SMB отключён", "success");
    renderSettings();
    if (App.lib.source === "smb") renderLibrary();
  } catch (error) {
    handleError(error);
  }
}

async function reconnectSmb() {
  try {
    const result = await api("/api/smb/reconnect", { method: "POST" });
    App.smbSettings = result;
    if (App.snapshot) App.snapshot.smb = result;
    if (result.status === "online") {
      toast("SMB подключён", "success");
      App.lib.smb.data = null;
      if (App.lib.source === "smb") loadFileFolder(App.lib.smb.path || "");
    } else {
      toast(result.error || "SMB не подключился", "error", 6000);
    }
    renderSettings();
  } catch (error) {
    handleError(error);
  }
}

function renderLibrary() {
  const host = $("#library-content");
  if (!host) return;
  if (App.lib.source === "collection") return renderCollection(host);
  if (isFiles(App.lib.source)) {
    renderFiles(host);
    return;
  }
  const lib = App.lib;
  if (lib.detailLoading) {
    host.innerHTML = `<div class="loading-block"><div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div></div>`;
    return;
  }
  if (lib.searchLoading) {
    host.innerHTML = `<div class="loading-block"><div class="skeleton"></div><div class="skeleton"></div></div>`;
    return;
  }
  if (lib.detail) {
    renderDetail(host);
    return;
  }
  if (lib.query) {
    renderSearch(host);
    return;
  }
  if (!App.snapshot || !App.snapshot.nextcloud.configured) {
    host.innerHTML = `<div class="empty-state">${icon("cloud")}
      <h3>Nextcloud Music не подключён</h3>
      <p>Добавьте URL Subsonic и API-ключ из приложения Music. Bluetooth-приёмник работает и без Nextcloud.</p>
      <button class="button primary" data-view="settings">Открыть настройки</button>
    </div>`;
    return;
  }
  if (lib.error[lib.tab] && !lib.data[lib.tab].length) {
    host.innerHTML = `<div class="empty-state">${icon("cloud")}<h3>Не удалось загрузить</h3><p>${esc(lib.error[lib.tab])}</p>
      <button class="button" data-action="library-refresh">Повторить</button></div>`;
    return;
  }
  if (lib.loading && !lib.data[lib.tab].length) {
    host.innerHTML = `<div class="loading-block"><div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div></div>`;
    return;
  }
  if (!lib.data[lib.tab].length && lib.loaded[lib.tab]) {
    const labels = { tracks: "треков", albums: "альбомов", artists: "исполнителей", playlists: "плейлистов" };
    host.innerHTML = `<div class="empty-state">${icon("library")}<h3>Пока пусто</h3><p>В библиотеке Nextcloud нет ${labels[lib.tab]}.</p>
      <button class="button" data-action="library-refresh">Обновить</button></div>`;
    return;
  }
  let content = "";
  if (lib.tab === "tracks") content = renderTrackList(lib.data.tracks);
  else if (lib.tab === "albums") content = renderAlbumGrid(lib.data.albums);
  else if (lib.tab === "artists") content = renderArtistList(lib.data.artists);
  else if (lib.tab === "playlists") content = renderPlaylistList(lib.data.playlists);
  const more = lib.hasMore[lib.tab] && lib.data[lib.tab].length
    ? `<div class="load-more"><button class="button ghost" data-action="load-more">Показать ещё</button></div>`
    : "";
  host.innerHTML = content + more;
  if (lib.tab === "tracks") lib.activeTracks = lib.data.tracks;
}

function renderTrackList(tracks) {
  if (!tracks.length) return "";
  App.lib.activeTracks = tracks;
  const currentId = App.snapshot && App.snapshot.player.track ? App.snapshot.player.track.id : null;
  return `<div class="track-list">${tracks.map((track, index) => trackRow(track, index, currentId)).join("")}</div>`;
}

function trackRow(track, index, currentId) {
  const isCurrent = track.id && track.id === currentId && track.source === App.snapshot.player.track.source;
  const number = track.track || index + 1;
  return `<div class="track-row ${isCurrent ? "current" : ""}" data-track-index="${index}">
    <span class="track-num">${isCurrent ? "▶" : esc(number)}</span>
    <span class="track-cover">${coverMarkup(track.cover_art, 96, track.album || track.title)}</span>
    <button class="track-main" data-action="lib-play" data-index="${index}" title="Играть: ${esc(track.title)}">
      <span class="track-title">${esc(track.title)}</span>
      <span class="track-sub">${esc(track.artist || "Неизвестный исполнитель")}</span>
    </button>
    <span class="track-album">${esc(track.album || "")}</span>
    <span class="track-time">${formatTime(track.duration)}</span>
    <span class="track-actions">
      <button class="track-action track-more" data-action="lib-menu" data-index="${index}" aria-label="Действия · ${esc(track.title)}">${icon("more")}</button>
      ${App.lib.source === "collection" ? `<button class="track-action" data-action="favorite" data-index="${index}" aria-label="Изменить избранное">${track.starred?"★":"☆"}</button>` : ""}
      <button class="track-action play" data-action="lib-play" data-index="${index}" title="Играть" aria-label="Играть">${icon("play")}</button>
      <button class="track-action optional" data-action="lib-next" data-index="${index}" title="Следующим" aria-label="Поставить следующим">${icon("next2")}</button>
      <button class="track-action optional" data-action="lib-add" data-index="${index}" title="В конец очереди" aria-label="Добавить в очередь">${icon("plus")}</button>
    </span>
  </div>`;
}

function renderAlbumGrid(albums) {
  if (!albums.length) return "";
  return `<div class="album-grid">${albums.map((album) => `
    <button class="album-card" data-action="open-album" data-id="${esc(album.id)}">
      <span class="album-art">${coverMarkup(album.cover_art, 400, album.name)}</span>
      <span class="album-title">${esc(album.name)}</span>
      <span class="album-sub">${esc(album.artist || "")}${album.year ? ` · ${album.year}` : ""}</span>
    </button>`).join("")}</div>`;
}

function renderArtistList(artists) {
  if (!artists.length) return "";
  return `<div class="artist-list">${artists.map((artist) => `
    <button class="artist-row" data-action="open-artist" data-id="${esc(artist.id)}">
      <span class="artist-avatar">${coverMarkup(artist.cover_art, 120, artist.name)}</span>
      <span style="min-width:0;flex:1"><strong>${esc(artist.name)}</strong><small>${artist.album_count} ${plural(artist.album_count, "альбом", "альбома", "альбомов")}</small></span>
      ${icon("next2")}
    </button>`).join("")}</div>`;
}

function renderPlaylistList(playlists) {
  if (!playlists.length) return "";
  return `<div class="playlist-list">${playlists.map((playlist) => `
    <button class="playlist-row" data-action="open-playlist" data-id="${esc(playlist.id)}">
      <span class="artist-avatar">${coverMarkup(playlist.cover_art, 120, playlist.name)}</span>
      <span style="min-width:0;flex:1"><strong>${esc(playlist.name)}</strong><small>${playlist.song_count} ${plural(playlist.song_count, "трек", "трека", "треков")}${playlist.owner ? ` · ${esc(playlist.owner)}` : ""}</small></span>
      ${icon("next2")}
    </button>`).join("")}</div>`;
}

function renderSearch(host) {
  const result = App.lib.search;
  if (!result) {
    host.innerHTML = `<div class="empty-state">${icon("search")}<h3>Что найти?</h3><p>Введите хотя бы два символа.</p></div>`;
    return;
  }
  const songs = result.tracks || [];
  const albums = result.albums || [];
  const artists = result.artists || [];
  if (!songs.length && !albums.length && !artists.length) {
    host.innerHTML = `<div class="empty-state">${icon("search")}<h3>Ничего не найдено</h3><p>Попробуйте другой запрос.</p></div>`;
    return;
  }
  App.lib.activeTracks = songs;
  let html = "";
  if (songs.length) html += `<h2 style="margin:26px 0 10px">Треки</h2>${renderTrackList(songs)}`;
  if (albums.length) html += `<h2 style="margin:30px 0 14px">Альбомы</h2>${renderAlbumGrid(albums)}`;
  if (artists.length) html += `<h2 style="margin:30px 0 10px">Исполнители</h2>${renderArtistList(artists)}`;
  host.innerHTML = html;
}

function renderDetail(host) {
  const detail = App.lib.detail;
  if (!detail) {
    renderLibrary();
    return;
  }
  const back = `<button class="detail-back" data-action="detail-back">${icon("back")} Назад</button>`;
  if (detail.type === "album") {
    const album = detail.album;
    host.innerHTML = `${back}
      <div class="detail-head">
        <div class="detail-cover">${coverMarkup(album.cover_art, 500, album.name)}</div>
        <div class="detail-copy">
          <p class="eyebrow">Альбом</p>
          <h2>${esc(album.name)}</h2>
          <p>${esc(album.artist || "")}${album.year ? ` · ${album.year}` : ""} · ${album.song_count} ${plural(album.song_count, "трек", "трека", "треков")}</p>
          <div class="detail-actions"><button class="button primary" data-action="play-detail">${icon("play")} Играть альбом</button>
          <button class="button ghost" data-action="detail-queue">${icon("plus")} В очередь</button></div>
        </div>
      </div>
      ${renderTrackList(detail.tracks || [])}`;
  } else if (detail.type === "playlist") {
    const playlist = detail.playlist;
    host.innerHTML = `${back}
      <div class="detail-head">
        <div class="detail-cover">${coverMarkup(playlist.cover_art, 500, playlist.name)}</div>
        <div class="detail-copy">
          <p class="eyebrow">Плейлист</p>
          <h2>${esc(playlist.name)}</h2>
          <p>${playlist.song_count} ${plural(playlist.song_count, "трек", "трека", "треков")}${playlist.owner ? ` · ${esc(playlist.owner)}` : ""}</p>
          <div class="detail-actions"><button class="button primary" data-action="play-detail">${icon("play")} Играть плейлист</button>
          <button class="button ghost" data-action="detail-queue">${icon("plus")} В очередь</button></div>
        </div>
      </div>
      ${renderTrackList(detail.tracks || [])}`;
  } else if (detail.type === "artist") {
    host.innerHTML = `${back}
      <div class="detail-head">
        <div class="detail-cover">${coverMarkup(detail.cover_art, 500, detail.name)}</div>
        <div class="detail-copy"><p class="eyebrow">Исполнитель</p><h2>${esc(detail.name)}</h2>
        <p>${detail.albums.length} ${plural(detail.albums.length, "альбом", "альбома", "альбомов")}</p></div>
      </div>
      ${renderAlbumGrid(detail.albums || [])}`;
  }
}

async function openAlbum(id) {
  App.lib.detailLoading = true;
  renderLibrary();
  try {
    const data = await api(`/api/library/albums/${encodeURIComponent(id)}`);
    App.lib.detail = { type: "album", album: data.album, tracks: data.tracks || [] };
    App.lib.activeTracks = data.tracks || [];
  } catch (error) {
    handleError(error);
  } finally {
    App.lib.detailLoading = false;
    renderLibrary();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

async function openPlaylist(id) {
  App.lib.detailLoading = true;
  renderLibrary();
  try {
    const data = await api(`/api/library/playlists/${encodeURIComponent(id)}`);
    App.lib.detail = { type: "playlist", playlist: data.playlist, tracks: data.tracks || [] };
    App.lib.activeTracks = data.tracks || [];
  } catch (error) {
    handleError(error);
  } finally {
    App.lib.detailLoading = false;
    renderLibrary();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

async function openArtist(id) {
  App.lib.detailLoading = true;
  renderLibrary();
  try {
    const data = await api(`/api/library/artists/${encodeURIComponent(id)}`);
    App.lib.detail = {
      type: "artist",
      name: data.name,
      albums: data.albums || [],
      cover_art: data.albums && data.albums.length ? data.albums[0].cover_art : null,
    };
  } catch (error) {
    handleError(error);
  } finally {
    App.lib.detailLoading = false;
    renderLibrary();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

function playTracksNow(tracks, index) {
  if (!tracks || !tracks.length) return;
  let list = tracks;
  let playIndex = Math.max(0, Number(index) || 0);
  if (list.length > 5000) {
    const start = Math.max(0, playIndex - 2500);
    list = list.slice(start, start + 5000);
    playIndex -= start;
  }
  api("/api/queue/play", { method: "POST", body: { tracks: list, index: playIndex } })
    .then(() => {
      showView("now");
    })
    .catch(handleError);
}

function queueTrack(track, mode) {
  if (!track) return;
  api("/api/queue/add", { method: "POST", body: { tracks: [track], mode } })
    .then((snapshot) => {
      toast(mode === "next" ? "Трек будет следующим" : "Трек добавлен в очередь", "success");
      if (snapshot && snapshot.queue_length !== undefined) fetchQueue().catch(() => {});
    })
    .catch(handleError);
}

function searchLibrary(query) {
  App.lib.query = query;
  App.lib.detail = null;
  const seq = (App.lib.searchSeq || 0) + 1;
  App.lib.searchSeq = seq;
  if (query.length < 2) {
    App.lib.search = null;
    App.lib.searchLoading = false;
    renderLibrary();
    return;
  }
  App.lib.searchLoading = true;
  renderLibrary();
  api(`/api/library/search?q=${encodeURIComponent(query)}`)
    .then((result) => {
      if (App.lib.searchSeq !== seq) return;
      App.lib.search = result;
    })
    .catch((error) => {
      if (App.lib.searchSeq !== seq) return;
      if (error.status !== 401) handleError(error);
    })
    .finally(() => {
      if (App.lib.searchSeq !== seq) return;
      App.lib.searchLoading = false;
      renderLibrary();
    });
}

// --------------------------------------------------------------- queue

function renderQueue() {
  const host = $("#queue-content");
  if (!host) return;
  const queue = App.queue;
  const count = queue ? queue.tracks.length : 0;
  $("#queue-count-label").textContent = `${count} ${plural(count, "трек", "трека", "треков")}`;
  if (!queue || !count) {
    host.innerHTML = `<div class="empty-state">${icon("queue")}<h3>Очередь пуста</h3>
      <p>Запустите альбом или добавьте треки из библиотеки. Очередь сохраняется после перезапуска.</p>
      <button class="button" data-view="library">Перейти в библиотеку</button></div>`;
    return;
  }
  const tracks = queue.tracks.slice(0, App.queueLimit);
  const playingIndex = queue.index;
  host.innerHTML = `<div class="queue-list">${tracks.map((track, index) => {
    const isCurrent = index === playingIndex;
    return `<div draggable="true" data-index="${index}" class="queue-row ${isCurrent ? "current" : ""}">
      <span class="track-num">${isCurrent ? "▶" : index + 1}</span>
      <span class="track-cover">${coverMarkup(track.cover_art, 96, track.album || track.title)}</span>
      <button class="track-main" data-action="queue-play" data-index="${index}">
        <span class="track-title">${esc(track.title)}</span>
        <span class="track-sub">${esc(track.artist || track.album || "")}</span>
      </button>
      <span class="queue-actions">
        <button class="track-action" data-action="queue-up" data-index="${index}" ${index === 0 ? "disabled" : ""} title="Выше" aria-label="Выше">${icon("up")}</button>
        <button class="track-action" data-action="queue-down" data-index="${index}" ${index === tracks.length - 1 ? "disabled" : ""} title="Ниже" aria-label="Ниже">${icon("down")}</button>
        <button class="track-action" data-action="queue-remove" data-index="${index}" title="Удалить" aria-label="Удалить">${icon("trash")}</button>
      </span>
    </div>`;
  }).join("")}</div>
  ${count > tracks.length ? `<div class="load-more"><button class="button ghost" data-action="queue-more">Показать ещё ${Math.min(200, count - tracks.length)}</button></div>` : ""}`;
}

// --------------------------------------------------------------- settings

function settingsSignature() {
  const s = App.snapshot;
  if (!s) return "";
  // Live PCM changes only update the status line, not the editable controls.
  const dac = d => d && [d.uid, d.description, d.usb_path, d.serial];
  const fmt = s.output.format || {};
  return JSON.stringify({
    out: { ...s.output, active: dac(s.output.active), devices: (s.output.devices || []).map(dac),
      format: [fmt.requested_format, fmt.requested_rate, fmt.error] },
    bt: { connected: s.bluetooth.connected, streaming: s.bluetooth.streaming, devices: s.bluetooth.devices, pairing_until: s.bluetooth.pairing_until,
      codec:s.bluetooth.codec, policy:s.bluetooth.codec_policy, options:s.bluetooth.codec_options, avrcp:s.bluetooth.avrcp?.available },
    nc: s.nextcloud, modules:s.modules,
    smb: s.smb,
    source: s.source,
    settings: s.volume, hours:s.index_hours, controller:s.controller_scope,
  });
}

function maybeRenderSettings() {
  const dacMode = $("#dac-live-mode");
  if (dacMode) dacMode.textContent = dacModeText(App.snapshot.output);
  if ($("#bt-health")) $("#bt-health").textContent=btStatus(App.snapshot.bluetooth);
  const avrcp = $("#avrcp-title");
  const title = App.snapshot.bluetooth.avrcp?.track?.title;
  if (avrcp) avrcp.textContent = title ? `AVRCP доступен · ${title}` : "AVRCP доступен";
  const artwork = $("#bt-art-status");
  if (artwork) artwork.textContent=artworkStatus(App.snapshot.bluetooth);
  const codec = $("#bt-codec-status");
  if (codec && App.snapshot) codec.textContent = bluetoothCodecStatus(App.snapshot.bluetooth);
  if (App.settingsDirty || !App.ncSettings) return;
  const active = document.activeElement;
  if (active && active.closest("#settings-content") && active.matches("input, select, textarea")) return;
  const sig = settingsSignature();
  if (sig === App.settingsSig) return;
  renderSettings();
}

function selectTracks(first) {
  // Snapshot positions, including duplicate tracks in playlists, before pagination resumes.
  const items = App.lib.activeTracks.map((track, i) => ({track, i}));
  if (!items[first]) return;
  const dialog = $("#library-chooser");
  dialog.setAttribute("aria-label", "Выбрать несколько");
  dialog.innerHTML = `<div class="card-head"><h2>Выбрать несколько</h2>
    <button class="button small" data-action="library-close">Закрыть</button></div>
    <label class="field">Порядок загруженных треков<select id="pick-order">
      <option value="">Как в списке</option><option value="title">По названию</option>
      <option value="artist">По исполнителю</option><option value="album">По альбому</option>
    </select></label>
    <div id="pick-list"></div>
    <div class="form-note" id="pick-count" aria-live="polite"></div>
    <button class="button primary" id="pick-add">В конец очереди</button>`;
  const selected = new Set([first]);
  const list = $("#pick-list"), order = $("#pick-order"), add = $("#pick-add");
  const collator = new Intl.Collator("ru", {sensitivity:"base"});
  let rows, shown;
  function count() {
    add.disabled = !selected.size || selected.size > 5000;
    $("#pick-count").textContent = selected.size > 5000 ? "За раз можно добавить до 5000 треков" :
      `Выбрано ${selected.size} из ${items.length}`;
  }
  function more() {
    list.querySelector("button")?.remove();
    const page = rows.slice(shown, shown + 100);
    shown += page.length;
    list.insertAdjacentHTML("beforeend", page.map(({track, i}) =>
      `<label><input type="checkbox" value="${i}" ${selected.has(i)?"checked":""}>
       <span>${esc(track.title)}<small>${esc([track.artist,track.album].filter(Boolean).join(" · "))}</small></span></label>`).join(""));
    if (shown < rows.length) {
      list.insertAdjacentHTML("beforeend", '<button class="button small">Показать ещё</button>');
      list.querySelector("button").onclick = more;
    }
  }
  function sort() {
    const key = order.value;
    rows = items.slice();
    if (key) rows.sort((a,b) => collator.compare(a.track[key] || "",b.track[key] || ""));
    list.replaceChildren();
    shown = 0;
    more();
    list.scrollTop = 0;
  }
  list.onchange = ({target}) => {
    const i = Number(target.value);
    if (target.checked) selected.add(i); else selected.delete(i);
    count();
  };
  order.onchange = sort;
  add.onclick = async () => {
    const tracks = rows.filter(row => selected.has(row.i)).map(row => row.track);
    add.disabled = true;
    try {
      await api("/api/queue/add", {method:"POST",body:{tracks,mode:"append"}});
      if (add.isConnected) dialog.close();
      toast(`Добавлено в очередь · ${tracks.length}`);
    } catch (error) {
      if (add.isConnected) { count(); $("#pick-count").textContent = error.message; }
    }
  };
  sort();
  count();
  dialog.showModal();
}

function trackMenu(index) {
  const track=App.lib.activeTracks?.[index];
  if (!track) return;
  const d=$("#library-chooser");
  d.setAttribute("aria-label","Действия с треком");
  d.innerHTML=`<div class="card-head"><h2>${esc(track.title)}</h2><button class="button small" data-action="library-close">Закрыть</button></div>
    ${[["lib-play","play","Играть"],["lib-next","next2","Следующим"],["lib-add","plus","В конец очереди"],
       ["lib-select","library","Выбрать несколько"],
       ["favorite","library",track.starred?"Убрать из избранного":"Изменить избранное"]].map(([action,glyph,label])=>
      `<button class="setting-row" data-action="${action}" data-index="${index}"><span class="card-icon">${icon(glyph)}</span><strong>${label}</strong></button>`).join("")}`;
  d.showModal();
}

function chooseLibrary() {
  const d=$("#library-chooser");
  d.setAttribute("aria-label","Медиатека");
  d.innerHTML=`<div class="card-head"><h2>Медиатека</h2><button class="button small" data-action="library-close">Закрыть</button></div>
    ${[["queue","queue","Текущая очередь","Переключить звук на медиатеку"],["nextcloud","cloud","Nextcloud Music","Открыть библиотеку"],...(App.snapshot.yandex?[["yandex","cloud","Яндекс Музыка","Поиск, любимые треки и плейлисты"]]:[]),["smb","folder","SMB / NAS","Открыть сетевую папку"],...(App.snapshot.webdav?.configured?[["webdav","cloud","WebDAV","Открыть облачную папку"]]:[]),...(App.snapshot.usb?[["usb","folder","USB-накопитель",App.snapshot.usb.mounted?"Подключён · только чтение":"Нет подключения"]]:[])].filter(([id])=>moduleEnabled(id)).map(([id,glyph,label,hint])=>
    `<button class="setting-row" data-action="library-pick" data-id="${id}"><span class="card-icon">${icon(glyph)}</span><span><strong>${label}</strong><small>${hint}</small></span>${icon("chevron")}</button>`).join("")}`;
  d.showModal();
}

function podcastPage(page) {
  if (page.feeds) {
    return `<h3>Мои подкасты</h3>
      ${page.feeds.map(feed=>`<div class="station"><button class="title" data-action="podcast" data-op="open" data-id="${esc(feed.id)}">
        ${esc(feed.title)}<small>Выпусков · ${Number(feed.total)}</small></button>${icon("chevron")}</div>`).join("")}
      <details ${page.feeds.length?"":"open"}><summary>Добавить подписку</summary>
      <label class="field"><span>Публичная ссылка на RSS</span><input id="pod-url" type="url" autocomplete="off" maxlength="2048" placeholder="https://…/feed.xml"></label>
      <button class="button primary" data-action="podcast" data-op="subscribe">Подписаться</button></details>`;
  }
  const pager=(title,offset)=>`<button class="button small" data-action="podcast" data-op="open" data-id="${esc(page.id)}" data-offset="${offset}">${title}</button>`;
  return `<div class="pager"><button class="button small" data-action="podcast" data-op="list">Все подписки</button>
    <button class="button small" data-action="podcast" data-op="refresh" data-id="${esc(page.id)}">Обновить</button></div>
    <h3>${esc(page.title)}</h3>
    ${page.tracks.map((t,i)=>`<div class="station">
      <button class="title" data-action="podcast" data-op="play" data-index="${i}">${esc(t.title)}
        <small>${t.resume?"Продолжить с "+formatTime(t.resume):"Слушать"}${t.duration?" · "+formatTime(t.duration):""}</small></button>
      <button class="button small" data-action="podcast" data-op="add" data-index="${i}" aria-label="В очередь · ${esc(t.title)}">+ В очередь</button>
    </div>`).join("")}
    <div class="pager">${page.offset?pager("Назад",page.offset-page.limit):""}
      ${page.more?pager("Дальше",page.offset+page.limit):""}</div>
    <details><summary>Подписка</summary><button class="button" data-action="podcast" data-op="remove" data-id="${esc(page.id)}">Отписаться</button></details>`;
}

async function podcasts(button) {
  const box=$('[data-air-page="podcasts"]');
  if (!box || box.ariaBusy==="true") return;
  const {op="list",id="",offset=0,index}=button?.dataset||{};
  if(op==="remove" && !window.confirm("Отписаться? Ссылки на выпуски в очереди станут недоступны.")) return;
  const status=$(".pod-status",box);
  const panel=$(".episodes",box);
  box.ariaBusy="true";
  if(button) button.disabled=true;
  status.textContent=op==="refresh"||op==="subscribe"?"Загружаем RSS…":"";
  try {
    if(op==="play"||op==="add") {
      const track=panel.tracks[index];
      await api("/api/queue/"+op,{method:"POST",body:{tracks:[track],index:0,mode:"append"}});
      if(op==="play") { $("#music-dialog").close(); showView("now"); }
      else { status.textContent="Выпуск добавлен в очередь"; button.textContent="Добавлено"; }
      return;
    }
    const page=op==="list"||op==="open"?
      await api(`/api/podcasts?id=${encodeURIComponent(id)}&offset=${Number(offset)}`):
      await api("/api/podcasts",{method:"POST",body:{action:op,id,url:$("#pod-url")?.value.trim()}});
    if(!box.isConnected) return;
    status.textContent="";
    panel.revision=page.revision;
    panel.tracks=page.tracks||[];
    panel.innerHTML=podcastPage(page);
    if (!box.hidden) $("#music-dialog").scrollTop=0;
  } catch(error) {
    status.textContent=error.message;
    status.scrollIntoView({block:"nearest"});
  } finally {
    box.ariaBusy="false";
    if(button) button.disabled=false;
  }
}

function selectAirTab(panel) {
  if(panel==="podcasts" && !$("#music-dialog .episodes").children.length) podcasts();
  $$("#music-dialog [data-air-page]").forEach(el=>{el.hidden=el.dataset.airPage!==panel;});
  $$("#music-dialog [data-air-tab]").forEach(el=>el.setAttribute("aria-pressed",String(el.dataset.airTab===panel)));
}

function showMusic() {
  const m=App.snapshot.music;
  if (!m) return toast("Обновите сервер Vega до 0.6.0");
  const dialog=$("#music-dialog");
  const inputs=[["airplay","AirPlay","shairport-sync"],["dlna","DLNA","gmediarender"],["spotify","Spotify Connect","librespot"]].filter(([id])=>moduleEnabled(id));
  dialog.innerHTML=`
    <div class="card-head"><h2>Эфир</h2><button class="button small" data-action="music-close">Закрыть</button></div>
    ${m.active?`<div class="station"><strong>${esc(m.label)}</strong><button class="button small" data-action="music" data-op="stop">Остановить</button></div>`:""}
    <p id="music-error" class="form-error">${esc(m.error||"")}</p>
    <div class="air-tabs" role="group" aria-label="Эфир">
      ${[...(moduleEnabled("radio")?[["radio","radio","Радио"]]:[]),...(inputs.length?[["inputs","inputs","Входы"]]:[]),["timer","clock","Будильник"],...(m.podcasts!==undefined?[["podcasts","podcast","Подкасты"]]:[])].map(([id,glyph,label])=>`<button data-action="air-tab" data-air-tab="${id}">${icon(glyph)}${label}</button>`).join("")}
    </div>
    ${m.podcasts!==undefined?'<div data-air-page="podcasts"><p class="pod-status form-note" role="status"></p><div class="episodes"></div></div>':""}
    <div data-air-page="radio">
    <h3>Интернет-радио</h3>
    ${m.directory?`<details><summary>Каталог Radio Browser</summary>
      <p class="form-note">При поиске Vega отправит запрос в Radio Browser. Воспроизведение продолжится.</p>
      <label class="field"><span>Искать по</span><select id="radio-field"><option value="name">Названию</option><option value="tag">Жанру</option></select></label>
      <label class="field"><span>Название или жанр</span><input id="radio-query" maxlength="64" type="search" placeholder="Например, jazz"></label>
      <button class="button" data-action="radio-search">${icon("search")} Найти</button>
      <div id="radio-results" aria-live="polite"></div></details>`:""}
    ${m.stations.length?"":'<p class="form-note">Сохраните станцию для быстрого запуска.</p>'}
    ${m.stations.map(item=>`<div class="station">
      <button class="button" data-action="music" data-op="start" data-kind="radio" data-id="${esc(item.id)}" ${m.available.radio?"":"disabled"}>${icon("play")} ${esc(item.name)}</button>
      <button class="button small" data-action="music" data-op="remove" data-id="${esc(item.id)}" ${m.station_id===item.id?"disabled":""}>Убрать</button>
    </div>`).join("")}
    <details ${m.stations.length?"":"open"}><summary>Добавить станцию</summary>
      <label class="field"><span>Название</span><input id="station-name" maxlength="80"></label>
      <label class="field"><span>Прямая ссылка · MP3, AAC или Ogg</span><input id="station-url" type="url" autocomplete="off" placeholder="https://…"></label>
      <button class="button" data-action="music" data-op="add">Сохранить станцию</button>
    </details>
    ${m.available.radio?"":'<p class="form-note">Требуется FFmpeg с поддержкой Pulse.</p>'}
    </div><div data-air-page="inputs">
    <h3>Сетевые входы</h3>
    <p class="form-note">Выберите один вход. Очередь встанет на паузу. Приёмник доступен устройствам домашней сети до отключения.</p>
    <div class="form-row">${inputs.map(([kind,name,exe])=>`<button class="button small" data-action="music" data-op="start" data-kind="${kind}" ${m.available[kind]?"":"disabled"}>${name}${m.available[kind]?"":" · нет "+exe}</button>`).join("")}</div>
    </div><div data-air-page="timer">
    <h3>Будильник и история</h3>
    <label class="field"><span>Ежедневно по времени платы · ${esc(m.timezone)}</span>
      <input type="time" id="alarm" value="${esc(m.alarm)}"></label>
    <p class="form-note">Включит текущий трек с сохранённой громкостью, если выход свободен. Пустое время отключает будильник.</p>
    <button class="button small" data-action="music" data-op="clear-alarm">Очистить время</button>
    <label class="inline-check"><input id="scrobble" type="checkbox" ${m.scrobble?"checked":""}>Отправлять прослушивания в Nextcloud</label>
    <p class="form-note">${esc([m.alarm_status,m.scrobble_status].filter(Boolean).join(" · "))}</p>
    <button class="button primary" data-action="music" data-op="settings">Применить</button></div>`;
  selectAirTab(m.active && m.active!=="radio" ? "inputs" : $("#music-dialog [data-air-tab]").dataset.airTab);
  if (!dialog.open) dialog.showModal();
}

async function radioSearch(button) {
  const box=$("#radio-results");
  const body={action:"find_station",query:$("#radio-query").value.trim(),field:$("#radio-field").value};
  button.disabled=true;
  box.textContent="Ищем станции…";
  try {
    const data=await api("/api/music",{method:"POST",body});
    if(!box.isConnected) return;
    if(!data.items?.length) { box.textContent="Нет подходящих прямых потоков"; return; }
    box.innerHTML=data.items.map(row=>`<div class="station"><div><strong>${esc(row.name)}</strong>
      <div class="form-note">${esc(row.details)}</div></div>
      <button class="button small" data-action="music" data-op="save_station" data-id="${esc(row.id)}"
      ${row.saved?"disabled":""}>${row.saved?"Сохранено":"Сохранить"}</button></div>`).join("");
  } catch(error) { box.textContent=error.message; }
  finally {button.disabled=false;}
}

async function musicAction(button) {
  const dialog=$("#music-dialog");
  const {op:action,id,kind}=button.dataset;
  if (action==="remove" && !window.confirm("Удалить станцию из списка?")) return;
  if (action==="clear-alarm") { $("#alarm").value=""; return; }
  const body={action,id,kind};
  if (action==="add") Object.assign(body,{name:$("#station-name").value,url:$("#station-url").value});
  if (action==="settings") Object.assign(body,{alarm:$("#alarm").value,scrobble:$("#scrobble").checked});
  button.disabled=true;
  try {
    await api("/api/music",{method:"POST",body});
    applySnapshot(await api("/api/state"));
    if (action==="start" || action==="settings") {
      dialog.close();
      if (action==="start") showView("now",true);
      else toast("Настройки сохранены");
    } else if (dialog.open) showMusic();
  } catch (error) {
    if (!dialog.open) throw error;
    $("#music-error").textContent=error.message;
    $("#music-error").scrollIntoView({block:"nearest"});
  } finally { button.disabled=false; }
}

function webdavCard() {
  const d=App.playbackSettings?.webdav || {};
  if (!App.snapshot.webdav) return "";
  return `<section data-settings-panel="webdav" class="card">
    <div class="card-head"><div><h2>WebDAV</h2><p>Облачная папка · только чтение</p></div><span class="card-icon">${icon("cloud")}</span></div>
    <form id="dav-form" class="form-grid">
      <label class="field"><span>Адрес папки</span><input id="dav-url" type="url" required maxlength="2048" placeholder="https://cloud.example.org/dav/Music/" autocomplete="off" value="${esc(d.url||"")}"></label>
      <label class="field"><span>Пользователь</span><input id="dav-user" maxlength="2048" autocomplete="off" value="${esc(d.username||"")}"></label>
      <label class="field"><span>Пароль приложения</span><input id="dav-password" type="password" maxlength="2048" autocomplete="new-password" placeholder="${d.has_password?"Сохранён · оставьте пустым":"Для гостевого доступа не требуется"}"></label>
      <p class="form-note">Укажите конечный адрес WebDAV. Используйте HTTPS. При смене адреса или пользователя введите пароль заново.</p>
      <p id="dav-result" class="form-note" role="status">${d.configured?"Папка сохранена":""}</p>
      <button class="button primary" type="submit">Проверить и сохранить</button>
      ${d.configured?'<button type="button" class="button" data-action="dav-clear">Отключить WebDAV</button>':""}
    </form></section>`;
}

async function saveWebdav(clear=false) {
  if(clear && !await confirmModal("Отключить WebDAV?","Адрес и пароль будут удалены с платы. Записи в очереди сохранятся.","Отключить")) return;
  const form=$("#dav-form"), result=$("#dav-result");
  const body=clear?{}:{url:$("#dav-url").value.trim(),username:$("#dav-user").value.trim(),password:$("#dav-password").value};
  const fields=$$("input,button",form);
  fields.forEach(el=>el.disabled=true);
  result.textContent=clear?"Отключаем…":"Проверяем папку…";
  try {
    const data=await api("/api/settings/webdav"+(clear?"/clear":""),{method:"POST",body});
    $("#dav-password").value="";
    App.playbackSettings={...App.playbackSettings,webdav:data};
    App.settingsDirty=false;
    applySnapshot(await api("/api/state"));
    renderSettings();
    toast(clear?"WebDAV отключён":"Папка WebDAV подключена","success");
  } catch(error) {
    result.textContent=error.message;
    result.className="form-error";
  } finally { fields.forEach(el=>el.disabled=false); }
}

function sourceLevelsCard(levels) {
  if (!levels) return "";
  const names={nextcloud:"Nextcloud",smb:"SMB",usb:"USB",bluetooth:"Bluetooth",radio:"Интернет-радио",
    airplay:"AirPlay",dlna:"DLNA",spotify:"Spotify Connect"};
  if("podcast" in levels) names.podcast="Подкасты";
  if("webdav" in levels) names.webdav="WebDAV";
  if("yandex" in levels) names.yandex="Яндекс Музыка";
  return `<details class="hi-peq source-levels"><summary>Уровни источников</summary>
    <p class="form-note">Процент от общей громкости. При громкости 40% и уровне 75% выход составит 30%. Ноль отключает звук источника.</p>
    <div class="hi-fields">${Object.entries(names).filter(([id])=>moduleEnabled(id)).map(([source,name])=>`<label class="field"><span>${name} · %</span>
      <input type="number" step="1" min="0" max="100" required data-level="${source}" value="${esc(levels[source]??100)}"></label>`).join("")}</div>
    <button class="button small" data-action="hifi" data-op="levels">Применить уровни</button>
    </details>`;
}

function hifiCard(out) {
  const h=out.hifi;
  if (!h) return "";
  const modes=[["graphic","8 полос"],["parametric","Параметрический"],["direct","Прямой"]];
  const control=(key,label)=>`<label class="inline-check"><input id="hi-${key}" type="checkbox" ${h[key]?"checked":""}>${label}</label>`;
  return `<section class="card wide" data-settings-panel="hifi" id="hi-settings">
    <div class="card-head"><div><h2>Hi-Fi</h2><p>Обработка звука для всех источников</p></div><span class="card-icon">${icon("hifi")}</span></div>
    <div class="hi-fields">
      <label class="field"><span>Обработка</span><select id="hi-mode">${modes.map(([val,label])=>`<option value="${val}" ${h.mode===val?"selected":""}>${label}</option>`).join("")}</select></label>
      <label class="field"><span>Баланс · −100 Л / +100 П</span><input id="hi-balance" type="number" min="-100" max="100" value="${h.balance}"></label>
    </div>
    ${control("loudness",h.crossfeed===undefined?"Тонкомпенсация для тихого прослушивания":"Тонкомпенсация · уменьшается от 20 до 80% громкости")}
    ${h.crossfeed===undefined?"":control("crossfeed","Crossfeed для наушников · только в параметрическом режиме")}
    ${control("match_rate","Частота по файлу · приоритет над ручной частотой")}
    ${control("gapless","Предзагрузка · непрерывное воспроизведение")}
    <p class="form-note">В прямом режиме отключены EQ, баланс, тонкомпенсация и ReplayGain. Громкость и mute сохраняются. Побитовое совпадение не проверено.</p>
    <details class="hi-peq" ${h.mode==="parametric"?"open":""}><summary>Параметрические полосы</summary>
      ${h.bands.length===10 ? `<p class="form-note">20–20000 Гц · Q 0,1–10 · ±12 дБ. Нулевые полосы пропускаются.</p>
      <details class="peq-paste"><summary>Импорт AutoEQ</summary>
        <textarea id="peq-import" aria-label="Фильтры Equalizer APO" maxlength="8192" rows="4" placeholder="Filter 1: ON PK Fc 80 Hz Gain 2 dB Q 1"></textarea>
        <p class="form-note">${h.filter_types?"Фильтры PK, LS, HS, LSC и HSC с Q.":"Только фильтры PK."} Запас уровня Vega рассчитывает сама. Импорт заменит поля без изменения звука.</p>
        <button class="button small" data-action="peq-preview" data-op="import">Заполнить полосы</button>
      </details>` : ""}
      ${h.bands.map((band,i)=>`<div class="hi-fields peq-row">
        ${h.filter_types?`<label class="field peq-kind"><span>Полоса ${i+1}</span><select aria-label="Полоса ${i+1}, тип фильтра">${[["PK","Пик"],["LS","Полка НЧ"],["HS","Полка ВЧ"]].map(([key,title])=>`<option value="${key}" ${h.filter_types[i]===key?"selected":""}>${title} · ${key}</option>`).join("")}</select></label>`:""}
        ${band.map((value,j)=>`<label class="field"><span>${["Частота, Гц","Q","Усиление, дБ"][j]}</span><input type="number" step="any" value="${value}" aria-label="Полоса ${i+1}, ${["частота","добротность","усиление"][j]}"></label>`).join("")}</div>`).join("")}
      ${h.bands.length===10 ? `<button class="button small" data-action="peq-preview">Показать АЧХ</button>
       <div id="peq-plot" role="status"></div>` : ""}
    </details>
    <div class="form-row">
      <button class="button small" data-action="hifi" data-op="apply">Применить Hi-Fi</button>
      ${out.profiles?"":`<button class="button small" data-action="hifi" data-op="save" ${out.active?"":"disabled"}>Сохранить текущий профиль ЦАП</button>
      <button class="button small" data-action="hifi" data-op="restore" ${out.profile?"":"disabled"}>Загрузить профиль</button>`}
    </div>
    ${sourceLevelsCard(out.source_levels)}
    ${out.profiles?`<h3>Сравнение профилей ЦАПа</h3>${["A","B"].map(slot=>{
      const profile=out.profiles[slot];
      const mode=modes.find(([key])=>key===profile?.mode)?.[1];
      return `<div class="profile-slot">
        <span><strong>${slot}</strong> · ${profile?esc(mode||"Профиль"):"Свободно"}${profile?.matches?" · совпадает":""}</span>
        <button class="button small" data-action="hifi" data-op="save" data-slot="${slot}" ${out.active?"":"disabled"}>Сохранить ${slot}</button>
        <button class="button small" data-action="hifi" data-op="restore" data-slot="${slot}" ${profile&&!profile.matches?"":"disabled"}>Включить ${slot}</button>
      </div>`;
    }).join("")}`:""}
    <p class="form-note">Профиль сохраняет уже применённые настройки. Предзагрузка работает при последовательном воспроизведении с выключенным ReplayGain или в прямом режиме.</p>
  </section>`;
}

function peqTypes() {
  const types=$$(".peq-row select").map(el=>el.value);
  return types.length ? {filter_types:types} : {};
}

function peqValues() {
  return $$(".peq-row").map(row=>$$("input",row).map(el=>el.valueAsNumber));
}

async function previewPeq(importing) {
  const plot=$("#peq-plot");
  const body=importing?{text:$("#peq-import").value}:{bands:peqValues(),...peqTypes()};
  const inputs=$$(".peq-row input");
  const revision=()=>$$(".peq-row input,.peq-row select,#peq-import").map(el=>el.value).join("|");
  const before=revision();
  const result=await api("/api/output/hifi/preview",{method:"POST",body});
  if (!plot.isConnected || revision()!==before) return;
  if(importing) {
    inputs.forEach((el,i)=>el.value=result.bands[Math.floor(i/3)][i%3]);
    $$(".peq-row select").forEach((el,i)=>el.value=result.filter_types[i]);
    $("#hi-mode").value="parametric";
    App.settingsDirty=true;
    toast("Проверьте полосы и нажмите «Применить Hi-Fi»");
  }
  const span=Math.max(12,...result.curve.map(v=>Math.ceil(Math.abs(v))));
  const points=result.curve.map((v,i)=>`${i*2},${50-v*46/span}`).join(" ");
  plot.innerHTML=`<svg viewBox="0 0 300 119" role="img" aria-label="АЧХ параметрических фильтров">
    <path d="M0 4H300 M0 50H300 M0 96H300 M100 4V96 M200 4V96" fill="none" stroke="#384449"/>
    <polyline fill="none" stroke="#8ee9dc" stroke-width="2" points="${esc(points)}"/>
    <g fill="#b9c9cc" font-size="10"><text x="0" y="113">20 Гц</text><text x="92" y="113">200</text><text x="194" y="113">2k</text><text x="265" y="113">20 кГц</text></g></svg>
    <p class="form-note">Расчёт при 48 кГц · ±${span} дБ · запас ${Number(result.headroom).toFixed(1)} дБ. Без тонкомпенсации.</p>`;
}

async function changeHifi(action,slot) {
  const body={action,uid:App.snapshot.output.active?.uid,slot};
  if (slot && action==="save" && App.snapshot.output.profiles?.[slot] &&
      !await confirmModal(`Заменить профиль ${slot}?`,"Сохранятся уже применённые настройки этого ЦАПа.","Заменить")) return;
  if (action==="levels") {
    const fields=$$("#hi-settings [data-level]");
    if (fields.some(input=>!input.reportValidity())) return;
    body.levels=Object.fromEntries(fields.map(input=>[input.dataset.level,input.valueAsNumber]));
  }
  if (action==="apply") {
    body.options={mode:$("#hi-mode").value,balance:$("#hi-balance").valueAsNumber,
      loudness:$("#hi-loudness").checked,match_rate:$("#hi-match_rate").checked,
      gapless:$("#hi-gapless").checked,bands:peqValues(),...peqTypes()};
    if ($("#hi-crossfeed")) body.options.crossfeed=$("#hi-crossfeed").checked;
  }
  App.snapshot.output=await api("/api/output/hifi",{method:"POST",body});
  App.settingsDirty=false;
  await loadSettingsData();
  toast(action==="save"?"Профиль сохранён":"Настройки применены");
}

function dacModeText(out) {
  const fmt = out.format || {};
  if (fmt.actual_label) return fmt.actual_label;
  if (!out.active) return "Подключите USB-ЦАП";
  if (["idle", "suspended"].includes(out.active.state)) return "ЦАП в ожидании · запустите воспроизведение";
  return [fmt.actual_format, fmt.actual_rate ? (fmt.actual_rate / 1000).toLocaleString("ru") + " кГц" : ""]
    .filter(Boolean).join(" · ") || "Текущий режим ЦАПа недоступен";
}

async function manage(panel) {
  const d=$("#manage-dialog"), updates=panel==="updates";
  const data=await api(updates?"/api/update":"/api/modules");
  const title={modules:"Модули",updates:"Обновления",system:"Система и копии"}[panel];
  const key=(op,label,disabled=false)=>`<button class="button" data-manage="${op}" ${disabled?"disabled":""}>${esc(label)}</button>`;
  let body="",latest="",plan=null;
  if (updates) {
    const stages={pending:"В очереди",download:"Загрузка",verify:"Проверка подписи",trial:"Проверка запуска",installed:"Установлено",failed:"Ошибка обновления",rollback:"Возврат к предыдущей версии",packages:"Проверка зависимостей","rollback-running":"Восстановление файлов"};
    body=`<h3 class="eyebrow">Проигрыватель</h3><p>Установлена Vega ${esc(data.current)}</p>
      ${data.system?"<p>Обновляются сервер, Web и системные службы Vega. Перед установкой остановите музыку.</p>":""}
      ${data.job?`<div class="module-job" role="log"><strong>${esc(stages[data.job.stage]||"Статус неизвестен")} · ${esc(data.job.target)}</strong>
        ${["pending","download","verify","packages","trial","rollback-running"].includes(data.job.stage)?'<progress aria-label="Обновление Vega"></progress><p>Обновляем статус каждые 4 секунды. При перезапуске связь временно пропадёт.</p>':""}
        ${data.job.stage==="rollback"?"<p>Новая версия не запустилась. Восстановлены прежние файлы.</p>":""}</div>`:""}
      ${data.trusted?"":"<p>Для первого запуска OTA установите подписанный выпуск RC19 с ключом проверки.</p>"}
      <label class="inline-check"><input type="checkbox" id="include-rc"> Включая тестовые версии RC</label>
      ${key("check","Проверить на GitHub")}<div id="release-result"></div>
      ${data.local?key("local","Установить локальный пакет"):""}${key("refresh","Обновить статус")}
      ${data.history?.length?'<h3 class="eyebrow">История обновлений</h3>'+data.history.map(row=>'<p>'+esc(row.previous)+' → '+esc(row.target)+' · '+esc(new Date(row.time*1000).toLocaleString("ru-RU"))+'</p>').join(""):""}
      ${data.rollback?'<label class="field">Пароль Vega для отката<input id="rollback-password" type="password" autocomplete="current-password"></label>'+key("rollback","Вернуть "+data.rollback):""}
      <h3 class="eyebrow">Android</h3>${data.android?'<a class="button" download href="/api/android/vega-109-android.apk">Скачать пульт с Vega</a>':""}<p>Первую версию пульта ru.vega109.app установите из <a href="https://github.com/Benya9669/Vega109/releases" target="_blank" rel="noopener noreferrer">выпусков GitHub</a>. Следующие обновления доступны в пульте.</p>`;
  } else if (panel==="modules") {
    body=`<p>${data.managed?"Остановите воспроизведение перед применением. Vega перезапустится. Настройки и очередь сохранятся.":"Для управления выполните полную установку RC18 на плате."}</p>`;
    if(data.job) body='<div class="module-job" aria-live="polite">'+esc(data.job.message)+'</div>'+body;
    for (const group of new Set(data.items.map(x=>x.group))) {
      const rows=data.items.filter(x=>x.group===group);
      body+=`<h3 class="eyebrow">${esc(group)}</h3>`+rows.map(x=>{
        const state=x.pending?"Недоступен":!x.installed?"Не установлен":x.enabled?"Включён":"Выключен";
        const label=`<span>${esc(x.title)}<small>${esc([state,x.reason].filter(Boolean).join(" · "))}</small></span>`;
        if(x.installable) return `<div class="module-line">${label}
          <button class="button small" data-manage="plan" data-id="${esc(x.id)}" aria-label="Установить ${esc(x.title)}"
            ${data.job?.busy?"disabled":""}>Установить</button></div>`;
        return `<label class="module-line">${label}
          <input type="checkbox" role="switch" data-module="${esc(x.id)}" ${x.enabled?"checked":""}
          ${data.job?.busy||!data.managed||!x.installed||x.locked?"disabled":""}></label>`;
      }).join("");
    }
    body+='<div class="manage-apply">'+key("save","Применить и перезапустить",true)+'</div>';
  } else {
    body=`<p>Копия настроек звука включает эквалайзер и профили ЦАП. Пароли, очередь и текущая громкость в неё не входят.</p>
      ${key("export","Скачать настройки звука")}
      ${data.managed?`<label class="field">Восстановить из JSON<input type="file" id="sound-file" accept=".json,application/json"></label>
      ${key("import","Восстановить и перезапустить")}${key("restart","Перезапустить Vega")}`:""}
      ${data.managed&&data.power?`<label class="field">Пароль Vega<input id="power-password" type="password" autocomplete="current-password"></label>
      ${key("reboot","Перезагрузить плату")}${key("poweroff","Выключить плату")}`:""}`;
  }
  d.innerHTML=`<div class="card-head"><h2>${title}</h2>${key("close","Закрыть")}</div>${body}<p role="status" aria-live="polite"></p>`;
  const message=d.querySelector("[role=status]");
  const changes=()=>Object.fromEntries([...d.querySelectorAll("[data-module]:enabled")].filter(el=>el.checked!==el.defaultChecked).map(el=>[el.dataset.module,el.checked]));
  d.onchange=event=>{
    if(panel==="modules" && event.target.matches("[data-module]")) {
      const field=event.target;
      const status=field.closest("label").querySelector("small");
      status.dataset.saved ??= status.textContent;
      status.textContent=field.checked===field.defaultChecked?status.dataset.saved:
        field.checked?"Включится после применения":"Выключится после применения";
      d.querySelector("[data-manage=save]").disabled=!Object.keys(changes()).length;
    }
    if(updates && event.target.id==="include-rc") $("#release-result").replaceChildren();
  };
  d.onclick=async event=>{
    const button=event.target.closest("[data-manage]");
    if(!button || button.disabled) return;
    const op=button.dataset.manage;
    if(op==="close") return d.close();
    button.disabled=true;
    message.textContent="";
    try {
      if(op==="refresh") return await manage(panel);
      if(op==="plan") {
        if(Object.keys(changes()).length) throw new Error("Сначала примените или отмените изменения переключателей.");
        const module=button.dataset.id;
        plan=await api("/api/modules",{method:"POST",body:{action:"plan",module}});
        if(!button.isConnected||!d.open) return;
        const name=data.items.find(x=>x.id===module).title;
        const content=document.createElement("section");
        content.className="module-plan";
        content.innerHTML=`<h3>${esc(name)}</h3><p>${esc(plan.note)}</p>
          <h3 class="eyebrow">Пакеты APT</h3><ul>${plan.packages.map(p=>"<li>"+esc(p)+"</li>").join("")}</ul>
          <p>APT добавит также необходимые зависимости. Потребуется интернет. Остановите музыку. После установки Vega перезапустится.</p>
          <label class="field">Пароль Vega<input id="install-password" type="password" autocomplete="current-password"></label>
          ${key("add","Установить и включить")}${key("refresh","Отмена")}`;
        d.replaceChildren(d.querySelector(".card-head"),content,message);
        d.scrollTop=0;
        return;
      }
      if(op==="add" && plan) {
        const input=$("#install-password");
        const password=input.value;
        input.value="";
        if(!password) throw new Error("Введите пароль Vega");
        await api("/api/modules",{method:"POST",body:{action:"install",module:plan.module,ticket:plan.ticket,password}});
        if(!d.open||!button.isConnected) return;
        plan=null;
        button.textContent="Установка запущена";
        return await manage(panel);
      }
      if(op==="check") {
        const result=$("#release-result");
        const testing=$("#include-rc").checked;
        result.textContent="Проверяем выпуски…";
        const release=await api("/api/update",{method:"POST",body:{action:"check",testing}});
        if(testing!==$("#include-rc").checked) return;
        latest=release.latest;
        result.innerHTML=latest?(release.system?'<label class="field">Пароль Vega<input id="ota-password" type="password" autocomplete="current-password"></label>':"")+
          key("install","Установить "+latest,!release.trusted):"Новых подписанных версий нет";
        return;
      }
      if(op==="export") {
        const settings=await api("/api/preferences");
        const a=document.createElement("a");
        a.href=URL.createObjectURL(new Blob([JSON.stringify(settings,null,2)],{type:"application/json"}));
        a.download="vega-audio.json"; a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),1000);
        return;
      }
      let path="/api/modules", request={action:op};
      const power=op==="poweroff"||op==="reboot";
      if(power) request.password=$("#power-password").value;
      if(op==="save") request={action:"modules",previous:data.disabled,changes:changes()};
      if(op==="import") {
        const file=$("#sound-file").files[0];
        if(!file||file.size>262144) throw new Error("Выберите JSON до 256 КБ");
        path="/api/preferences"; request=JSON.parse(await file.text());
      }
      if(updates) {
        path="/api/update"; request=op==="local"?{}:{action:"install",version:latest};
        const password=$("#ota-password");
        if(op==="rollback") {
          const field=$("#rollback-password");
          if(!field.value) throw new Error("Введите пароль Vega для отката");
          request={action:"rollback",version:data.rollback,password:field.value};
          field.value="";
        }
        if(op==="install" && password) {
          if(!password.value) throw new Error("Введите пароль Vega");
          request={action:"system",version:latest,password:password.value};
          password.value="";
        }
      }
      if(!window.confirm(button.textContent+"?"+(power?"":" Служба Vega перезапустится."))) return;
      await api(path,{method:"POST",body:request});
      if(updates && d.open && button.isConnected) return await manage(panel);
      d.close();
      toast(updates?"Проверяйте статус в разделе «Обновления».":power?"Команда отправлена":"Настройки приняты. Vega перезапускается.");
    } catch(e) {
      if(op==="check") $("#release-result").replaceChildren();
      message.textContent=e.message; message.scrollIntoView({block:"nearest"});
    } finally { button.disabled=false; }
  };
  let timer;
  if(updates && data.job?.system && ["pending","download","verify","packages","trial","rollback-running"].includes(data.job.stage)) {
    const refresh=async()=>{
      if(!d.open||!message.isConnected) return;
      try {
        const state=await api("/api/update");
        if(!d.open||!message.isConnected) return;
        if(state.job?.stage!==data.job.stage) {
          if(state.job?.stage==="installed" && state.current!==App.snapshot.version) {
            location.reload();
            return;
          }
          return await manage(panel);
        }
      } catch { message.textContent="Ожидаем подключения к Vega…"; }
      timer=setTimeout(refresh,4000);
    };
    timer=setTimeout(refresh,4000);
  }
  if(panel==="modules" && data.job?.busy) {
    const poll=async()=>{
      if(!d.open||!message.isConnected) return;
      try {
        const result=await api("/api/modules");
        if(!d.open||!message.isConnected) return;
        if(!result.job?.busy) return await manage(panel);
        d.querySelector(".module-job").textContent=result.job.message;
      } catch {
        if(!message.isConnected) return;
        d.querySelector(".module-job").textContent="Ждём подключения к Vega…";
      }
      timer=setTimeout(poll,3000);
    };
    timer=setTimeout(poll,3000);
  }
  d.onclose=()=>{clearTimeout(timer);d.replaceChildren();};
  if(!d.open) d.showModal();
  d.scrollTop=0;
}

const settingsGroups = [
  ["device", "Первый запуск", [["guide","diagnostic","Быстрая настройка"]]],
  ["device", "Звук", [["dac","usb","USB-ЦАП"],["hifi","hifi","Hi-Fi"],["eq","eq","Эквалайзер"]]],
  ["sources", "Источники", [["bt","bt","Bluetooth"],["music","radio","Эфир"],["cloud","cloud","Nextcloud Music"],["yandex","cloud","Яндекс Музыка"],["smb","folder","SMB / NAS"],["webdav","cloud","WebDAV"]]],
  ["device", "Интерфейс", [["display","display","Экран плеера"]]],
  ["system", "Система", [["modules","inputs","Модули"],["updates","link","Обновления"],["system","diagnostic","Система и копии"],["access","lock","Доступ"],["integrations","link","Интеграции"],["diagnostics","diagnostic","Диагностика"]]],
];

function setupGuide() {
  const d=$("#manage-dialog"), s=App.snapshot;
  const steps=[["dac","1. Подключите USB-ЦАП",s.output.active?.description||"Проверьте кабель и выберите выход"],
    ["modules","2. Выберите источники","Включите нужные модули, затем настройте их в разделе «Источники»"],
    ["diagnostics","3. Проверьте звук","Запустите музыку на небольшой громкости и проверьте путь сигнала"]];
  d.innerHTML='<div class="card-head"><h2>Быстрая настройка</h2><button class="button" data-guide="close">Закрыть</button></div>'+
    steps.map(([id,title,tip])=>'<button class="setting-row" data-guide="'+id+'"><span><strong>'+title+
      '</strong><small>'+esc(tip)+'</small></span>'+icon("chevron")+'</button>').join("");
  d.onchange=null;
  d.onclick=event=>{
    const item=event.target.closest("[data-guide]");
    if(!item) return;
    d.close();
    const id=item.dataset.guide;
    if(id==="modules") manage(id).catch(e=>toast(e.message));
    else if(id!=="close") openPanel(id);
  };
  d.showModal();
}

function settingsIndex(s) {
  const bt=s.bluetooth, out=s.output;
  const hints={
    guide:"Выход, источник и проверка звука",
    dac: out.active?.description || "Подключите USB-ЦАП",
    hifi: ({direct:"Прямой выход",graphic:"Графический эквалайзер",parametric:"Параметрический эквалайзер"})[out.hifi?.mode] || "Обработка звука",
    eq: out.equalizer?.active?"8 полос · включён":"8 полос и пресеты",
    bt: [bt.connected_device?.name || (bt.connected?"Подключено":"Сопряжение и кодеки"), bluetoothCodecLabel(bt.codec)].filter(Boolean).join(" · "),
    music:s.music?.active?s.music.label:"Радио, подкасты, входы и будильник",
    yandex:s.yandex?.configured?"Подключено · открыть музыку":"Войти по коду устройства",
    cloud:s.nextcloud.configured?(s.nextcloud.status==="online"?"Подключено":"Проверить подключение"):"Настроить подключение",
    webdav:!s.webdav?.configured?"Облачная папка":s.webdav.status==="online"?"Подключено":s.webdav.status==="error"?"Проверить подключение":"Папка сохранена",
    smb:s.smb?.mounted?"Подключено":"Сетевая папка",
    display:"Подсветка, затухание и ночной режим",
    modules:"Выбор источников и служб",updates:"Версия и выпуски GitHub",system:"Настройки звука и перезапуск",
    access:"Пароль и выход",integrations:"Home Assistant и индексация",diagnostics:"Состояние и отчёт",
  };
  const columns = {device:[], sources:[], system:[]};
  for (const [column, group, items] of settingsGroups) {
    const visible = items.filter(([id]) => moduleEnabled(id) && (id !== "webdav" || s.webdav));
    if (!visible.length) continue;
    columns[column].push(`<div><h2 class="eyebrow">${group}</h2><div class="setting-list">${visible.map(([id,glyph,label])=>`
      <button class="setting-row" data-action="${id==="yandex"?"yandex":id==="music"?"music-open":["modules","system","updates"].includes(id)?"manage":"settings-open"}" data-panel="${id}">
        <span class="card-icon">${icon(glyph)}</span><span><strong>${label}</strong><small>${esc(hints[id])}</small></span>${icon("chevron")}
      </button>`).join("")}</div></div>`);
  }
  return `<nav id="settings-index" aria-label="Разделы настроек">${Object.entries(columns)
    .filter(([,groups]) => groups.length)
    .map(([name,groups]) => `<div class="settings-column settings-${name}">${groups.join("")}</div>`).join("")}</nav>`;
}

function openPanel(id, focus=true) {
  const cards=$$("#settings-content [data-settings-panel]");
  const chosen=moduleEnabled(id)&&cards.find(card=>card.dataset.settingsPanel===id);
  if(focus && chosen) App.directoryScroll=window.scrollY;
  App.panel=chosen?id:"";
  for(const card of cards) card.hidden=card!==chosen;
  const index=$("#settings-index");
  if(!index) return;
  index.hidden=!!chosen;
  $("#settings-back").hidden=!chosen;
  if(focus) {
    if(chosen) {
      App.lastPanel=id;
    }
    const target=chosen?$("#settings-back"):index.querySelector(`[data-panel="${App.lastPanel}"]`);
    target?.focus({preventScroll:true});
    window.scrollTo(0,chosen ? 0 : App.directoryScroll || 0);
  }
}

function renderSettings() {
  const s = App.snapshot;
  const host = $("#settings-content");
  if (!s || !host) return;
  const out = s.output;
  const bt = s.bluetooth;
  const nc = s.nextcloud;
  const ncSettings = App.ncSettings || {};
  const smb = s.smb || {};
  const smbSettings = App.smbSettings || smb;
  const smbVersionList = [["", "Авто"], ["3.1.1", "SMB 3.1.1"], ["3.0", "SMB 3.0"], ["2.1", "SMB 2.1"], ["2.0", "SMB 2.0"], ["1.0", "SMB 1.0"]];
  const smbVersionOptions = smbVersionList.map(([value, label]) => `<option value="${value}" ${(smbSettings.version || "") === value ? "selected" : ""}>${label}</option>`).join("");
  const devices = out.devices || [];
  const active = out.active;
  const preferred = out.preferred_uid || "";
  const fmt = out.format || {};
  const eq = out.equalizer || { gains: [], bands: [] };
  const modeKey = JSON.stringify([active?.uid, fmt.requested_format, fmt.requested_rate]);
  const keepDraft = $("#dac-format")?.dataset.modeKey === modeKey;
  const fmtValue = keepDraft ? $("#dac-format").value : fmt.requested_format || "auto";
  const rateValue = keepDraft ? $("#dac-rate").value : String(fmt.requested_rate || 0);
  const formatOptions = [
    ["auto", "Авто"],
    ["S16_LE", "16 бит — S16_LE"],
    ["S24_3LE", "24 бит — S24_3LE"],
    ["S24_LE", "24 бит в 32 — S24_LE"],
    ["S32_LE", "32 бит — S32_LE"],
    ["F32_LE", "32-bit float — F32_LE"],
  ].map(([value, label]) => `<option value="${value}" ${fmtValue === value ? "selected" : ""}>${label}</option>`).join("");
  const rateOptions = [
    [0, "Авто"], [44100, "44,1 кГц"], [48000, "48 кГц"], [88200, "88,2 кГц"],
    [96000, "96 кГц"], [176400, "176,4 кГц"], [192000, "192 кГц"],
  ].map(([value, label]) => `<option value="${value}" ${rateValue === String(value) ? "selected" : ""}>${label}</option>`).join("");
  const eqGains = Array.isArray(eq.gains) ? eq.gains : [];
  const eqBands = Array.isArray(eq.bands) && eq.bands.length ? eq.bands : [63, 160, 400, 1000, 2500, 6300, 12000, 16000];
  const eqSliders = eqBands.map((freq, index) => {
    const value = Number(eqGains[index] || 0);
    const label = Number.isInteger(freq) ? String(freq) : String(freq);
    return `<label class="eq-band">
      <span class="eq-gain" id="eq-val-${index}">${value > 0 ? "+" : ""}${value.toFixed(1)}</span>
      <input class="eq-range" type="range" min="-12" max="12" step="0.5" value="${value}" data-eq-band="${index}" aria-label="${label} Гц">
      <span class="eq-freq">${label}<small>Гц</small></span>
    </label>`;
  }).join("");
  const eqHint = eq.error
    ? `Эквалайзер недоступен: ${esc(eq.error)}`
    : active
      ? (eq.active ? "8-полосный LADSPA-эквалайзер включён в общий выход" : "Эквалайзер не загружен — звук идёт напрямую")
      : "Настройки сохранятся и применятся при подключении USB-ЦАП";
  const dacOptions = devices.map((dac) => `<option value="${esc(dac.uid)}" ${dac.uid === preferred ? "selected" : ""}>${esc(dac.description)}${dac.serial ? ` · ${esc(dac.serial)}` : ""}</option>`).join("");
  const btDevices = (bt.devices || []).map((device) => `
    <div class="bt-device">
      <span class="bt-device-icon">${icon("bt")}</span>
      <span class="bt-device-main"><strong>${esc(device.name || device.address)}</strong>
        <small>${esc(device.address)}${device.connected ? " · подключён" : device.paired ? " · сопряжён" : ""}${device.battery != null ? ` · ${device.battery}%` : ""}</small>
      </span>
      <span class="bt-device-actions">
        ${device.connected
          ? `<button class="button ghost small" data-action="bt-disconnect" data-address="${esc(device.address)}">Отключить</button>`
          : `<button class="button ghost small" data-action="bt-connect" data-address="${esc(device.address)}">Подключить</button>`}
        <button class="button ghost small danger" data-action="bt-forget" data-address="${esc(device.address)}">Забыть</button>
      </span>
    </div>`).join("");
  const ncStatus = nc.configured
    ? `<span class="status-dot ${nc.status === "online" ? "online" : nc.status === "offline" ? "offline" : ""}"></span>
       <span>${nc.status === "online" ? "Подключено" : nc.status === "offline" ? "Нет связи" : "Проверяется"}${nc.server ? ` · ${esc(nc.server)}` : ""}${nc.version ? ` ${esc(nc.version)}` : ""}</span>`
    : `<span class="status-dot"></span><span>Не подключено</span>`;
  const ncError = nc.error
    ? `<p class="form-error" style="margin-top:12px">${esc(nc.error)}</p>`
    : "";
  const smbError = smbSettings.error
    ? `<p class="form-error" style="margin-top:12px">${esc(smbSettings.error)}</p>`
    : "";
  const androidApp = typeof window.VegaAndroid !== "undefined";
  const smbStatus = smbSettings.configured
    ? `<span class="status-dot ${smbSettings.status === "online" ? "online" : smbSettings.status === "error" ? "offline" : ""}"></span>
       <span>${smbSettings.status === "online" ? `Шара подключена${smbSettings.active_version ? ` · SMB ${esc(smbSettings.active_version)}` : " · SMB авто"}` : smbSettings.status === "error" ? "Ошибка подключения" : smbSettings.status === "mounting" ? "Монтируется" : "Не подключена"}</span>`
    : `<span class="status-dot"></span><span>Не подключена</span>`;
  const preferredWarning = out.preferred_missing
    ? `<p class="form-note" style="color:#e7c088;margin-top:8px">Закреплённый ЦАП не найден. Звук идёт на резервный выход.</p>` : "";
  const routeWarning = out.route_error
    ? `<p class="form-note" style="color:#edb3a6;margin-top:8px">${esc(out.route_error)}</p>` : "";
  const avrcp = bt.avrcp && bt.avrcp.available
    ? `<div class="status-line"><span class="status-dot online"></span><span id="avrcp-title">AVRCP доступен${bt.avrcp.track && bt.avrcp.track.title ? ` · ${esc(bt.avrcp.track.title)}` : ""}</span></div>`
    : "";
  const btError = bt.error ? `<p class="form-error" style="margin:10px 0 0">${esc(bt.error)}</p>` : "";
  const rg = App.playbackSettings ? App.playbackSettings.replaygain : "off";
  const autoResume = App.playbackSettings ? App.playbackSettings.auto_resume_nextcloud : true;
  const keyPlaceholder = ncSettings.has_key ? "Ключ сохранён — оставьте пустым" : "API-ключ из Music → Настройки";
  host.innerHTML = `${settingsIndex(s)}<button id="settings-back" class="button ghost small" data-action="settings-back">${icon("back")} Все настройки</button><div class="settings-grid">
    <section data-settings-panel="dac" class="card wide">
      <div class="card-head">
        <div><h2>Выход и USB-ЦАП</h2><p>Один физический выход для Nextcloud и Bluetooth</p></div>
        <span class="card-icon">${icon("dac")}</span>
      </div>
      <div class="form-grid">
        <div class="choice">
          <input type="radio" name="outmode" value="auto" id="out-auto" ${out.mode === "auto" ? "checked" : ""}>
          <label for="out-auto" style="flex:1;cursor:pointer">Авто <span class="device-sub">— новый подключённый USB-ЦАП становится активным</span></label>
        </div>
        <div class="choice choice-control">
          <input type="radio" name="outmode" value="pinned" id="out-pinned" ${out.mode === "pinned" ? "checked" : ""}>
          <label for="out-pinned" style="cursor:pointer">Закрепить ЦАП</label>
          <select id="preferred-dac" class="select" ${devices.length ? "" : "disabled"}>${dacOptions || `<option>Нет USB-ЦАП</option>`}</select>
        </div>
        <div class="form-row">
          <button class="button small" data-action="output-apply">Применить</button>
          <button class="button ghost small" data-action="refresh-dac">${icon("refresh")} Обновить список</button>
        </div>
        <p class="form-note">${active ? `Сейчас: <strong style="color:var(--text-dim)">${esc(active.description)}</strong>${out.mode === "auto" ? " · выбран автоматически" : " · закреплён"}` : "Сейчас USB-ЦАП не подключён."}</p>
        ${preferredWarning}${routeWarning}
        <div class="divider"></div>
        <div class="form-grid">
          <div class="form-row">
            <label class="field"><span>Битность ЦАПа</span>
              <select id="dac-format" data-mode-key="${esc(modeKey)}">${formatOptions}</select>
            </label>
            <label class="field"><span>Дискретизация ЦАПа</span>
              <select id="dac-rate">${rateOptions}</select>
            </label>
          </div>
          <div class="form-row">
            <button class="button small" data-action="dac-format-apply">Применить формат</button>
            <span id="dac-live-mode" class="form-note" role="status" style="margin:0;align-self:center">${esc(dacModeText(out))}</span>
          </div>
          <p class="form-note">Формат применяется к USB-ЦАПу. Неподдерживаемый режим откатывается в «Авто».</p>
          ${fmt.error ? `<p class="form-error">${esc(fmt.error)}</p>` : ""}
        </div>
        <div class="divider"></div>
        <div class="test-row">
          <strong>Проверка каналов</strong>
          <button class="button ghost small" data-action="test-left" ${active ? "" : "disabled"}>Левый</button>
          <button class="button ghost small" data-action="test-right" ${active ? "" : "disabled"}>Правый</button>
          <span class="form-note" style="margin:0">Тихо? Проверьте громкость и mute.</span>
        </div>
      </div>
    </section>

    
    ${hifiCard(out)}
    <section data-settings-panel="eq" class="card wide">
      <div class="card-head">
        <div><h2>Эквалайзер</h2><p>${out.hifi && out.hifi.mode!=="graphic"?"8 полос · сейчас отключён":"8 полос · общий для Nextcloud и Bluetooth"}</p></div>
        <span class="card-icon">${icon("eq")}</span>
      </div>
      <div class="eq-bands">${eqSliders}</div>
      <div class="utility presets">
        <button data-action="preset" data-values="0,-1,-3,-4,-4,-3,-2,-1">Бас</button>
        <button data-action="preset" data-values="-5,-4,-2,0,0,-1,-3,-4">Вокал</button>
        <button data-action="preset" data-values="-6,-4,-2,0,-1,-3,-5,-6">Ночь</button>
      </div>
      <label class="field"><span>Предел громкости, %</span><input id="max-volume" type="number" min="1" max="100" value="${s.volume.max||100}"></label>
      <button class="button small" data-action="apply-limit">Применить предел</button>
      <div class="eq-footer">
        <p class="form-note" style="margin:0">${eqHint}</p>
        <button class="button ghost small" data-action="eq-reset">Сбросить в 0</button>
      </div>
    </section>

    <section data-settings-panel="bt" class="card">
      <div class="card-head">
        <div><h2>Bluetooth</h2><p>Приёмник A2DP: ${esc(bt.name)}</p></div>
        <span class="card-icon">${icon("bt")}</span>
      </div>
      <div class="status-line"><span class="status-dot ${bt.connected ? "online" : ""}"></span><span>${bt.connected ? (bt.streaming ? "Телефон передаёт звук" : "Телефон подключён") : "Телефон не подключён"}</span></div>
      <p class="form-note" id="bt-codec-status">${esc(bluetoothCodecStatus(bt))}</p>
      <p class="form-note" id="bt-art-status">${esc(artworkStatus(bt))}</p>
      ${bt.codec_options?`<div class="codec-choice">
        <label class="field"><span>Кодек при подключении</span><select id="bt-codec">
        ${["auto",...bt.codec_options].map(c=>`<option value="${esc(c)}" ${bt.codec_policy===c?"selected":""}>${esc(c==="auto"?"Авто":bluetoothCodecLabel(c))}</option>`).join("")}</select></label>
        <button class="button small" data-action="codec-apply">Применить кодек</button></div>
        <p class="form-note">В режиме «Авто» выбор делает источник. При ручном выборе остаётся резервный SBC. Смена прервёт звук, может понадобиться переподключение.</p>`:""}
      <p class="form-note" id="bt-health">${esc(btStatus(bt))}</p>
      <label class="inline-check"><input id="bt-recovery" type="checkbox" ${bt.auto_reconnect?"checked":""}>Восстанавливать BT при сбое входа или выхода</label>
      <label class="field"><span>Подключить при запуске</span><select id="bt-startup"><option value="">Не подключать</option>
      ${bt.devices.filter(d=>d.paired&&d.trusted).map(d=>`<option value="${esc(d.address)}" ${bt.startup===d.address?"selected":""}>${esc(d.name)}</option>`).join("")}</select></label>
      <button class="button small" data-action="bt-options">Сохранить Bluetooth</button>
      ${btError}
      <p class="form-note" id="bt-pair-countdown" style="margin:10px 0">${bt.pairing_until ? "Окно сопряжения открыто" : "Сопряжение выключено"}</p>
      <div class="form-row">
        <button class="button primary small" data-action="bt-pair">Подключить телефон</button>
        ${bt.pairing_until ? `<button class="button ghost small" data-action="bt-end-pair">Закрыть окно</button>` : ""}
      </div>
      <div class="divider"></div>
      ${avrcp}
      ${btDevices || `<p class="form-note">Сопряжённых телефонов пока нет. Нажмите «Подключить телефон» и выберите VEGA-109 BT на телефоне.</p>`}
    </section>

    <section data-settings-panel="cloud" class="card">
      <div class="card-head">
        <div><h2>Nextcloud Music</h2><p>Subsonic / OpenSubsonic API</p></div>
        <span class="card-icon">${icon("cloud")}</span>
      </div>
      <div class="status-line">${ncStatus}</div>
      ${ncError}
      <form id="nc-form" class="form-grid" style="margin-top:16px">
        <label class="field"><span>URL Subsonic</span>
          <input id="nc-url" type="url" inputmode="url" placeholder="https://cloud.example.ru/index.php/apps/music/subsonic" value="${esc(ncSettings.url || "")}" autocomplete="off">
        </label>
        <label class="field"><span>API-ключ Music</span>
          <input id="nc-key" type="password" placeholder="${esc(keyPlaceholder)}" autocomplete="new-password">
        </label>
        <label class="field"><span>Имя пользователя (для старых версий Music)</span>
          <input id="nc-user" type="text" placeholder="Необязательно" value="${esc(ncSettings.username || "")}" autocomplete="username">
        </label>
        <p class="form-note">Основной пароль Nextcloud не нужен. Ключ хранится только на Веге.</p>
        <div class="form-row">
          <button class="button small" type="button" data-action="nc-test">Проверить подключение</button>
          <button class="button primary small" type="submit">Сохранить</button>
        </div>
        <p id="nc-test-result" class="form-note" style="margin:0"></p>
      </form>
      <div class="divider"></div>
      <div class="form-grid">
        <label class="field"><span>ReplayGain</span>
          <select id="replaygain-select">
            <option value="off" ${rg === "off" ? "selected" : ""}>Выключен</option>
            <option value="track" ${rg === "track" ? "selected" : ""}>По треку</option>
            <option value="album" ${rg === "album" ? "selected" : ""}>По альбому</option>
          </select>
        </label>
        <label class="inline-check"><input id="auto-resume" type="checkbox" ${autoResume ? "checked" : ""}> Автоматически возвращаться к Nextcloud после Bluetooth</label>
      </div>
    </section>

    ${webdavCard()}
    <section data-settings-panel="smb" class="card">
      <div class="card-head">
        <div><h2>SMB-библиотека</h2><p>Вторая библиотека на сетевой шаре</p></div>
        <span class="card-icon">${icon("smb")}</span>
      </div>
      <div class="status-line">${smbStatus}</div>
      ${smbError}
      <form id="smb-form" class="form-grid" style="margin-top:16px">
        <label class="field"><span>SMB-ссылка</span>
          <input id="smb-url" type="text" inputmode="url" placeholder="smb://nas.local/music" value="${esc(smbSettings.url || "")}" autocomplete="off">
        </label>
        <label class="field"><span>Версия SMB</span>
          <select id="smb-version">${smbVersionOptions}</select>
        </label>
        <div class="form-row">
          <label class="field"><span>Пользователь</span>
            <input id="smb-user" type="text" placeholder="Необязательно" value="${esc(smbSettings.username || "")}" autocomplete="username">
          </label>
          <label class="field"><span>Домен</span>
            <input id="smb-domain" type="text" placeholder="Необязательно" value="${esc(smbSettings.domain || "")}" autocomplete="off">
          </label>
        </div>
        <label class="field"><span>Пароль SMB</span>
          <input id="smb-pass" type="password" placeholder="${smbSettings.has_password ? "Сохранён — оставьте пустым" : "Пароль или пусто для guest"}" autocomplete="new-password">
        </label>
        <p class="form-note">Пароль хранится только на Веге. Шара монтируется read-only в /mnt/vega-smb. «Авто» перебирает SMB 3.1.1 → 1.0; если NAS старый и появляется ошибка 22, выберите SMB 1.0 вручную.</p>
        <div class="form-row">
          <button class="button primary small" type="button" data-action="smb-save">ПОДКЛЮЧИТЬ SMB</button>
          ${smbSettings.configured ? `<button class="button ghost small" type="button" data-action="smb-clear">Отключить</button>` : ""}
        </div>
      </form>
    </section>

    <section data-settings-panel="access" class="card">
      <div class="card-head">
        <div><h2>Доступ</h2><p>Локальный пароль Web UI</p></div>
        <span class="card-icon">${icon("lock")}</span>
      </div>
      <form id="password-form" class="form-grid">
        <label class="field"><span>Текущий пароль</span><input id="pw-current" type="password" autocomplete="current-password"></label>
        <label class="field"><span>Новый пароль</span><input id="pw-new" type="password" minlength="6" autocomplete="new-password"></label>
        <button class="button small" type="submit">Сменить пароль</button>
        <button class="button ghost small" type="button" data-action="logout">Выйти на этом устройстве</button>
        ${androidApp ? `<div class="divider"></div>
          <p class="form-note">Android-приложение «Вега-109»</p>
          <button class="button ghost small" type="button" data-action="android-server">Сменить сервер</button>` : ""}
      </form>
    </section>

    <section data-settings-panel="integrations" class="card wide">
      <div class="card-head">
        <div><h2>Интеграции</h2><p>Home Assistant · ${esc(({off:"отключён",read:"чтение",control:"управление"})[s.controller_scope]||"отключён")}</p></div>
      </div>
      <div class="diag-actions">
        <button class="button small" data-action="controller" data-scope="read">Ключ для чтения</button>
        <button class="button small" data-action="controller" data-scope="control">Ключ управления</button>
        <button class="button small" data-action="controller" data-scope="off">Отозвать</button>
      </div>
      <label>Обновление индекса в простое
        <select id="index-hours">${[0,1,6,12,24].map(h=>`<option value="${h}" ${h===s.index_hours?"selected":""}>${h?h+" ч":"Вручную"}</option>`).join("")}</select>
      </label>
      <button class="button small" data-action="schedule-index">Сохранить</button>
      <p class="form-note">Буфер mpv · до ${Number(s.player.cache_seconds||60)} с</p>
    </section>
    <section data-settings-panel="display" class="card wide">
      <div class="card-head"><div><h2>Экран плеера</h2><p>Только для этого пульта</p></div>
        <span class="card-icon">${icon("display")}</span></div>
      <label class="field"><span>Цвет подсветки</span><select id="display-light">
        ${["Белый","Янтарный","Бирюзовый"].map((label,i)=>`<option ${i===displayPrefs.light?"selected":""}>${label}</option>`).join("")}
      </select></label>
      <label class="field"><span>Затухание индикаторов</span><select id="display-fall">
        ${["Без сглаживания","Быстрое","Медленное"].map((label,i)=>`<option ${i===displayPrefs.fall?"selected":""}>${label}</option>`).join("")}
      </select></label>
      <label class="display-night"><input id="display-night" type="checkbox" ${displayPrefs.night?"checked":""}> Ночной режим</label>
      <button class="button" data-action="display-save">Применить</button>
      <p class="form-note">В меню «•••» плеера выберите «Заставка». Коснитесь экрана, чтобы вернуться.</p>
    </section>
    <section data-settings-panel="diagnostics" class="card wide">
      <div class="card-head">
        <div><h2>Диагностика</h2><p>Без API-ключей и паролей</p></div>
        <span class="card-icon">${icon("diagnostic")}</span>
      </div>
      <div class="diag-actions">
        <button class="button small" data-action="diag-load">Показать состояние</button>
        <button class="button ghost small" data-action="diag-download">${icon("download")} Скачать JSON</button>
      </div>
      ${signalButton(out)}
      <button class="button small" data-action="oled-test" hidden>Проверить окно OLED · 20 с</button>
      <p class="form-note" id="diag-summary" role="status">Нажмите «Показать состояние», чтобы собрать отчёт.</p>
      <details class="hi-peq"><summary>Подробный отчёт</summary><pre id="diag-pre" class="diag-pre"></pre></details>
    </section>
  </div>`;
  openPanel(App.panel, false);
  App.settingsSig = settingsSignature();
  App.settingsBuilt = true;
  tickPairing();
}

async function saveEqualizer(gains) {
  try {
    const result = await api("/api/equalizer", { method: "POST", body: { gains } });
    if (App.snapshot && App.snapshot.output) {
      App.snapshot.output.equalizer = result;
    }
    if (result && result.error) toast(result.error, "error", 5000);
  } catch (error) {
    handleError(error);
  }
}

async function applyDacFormat() {
  const format = $("#dac-format") ? $("#dac-format").value : "auto";
  const rate = $("#dac-rate") ? Number($("#dac-rate").value) : 0;
  const button = $("[data-action=dac-format-apply]");
  if (button) button.disabled = true;
  try {
    const result = await api("/api/output/format", { method: "POST", body: { format, rate } });
    if (App.snapshot) App.snapshot.output = result;
    if ($("#dac-format")) delete $("#dac-format").dataset.modeKey;
    App.settingsSig = settingsSignature();
    toast("Формат ЦАПа обновлён", "success");
    renderSettings();
  } catch (error) {
    handleError(error);
  } finally {
    if (button) button.disabled = false;
  }
}

async function applyOutputMode() {
  const mode = $("#out-pinned") && $("#out-pinned").checked ? "pinned" : "auto";
  let uid = null;
  if (mode === "pinned") {
    uid = $("#preferred-dac") ? $("#preferred-dac").value : "";
    if (!uid) {
      toast("Сначала подключите USB-ЦАП", "error");
      return;
    }
  }
  try {
    await api("/api/output/mode", { method: "POST", body: { mode, uid } });
    toast("Выход обновлён", "success");
    renderSettings();
  } catch (error) {
    handleError(error);
  }
}

async function saveNextcloudForm() {
  const url = $("#nc-url").value.trim();
  const key = $("#nc-key").value.trim();
  const username = $("#nc-user").value.trim();
  const button = $("#nc-form button[type=submit]");
  button.disabled = true;
  try {
    const body = { url, username, keep_key: key ? "0" : "1" };
    if (key) body.api_key = key;
    const saved = await api("/api/settings/nextcloud", { method: "POST", body });
    App.ncSettings = saved;
    App.settingsDirty = false;
    toast("Nextcloud сохранён", "success");
    App.lib.loaded = { tracks: false, albums: false, artists: false, playlists: false };
    App.lib.data = { tracks: [], albums: [], artists: [], playlists: [] };
    App.lib.detail = null;
    loadLibraryTab("tracks", true).catch(() => {});
    renderSettings();
  } catch (error) {
    handleError(error);
  } finally {
    button.disabled = false;
  }
}

async function testNextcloud() {
  const url = $("#nc-url").value.trim();
  const key = $("#nc-key").value.trim();
  const username = $("#nc-user").value.trim();
  const result = $("#nc-test-result");
  const button = $("[data-action=nc-test]");
  button.disabled = true;
  result.textContent = "Проверяем…";
  result.style.color = "var(--muted)";
  try {
    const data = await api("/api/settings/nextcloud/test", {
      method: "POST",
      body: { url, api_key: key, username, keep_key: key ? "0" : "1" },
    });
    result.textContent = `Подключено: ${data.server || "Nextcloud"}${data.version ? ` ${data.version}` : ""}${data.username ? ` · ${data.username}` : ""}`;
    result.style.color = "var(--green)";
  } catch (error) {
    result.textContent = error.hint ? `${error.message}. ${error.hint}` : error.message;
    result.style.color = "var(--red)";
  } finally {
    button.disabled = false;
  }
}

function signalButton(out) {
  return out.signal_check ? `<div class="signal-check">
    <button class="button small" data-action="signal-check">Проверить сигнал · 2 с</button>
    <div role="status" aria-live="polite"></div>
  </div>` : "";
}

async function checkSignal(button) {
  const box=button.nextElementSibling;
  button.disabled=true;
  box.textContent="Измеряем уровни во время воспроизведения…";
  try {
    const data=await api("/api/diagnostics/signal",{method:"POST",body:{}});
    box.textContent=data.summary.join("\n");
    if (App.lastDiagnostics) {
      App.lastDiagnostics.last_signal_check=data;
      const pre=$("#diag-pre");
      if (pre) pre.textContent=JSON.stringify(App.lastDiagnostics,null,2);
    }
  } catch (error) {
    box.textContent=error.message;
  } finally {
    button.disabled=false;
  }
}

async function loadDiagnostics() {
  const pre = $("#diag-pre");
  pre.textContent = "Собираем…";
  App.lastDiagnostics = null;
  try {
    const data = await api("/api/diagnostics");
    $('[data-action="oled-test"]').hidden=!data.oled_test;
    $("#diag-summary").textContent=data.summary?.join("\n") || "Отчёт собран";
    pre.textContent = JSON.stringify(data, null, 2);
    App.lastDiagnostics = data;
  } catch (error) {
    pre.textContent = `Ошибка: ${error.message}`;
    $("#diag-summary").textContent=pre.textContent;
  }
}

function downloadDiagnostics() {
  if (!App.lastDiagnostics) {
    loadDiagnostics().then(() => {
      if (App.lastDiagnostics) downloadDiagnostics();
    }).catch(() => {});
    return;
  }
  const blob = new Blob([JSON.stringify(App.lastDiagnostics, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `vega-diagnostics-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.json`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

// --------------------------------------------------------------- actions

function showView(name, force = false) {
  if (!["now", "library", "queue", "settings", "yandex"].includes(name)) return;
  if (name==="settings" && App.panel) openPanel("");
  if (App.view === name && !force) return;
  if (name!=="now") $("#ambient").close();
  App.view = name;
  $("#app").classList.toggle("player-open",name==="now");
  syncMeter();
  $$(".view").forEach((view) => { view.hidden = view.id !== `view-${name}`; });
  $$("[data-view]").forEach((button) => button.classList.toggle("active", button.dataset.view === (name==="yandex"?"library":name)));
  const mini = $("#mini-player");
  if (mini) mini.hidden = name === "now";
  window.scrollTo({ top: 0, behavior: force ? "auto" : "smooth" });
  if (name === "now") {
    renderNow();
    renderChrome();
  }
  if (name === "yandex") renderChrome();
  if (name === "queue") {
    fetchQueue().catch(() => {});
    renderQueue();
  }
  if (name === "settings") {
    if (!App.ncSettings) {
      loadSettingsData().catch(() => {});
    } else {
      renderSettings();
    }
  }
  if (name === "library") {
    renderChrome();
    const toolbar = $("#library-toolbar");
    if (toolbar) toolbar.hidden = App.lib.source !== "nextcloud";
    const eyebrow = $("#library-eyebrow");
    if (eyebrow) eyebrow.textContent = App.lib.source === "webdav" ? "WebDAV" : App.lib.source === "usb" ? "USB-накопитель" : App.lib.source === "smb" ? "SMB / NAS" : "Nextcloud Music";
    if (App.lib.source === "collection") {
      eyebrow.textContent="Моя музыка"; loadCollection();
    } else if (isFiles(App.lib.source)) {
      const smb = App.snapshot?.[App.lib.source];
      if (smb && smb.configured && (App.lib.source==="webdav" || smb.status === "online") && !App.lib[App.lib.source].data && !App.lib[App.lib.source].loading && App.lib[App.lib.source].tab === "browse") {
        loadFileFolder(App.lib[App.lib.source].path || "");
      } else {
        renderLibrary();
      }
    } else if (App.lib.query) {
      renderLibrary();
    } else if (!App.lib.loaded[App.lib.tab]) {
      loadLibraryTab(App.lib.tab);
    } else {
      renderLibrary();
    }
  }
  renderMini();
}

async function loadSettingsData() {
  try {
    const settings = await api("/api/settings");
    App.ncSettings = settings.nextcloud;
    App.smbSettings = settings.smb;
    App.playbackSettings = settings;
    renderSettings();
  } catch (error) {
    handleError(error);
  }
}

async function togglePlayback() {
  const s = App.snapshot;
  if (!s) return;
  if (s.source.active === "bluetooth") {
    if (!s.bluetooth.avrcp || !s.bluetooth.avrcp.available) return;
    const action = s.bluetooth.avrcp.status === "playing" ? "pause" : "play";
    try {
      await api("/api/bluetooth/action", { method: "POST", body: { action } });
    } catch (error) {
      handleError(error);
    }
    return;
  }
  try {
    await api("/api/player/toggle", { method: "POST" });
  } catch (error) {
    handleError(error);
  }
}

async function playerCommand(command) {
  const s = App.snapshot;
  if (!s) return;
  if (s.source.active === "bluetooth") {
    if (!s.bluetooth.avrcp || !s.bluetooth.avrcp.available) return;
    try {
      await api("/api/bluetooth/action", { method: "POST", body: { action: command } });
    } catch (error) {
      handleError(error);
    }
    return;
  }
  try {
    await api(`/api/player/${command}`, { method: "POST" });
  } catch (error) {
    handleError(error);
  }
}

async function setSourceMode(mode) {
  try {
    await api("/api/source/mode", { method: "POST", body: { mode } });
  } catch (error) {
    handleError(error);
  }
}

async function toggleMute() {
  const muted = !(App.snapshot && App.snapshot.volume.muted);
  try {
    await api("/api/volume", { method: "POST", body: { muted } });
  } catch (error) {
    handleError(error);
  }
}

async function doChannelTest(channel) {
  try {
    await api("/api/output/test", { method: "POST", body: { channel } });
    toast(channel === "left" ? "Тест левого канала" : "Тест правого канала", "success", 2200);
  } catch (error) {
    handleError(error);
  }
}

async function queueAction(path, body) {
  try {
    const queue = await api(path, { method: "POST", body });
    applyQueue(queue);
    if (App.view === "queue" && dragIndex === null) renderQueue();
  } catch (error) {
    handleError(error);
  }
}

function confirmModal(title, text, label) {
  return new Promise((resolve) => {
    const root = $("#modal-root");
    root.innerHTML = `<div class="modal-backdrop"><div class="modal" role="dialog" aria-modal="true">
      <h3>${esc(title)}</h3><p>${esc(text)}</p>
      <div class="modal-actions"><button class="button ghost" data-modal="cancel">Отмена</button>
      <button class="button primary" data-modal="ok">${esc(label)}</button></div>
    </div></div>`;
    let settled = false;
    const close = (value) => {
      if (settled) return;
      settled = true;
      App.modalResolve = null;
      root.innerHTML = "";
      resolve(value);
    };
    App.modalResolve = close;
    root.querySelector("[data-modal=cancel]").addEventListener("click", () => close(false));
    root.querySelector("[data-modal=ok]").addEventListener("click", () => close(true));
    root.querySelector(".modal-backdrop").addEventListener("click", (event) => {
      if (event.target.classList.contains("modal-backdrop")) close(false);
    });
  });
}

async function logout() {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch (error) {
    // Ignore; the local cookie is dropped by the server.
  }
  location.reload();
}

// --------------------------------------------------------------- events

document.addEventListener("click", async (event) => {
  const nav = event.target.closest("[data-view]");
  if (nav) {
    showView(nav.dataset.view);
    return;
  }
  const libSource = event.target.closest("[data-lib-source]");
  if (libSource) {
    setLibrarySource(libSource.dataset.libSource);
    return;
  }
  const tab = event.target.closest("[data-lib-tab]");
  if (tab) {
    showLibraryRoot(tab.dataset.libTab);
    return;
  }
  const button = event.target.closest("[data-action]");
  if (!button) return;
  const action = button.dataset.action;
  const index = Number(button.dataset.index);
  if (button.closest("#library-chooser") && Number.isInteger(index)) $("#library-chooser").close();
  try {
    switch (action) {
      case "play-toggle":
        await togglePlayback();
        break;
      case "previous":
        await playerCommand("previous");
        break;
      case "next":
        await playerCommand("next");
        break;
      case "toggle-shuffle":
        await api("/api/player/shuffle", { method: "POST", body: { enabled: !App.snapshot.player.shuffle } });
        break;
      case "cycle-repeat": {
        const current = App.snapshot.player.repeat;
        const next = current === "off" ? "all" : current === "all" ? "one" : "off";
        await api("/api/player/repeat", { method: "POST", body: { mode: next } });
        break;
      }
      case "toggle-mute":
        await toggleMute();
        break;
      case "manage": await manage(button.dataset.panel); break;
      case "settings-open":
        if(button.dataset.panel==="guide") setupGuide(); else openPanel(button.dataset.panel);
        break;
      case "settings-back": openPanel(""); break;
      case "library-choose": chooseLibrary(); break;
      case "yandex": openYandex(); break;
      case "library-close": $("#library-chooser").close(); break;
      case "library-pick":
        $("#library-chooser").close();
        if(button.dataset.id==="yandex") openYandex();
        else if (button.dataset.id==="queue") await setSourceMode("nextcloud");
        else { setLibrarySource(button.dataset.id); showView("library"); }
        break;
      case "podcast": await podcasts(button); break;
      case "radio-search": await radioSearch(button); break;
      case "air-tab": selectAirTab(button.dataset.airTab); break;
      case "source-mode":
        await setSourceMode(button.dataset.mode);
        break;
      case "resume-nextcloud":
        await api("/api/player/resume-nextcloud", { method: "POST" });
        break;
      case "mini-open":
      case "open-now":
        showView("now");
        break;
      case "lib-menu": trackMenu(index); break;
      case "lib-select": selectTracks(index); break;
      case "lib-play": {
        const tracks = App.lib.activeTracks || [];
        playTracksNow(tracks, index);
        break;
      }
      case "lib-next":
        queueTrack((App.lib.activeTracks || [])[index], "next");
        break;
      case "lib-add":
        queueTrack((App.lib.activeTracks || [])[index], "append");
        break;
      case "load-more":
        await loadLibraryTab(App.lib.tab, false);
        break;
      case "library-refresh":
        if (App.lib.source==="collection") { await loadCollection(); break; }
        if (isFiles(App.lib.source)) {
          if (App.lib[App.lib.source].tab === "all") await loadFileTracks(true);
          else await loadFileFolder(App.lib[App.lib.source].path || "");
        } else if (App.lib.query) {
          searchLibrary(App.lib.query);
        } else {
          App.lib.loaded[App.lib.tab] = false;
          App.lib.data[App.lib.tab] = [];
          await loadLibraryTab(App.lib.tab, true);
        }
        break;
      case "smb-open":
        await loadFileFolder(button.dataset.path || "");
        break;
      case "smb-tab":
        if (button.dataset.tab === "all") {
          await loadFileTracks(true);
        } else {
          await loadFileFolder(App.lib[App.lib.source].path || "");
        }
        break;
      case "smb-play-folder": {
        const tracks = App.lib[App.lib.source].data?.tracks || [];
        if (tracks.length) playTracksNow(tracks, 0);
        break;
      }
      case "smb-all-more":
        await loadFileTracks(false);
        break;
      case "smb-refresh":
        if (App.lib[App.lib.source].tab === "all") await loadFileTracks(true);
        else await loadFileFolder(App.lib[App.lib.source].path || "");
        break;
      case "smb-reconnect":
        await reconnectSmb();
        break;
      case "smb-save":
        await saveSmbForm();
        break;
      case "dav-clear": await saveWebdav(true); break;
      case "smb-clear":
        await clearSmb();
        break;
      case "open-album":
        await openAlbum(button.dataset.id);
        break;
      case "open-artist":
        await openArtist(button.dataset.id);
        break;
      case "open-playlist":
        await openPlaylist(button.dataset.id);
        break;
      case "detail-back":
        App.lib.detail = null;
        renderLibrary();
        break;
      case "play-detail":
        if (App.lib.detail && (App.lib.detail.tracks || []).length) playTracksNow(App.lib.detail.tracks, 0);
        break;
      case "detail-queue":
        if (App.lib.detail && (App.lib.detail.tracks || []).length) {
          const tracks = App.lib.detail.tracks;
          for (let start = 0; start < tracks.length; start += 5000) {
            await api("/api/queue/add", {
              method: "POST",
              body: { tracks: tracks.slice(start, start + 5000), mode: "append" },
            });
          }
          toast("Добавлено в очередь", "success");
          fetchQueue().catch(() => {});
        }
        break;
      case "queue-play":
        await api("/api/queue/play-index", { method: "POST", body: { index } });
        break;
      case "queue-up":
        await queueAction("/api/queue/move", { from: index, to: index - 1 });
        break;
      case "queue-down":
        await queueAction("/api/queue/move", { from: index, to: index + 1 });
        break;
      case "queue-remove":
        await queueAction("/api/queue/remove", { index });
        break;
      case "queue-clear": {
        const yes = await confirmModal("Очистить очередь?", "Текущее воспроизведение остановится. Это действие нельзя отменить.", "Очистить");
        if (yes) await queueAction("/api/queue/clear", {});
        break;
      }
      case "queue-more":
        App.queueLimit += 300;
        renderQueue();
        break;
      case "output-apply":
        await applyOutputMode();
        break;
      case "dac-format-apply":
        await applyDacFormat();
        break;
      case "collection-view":
        collection.view=button.dataset.filter; collection.q=""; await loadCollection(); break;
      case "collection-more": await loadCollection(true); break;
      case "index-library":
        await api("/api/collection/index",{method:"POST",body:{source:button.dataset.source}});
        toast("Индексация запущена"); break;
      case "favorite": {
        const track=button.hasAttribute("data-index")?App.lib.activeTracks[index]:App.snapshot.player.track;
        if (track) await api("/api/collection/favorite",{method:"POST",body:{track}});
        if (App.view==="library" && App.lib.source==="collection") await loadCollection();
        if (button.closest("#player-details")) $("#player-details").close();
        toast("Избранное обновлено"); break;
      }
      case "meter-mode":
        meterMode=meterMode==="peak"?"spectrum":"peak"; drawMeter(); break;
      case "sensitivity":
        sensitive=!sensitive; meterMode="peak"; drawMeter();
        button.setAttribute("aria-pressed",String(sensitive));
        $("b",button).textContent=sensitive?"×0.01":"×1"; break;
      case "display-save": {
        displayPrefs={light:$("#display-light").selectedIndex,fall:$("#display-fall").selectedIndex,night:$("#display-night").checked};
        applyDisplay();
        try {
          localStorage.setItem("vega.display",JSON.stringify(displayPrefs));
          toast("Настройки экрана сохранены");
        } catch {toast("Настройки действуют до перезагрузки страницы");}
        break;
      }
      case "ambient":
        $("#player-details").close();
        $("#ambient").showModal();
        renderNow();
        break;
      case "ambient-close":
        $("#ambient").close();
        break;
      case "lyrics": await openLyrics(); break;
      case "close-lyrics": closeLyrics(); break;
      case "lyric-seek": {
        const view=lyricView;
        if (view?.lines[index]) await api("/api/player/seek",{method:"POST",body:{
          position:view.lines[index].ms/1000,expected:{id:view.id,source:view.source}}});
        break;
      }
      case "player-info":
        renderPlayerDetails();
        $("#player-details").showModal();
        $("#player-details").scrollTop=0;
        break;
      case "close-info": $("#player-details").close(); break;
      case "fullscreen":
        if (document.fullscreenElement) await document.exitFullscreen();
        else await $("#view-now").requestFullscreen();
        break;
      case "timer":
        $("#player-details").close();
        await api("/api/timer",{method:"POST", body:{minutes:Number(button.dataset.min)}});
        toast(+button.dataset.min?"Таймер сна запущен":"Таймер отключён"); break;
      case "preset":
        await saveEqualizer(button.dataset.values.split(",").map(Number)); break;
      case "codec-apply": {
        const codec=$("#bt-codec").value;
        if(codec===App.snapshot.bluetooth.codec_policy) return toast("Этот режим уже выбран");
        if(!await confirmModal("Изменить кодек?","WirePlumber перезапустится. Звук ненадолго прервётся.","Применить")) return;
        button.disabled=true;
        try {
          const bt=await api("/api/bluetooth/codec",{method:"POST",body:{codec}});
          App.snapshot.bluetooth=bt;
          renderSettings();
          toast("Настройка сохранена. Проверьте кодек после подключения.","success");
        } finally { button.disabled=false; }
        break;
      }
      case "bt-options":
      case "apply-limit": {
        const body = action==="apply-limit"?{max_volume:Number($("#max-volume").value)}:
          {bt_startup:$("#bt-startup").value,bt_recovery:$("#bt-recovery").checked};
        await api("/api/settings/playback",{method:"POST",body});
        toast("Сохранено","success"); break;
      }
      case "eq-reset": {
        const values = Array.from(document.querySelectorAll(".eq-range"));
        for (const slider of values) {
          slider.value = "0";
          const label = $(`#eq-val-${slider.dataset.eqBand}`);
          if (label) label.textContent = "0.0";
        }
        await saveEqualizer(new Array(values.length || 8).fill(0));
        toast("Эквалайзер сброшен", "success", 2000);
        break;
      }
      case "refresh-dac":
        try {
          await api("/api/output/refresh", { method: "POST" });
          toast("Список USB-ЦАП обновлён", "success");
          renderSettings();
        } catch (error) {
          handleError(error);
        }
        break;
      case "test-left":
        await doChannelTest("left");
        break;
      case "test-right":
        await doChannelTest("right");
        break;
      case "bt-pair":
        try {
          await api("/api/bluetooth/pairing", { method: "POST", body: { seconds: 120 } });
          toast("Окно сопряжения открыто на 2 минуты", "success");
          renderSettings();
        } catch (error) {
          handleError(error);
        }
        break;
      case "bt-end-pair":
        try {
          await api("/api/bluetooth/action", { method: "POST", body: { action: "end_pairing" } });
          renderSettings();
        } catch (error) {
          handleError(error);
        }
        break;
      case "music-open":
        $("#player-details").close();
        showMusic(); break;
      case "music-close": $("#music-dialog").close(); break;
      case "music": await musicAction(button); break;
      case "peq-preview": await previewPeq(button.dataset.op==="import"); break;
      case "hifi": await changeHifi(button.dataset.op,button.dataset.slot); break;
      case "repair-output":
        $("#player-details").close();
        await api("/api/output/repair",{method:"POST",body:{}});
        toast("Маршрут обновлён"); break;
      case "bt-reconnect":
      case "bt-connect":
      case "bt-disconnect":
      case "bt-forget":
        if (button.closest("#player-details")) $("#player-details").close();
        try {
          await api("/api/bluetooth/action", {
            method: "POST",
            body: { action: action.replace("bt-", ""), address: button.dataset.address },
          });
          toast("Готово", "success");
          renderSettings();
        } catch (error) {
          handleError(error);
        }
        break;
      case "nc-test":
        await testNextcloud();
        break;
      case "controller": {
        if (!await confirmModal("Изменить доступ?", "Прежний ключ перестанет действовать.", "Продолжить")) break;
        const result=await api("/api/settings/integrations",{method:"POST",body:{scope:button.dataset.scope}});
        if (result.token) window.prompt("Сохраните ключ сейчас. Повторный показ недоступен.", result.token);
        else toast("Доступ отозван");
        break;
      }
      case "schedule-index":
        await api("/api/settings/integrations",{method:"POST",body:{hours:Number($("#index-hours").value)}});
        toast("Расписание сохранено");
        break;
      case "signal-check":
        await checkSignal(button);
        break;
      case "oled-test":
        await api("/api/diagnostics/oled",{method:"POST",body:{}});
        toast("Проверьте четыре края рамки. Треугольник должен быть сверху.");
        break;
      case "diag-load":
        await loadDiagnostics();
        break;
      case "diag-download":
        downloadDiagnostics();
        break;
      case "android-server":
        if (window.VegaAndroid && window.VegaAndroid.openServerSettings) {
          window.VegaAndroid.openServerSettings();
        }
        break;
      case "logout":
        await logout();
        break;
    }
  } catch (error) {
    handleError(error);
  }
});

document.addEventListener("submit", async (event) => {
  if (event.target.id === "auth-form") {
    event.preventDefault();
    await submitAuth(event);
    return;
  }
  if (event.target.id === "nc-form") {
    event.preventDefault();
    await saveNextcloudForm();
    return;
  }
  if (event.target.id === "dav-form") {
    event.preventDefault();
    await saveWebdav();
    return;
  }
  if (event.target.id === "smb-form") {
    event.preventDefault();
    await saveSmbForm();
    return;
  }
  if (event.target.id === "password-form") {
    event.preventDefault();
    const current = $("#pw-current").value;
    const newPassword = $("#pw-new").value;
    try {
      await api("/api/auth/password", { method: "POST", body: { current, new: newPassword } });
      toast("Пароль изменён. Другие сессии завершены.", "success");
      $("#pw-current").value = "";
      $("#pw-new").value = "";
    } catch (error) {
      handleError(error);
    }
  }
});

document.addEventListener("input", (event) => {
  if(event.target.closest(".peq-row")) $("#peq-plot")?.replaceChildren();
  const target = event.target;
  if (target.id === "library-search") {
    clearTimeout(App.searchTimer);
    const query = target.value.trim();
    App.searchTimer = setTimeout(() => searchLibrary(query), 350);
  } else if (target.id === "volume-range") {
    App.interacting = true;
    const value = Number(target.value);
    rangeStyle(target, value*100/target.max);
    const label = $("#volume-value");
    if (label) label.textContent = `${value}%`;
    clearTimeout(App.volumeTimer);
    App.volumeTimer = setTimeout(() => {
      api("/api/volume", { method: "POST", body: { volume: value } })
        .catch(handleError)
        .finally(() => {
          setTimeout(() => { App.interacting = false; renderNow(); }, 220);
        });
    }, 120);
  } else if (target.id === "seek-range") {
    App.interacting = true;
    const value = Number(target.value);
    const max = Number(target.max) || 1;
    rangeStyle(target, (value / max) * 100);
    const label = $("#seek-current");
    if (label) label.textContent = formatTime(value);
  } else if (target.matches("[data-eq-band]")) {
    const value = Number(target.value);
    const label = $(`#eq-val-${target.dataset.eqBand}`);
    if (label) label.textContent = `${value > 0 ? "+" : ""}${value.toFixed(1)}`;
  } else if (target.closest("#hi-settings") || ["nc-url", "nc-key", "nc-user", "smb-url", "smb-user", "smb-pass", "smb-domain", "smb-version"].includes(target.id)) {
    App.settingsDirty = true;
  }
});

document.addEventListener("change", (event) => {
  const target = event.target;
  if (target.id === "seek-range") {
    if (target.disabled || App.snapshot?.source.active === "bluetooth") {
      App.interacting = false;
      renderNow();
      return;
    }
    const position = Number(target.value);
    api("/api/player/seek", { method: "POST", body: { position } })
      .catch(handleError)
      .finally(() => setTimeout(() => { App.interacting = false; }, 250));
  } else if (target.id === "volume-range") {
    const value = Number(target.value);
    clearTimeout(App.volumeTimer);
    api("/api/volume", { method: "POST", body: { volume: value } })
      .catch(handleError)
      .finally(() => setTimeout(() => { App.interacting = false; renderNow(); }, 250));
  } else if (target.matches("[data-eq-band]")) {
    const sliders = Array.from(document.querySelectorAll(".eq-range"));
    const gains = sliders.map((slider) => Number(slider.value));
    saveEqualizer(gains);
  } else if (target.id === "replaygain-select") {
    if (App.playbackSettings) App.playbackSettings.replaygain = target.value;
    api("/api/settings/playback", { method: "POST", body: { replaygain: target.value } })
      .then(() => toast("ReplayGain обновлён", "success"))
      .catch(handleError);
  } else if (target.id === "auto-resume") {
    if (App.playbackSettings) App.playbackSettings.auto_resume_nextcloud = target.checked;
    api("/api/settings/playback", { method: "POST", body: { auto_resume_nextcloud: target.checked } })
      .catch(handleError);
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && App.modalResolve) {
    App.modalResolve(false);
  }
});

document.addEventListener("load", (event) => {
  if (event.target.classList && event.target.classList.contains("cover-image")) {
    event.target.classList.add("is-loaded");
  }
}, true);

document.addEventListener("error", (event) => {
  const image = event.target;
  if (image.tagName !== "IMG") return;
  image.hidden = true;
  if (image.dataset.retried || !image.getAttribute("src")?.startsWith("/api/cover/ym-art-")) return;
  image.dataset.retried = "1";
  setTimeout(() => {
    if (!image.isConnected) return;
    image.hidden = false;
    image.src = image.src;
  }, 2500);
}, true);

let scrollTick = 0;
window.addEventListener("scroll", () => {
  const now = Date.now();
  if (now - scrollTick < 250) return;
  scrollTick = now;
  if (App.view !== "library" || App.lib.source !== "nextcloud" || App.lib.query || App.lib.detail || App.lib.loading) return;
  if (!App.lib.hasMore[App.lib.tab]) return;
  const nearBottom = window.innerHeight + window.scrollY > document.documentElement.scrollHeight - 900;
  if (nearBottom) loadLibraryTab(App.lib.tab, false);
}, { passive: true });

window.addEventListener("beforeunload", () => {
  if (App.eventSource) App.eventSource.close();
});

// The front panel consumes level data only while visible. Audio stays on the board.
function readDisplay() {
  let prefs;
  try {prefs=JSON.parse(localStorage.getItem("vega.display"));} catch {prefs=null;}
  const index=n=>[0,1,2].includes(n)?n:0;
  return {light:index(prefs?.light),fall:index(prefs?.fall),night:prefs?.night===true};
}
let displayPrefs=readDisplay();
let meterTime=0;
function applyDisplay() {
  document.body.classList.toggle("night-player",displayPrefs.night);
  meterTime=0;
}
applyDisplay();
window.addEventListener("storage",event=>{
  if (event.key!=="vega.display" && event.key!==null) return;
  displayPrefs=readDisplay();
  applyDisplay();
  if ($("#display-light")) {
    $("#display-light").selectedIndex=displayPrefs.light;
    $("#display-fall").selectedIndex=displayPrefs.fall;
    $("#display-night").checked=displayPrefs.night;
  }
  drawMeter();
});
$("#ambient").addEventListener("close",()=>drawMeter());
function displayFrame(frame,now) {
  const dt=(now-meterTime)/1000;
  meterTime=now;
  const speed=[0,60,24][displayPrefs.fall];
  if (speed && dt>0 && dt<.8) {
    for (const key of ["peaks","bands"]) {
      const previous=meterFrame[key];
      if (previous && frame[key]) frame[key]=frame[key].map((v,i)=>Math.max(v,previous[i]-speed*dt));
    }
  }
  return frame;
}

let meterStream = null;
let meterFrame = {};
let meterMode = "peak";
let sensitive = false;
function syncMeter() {
  const s = App.snapshot;
  const live = s && !document.hidden && !$("#app").hidden && App.view === "now" &&
    s.output.active && !s.volume.muted &&
    (s.music?.active || s.player.playing || (s.source.active === "bluetooth" && s.bluetooth.streaming));
  if (live && !meterStream) {
    meterStream = new EventSource("/api/meters");
    meterStream.addEventListener("state", event => {
      if (event.target !== meterStream) return;
      meterFrame = displayFrame(JSON.parse(event.data),performance.now());
      drawMeter();
    });
    meterStream.onerror = () => { meterFrame = {status:"unavailable"}; drawMeter(); };
  } else if (!live && meterStream) {
    meterStream.close();
    meterStream = null;
    meterFrame = {};
  }
  drawMeter();
}
document.addEventListener("visibilitychange", syncMeter);
function drawMeter() {
  const el = $("#ambient").open ? $("#ambient canvas") : $("#output-meter");
  if (!el) return;
  const ctx = el.getContext("2d");
  const frame = meterFrame;
  const peaks = frame.peaks || [-72, -72];
  const aqua = ["#fffefa","#ffbd66","#91ecde"][displayPrefs.light], white = "#dedede";
  ctx.clearRect(0,0,800,172);
  function label(msg,x,y,color = white,align = "center") {
    ctx.fillStyle = color;
    ctx.textAlign = align;
    ctx.fillText(msg,x,y);
  }
  if (meterMode === "spectrum") {
    ctx.font="20px Arial";
    label("Hz",400,24);
    const bands = frame.bands || Array(13).fill(-72);
    bands.forEach((value,i) => {
      for (let j=0;j<12;j++) {
        ctx.fillStyle = value > -60+j*5 ? aqua : "#203031";
        ctx.fillRect(23+i*59,128-j*8,46,6);
      }
      label(["63","100","160","250","400","630","1k","1.6k","2.5k","4k","6.3k","10k","14k"][i],46+i*59,158);
    });
    return;
  }
  // Relative squared peak, full scale = 100. No assumed amplifier gain or load.
  ctx.font = "21px Arial";
  label("left channel",136,55,"#aeb1b0","right");
  label("right channel",136,119,"#aeb1b0","right");
  ctx.fillStyle="#a5a4a0";
  ctx.fillRect(153,23,5,120);
  label("peak level",728,55,"#aeb1b0");
  label(frame.status==="unavailable" ? "N/A" : "% FS²",728,119,"#aeb1b0");
  ctx.shadowColor=displayPrefs.light?aqua:"#e4edff";
  ctx.shadowBlur=6;
  ctx.font = "bold 20px Arial";
  const values=[0.1,0.5,1,3,5,10,20,50,100];
  const positions=[4,10,16,24,28,34,38,44,50];
  values.forEach((value,i)=>label(value,185+positions[i]*9.1,92,aqua));
  peaks.forEach((db,i)=>{
    const value=100*Math.pow(10,(db+(sensitive?20:0))/10);
    const held=frame.held?.[i] ?? db;
    const peak=100*Math.pow(10,(Math.max(db,held)+(sensitive?20:0))/10);
    let last=-1;
    for(let n=0;n<=50;n++) {
      const index=positions.findIndex(p=>p>=n);
      const end=positions[index], start=index?positions[index-1]:0;
      const ratio=(n-start)/(end-start);
      const low=index?values[index-1]:0.01;
      const threshold=low*Math.pow(values[index]/low,ratio);
      if (peak<threshold) break;
      last=n;
      if(value<threshold) continue;
      ctx.fillStyle=aqua;
      ctx.fillRect(182+n*9.1,42+i*65,4.7,21);
    }
    if(last>=0) {
      ctx.fillStyle=held>=-.1?"#ff846b":aqua;
      ctx.fillRect(182+last*9.1,42+i*65,4.7,21);
    }
  });
}
function signalPath(s) {
  const bt=s.bluetooth, out=s.output;
  const isBt=s.source.active==="bluetooth";
  const first = s.music?.active ? sourceLabel(s.source.active) : isBt ? (bluetoothCodecLabel(bt.codec) || "Bluetooth") :
    (libraryLabel(s.player.track?.source) + " · mpv");
  const mode = out.active ? dacModeText(out) : "";
  const path = [first, "PipeWire", out.hifi?.mode==="direct"?"Прямой":out.equalizer?.active?(out.hifi?.mode==="parametric"?"PEQ":"EQ · 8 полос"):"", out.active? "USB DAC" : "Нет ЦАПа",mode];
  return path.filter(Boolean).map(x=>esc(x)).join(' <b>›</b> ');
}
function btStatus(bt) {
  if (!bt.connected) return bt.health==="recovering"?"Восстановление соединения…":"Нет подключения";
  return [Number.isInteger(bt.connected_device?.rssi)?bt.connected_device.rssi+" дБм":"",
          bt.transport_active?"A2DP активен":"Транспорт ожидает",
          bt.node_running?"PipeWire работает":"Нет активного узла",
          bt.fault?"Проверьте маршрут звука":""].filter(Boolean).join(" · ");
}
let dragIndex = null;
document.addEventListener("dragstart",e=>{
  const row=e.target.closest(".queue-row");
  if (!row) return;
  dragIndex=Number(row.dataset.index);
  e.dataTransfer.effectAllowed="move";
  e.dataTransfer.setData("text/plain",String(dragIndex));
});
document.addEventListener("dragover",e=>{
  if (dragIndex!==null && e.target.closest(".queue-row")) e.preventDefault();
});
document.addEventListener("dragend",()=>{dragIndex=null;});
document.addEventListener("drop",e=>{
  const row=e.target.closest(".queue-row");
  if (dragIndex===null || !row) return;
  e.preventDefault();
  const to=Number(row.dataset.index);
  if (dragIndex!==to) queueAction("/api/queue/move",{from:dragIndex,to}).catch(handleError);
  dragIndex=null;
});
const collection = {view:"history", items:[], q:"", seq:0};
async function loadCollection(more=false) {
  const id=++collection.seq;
  const offset=more?collection.items.length:0;
  try {
    const result=await api("/api/collection?view="+collection.view+"&offset="+offset+"&q="+encodeURIComponent(collection.q));
    if (id!==collection.seq || App.lib.source!=="collection") return;
    collection.items=more ? collection.items.concat(result.items) : result.items;
    collection.more=result.has_more;
    renderLibrary();
  } catch(error) {handleError(error);}
}
function renderCollection(host) {
  const views={history:"Недавние",favorites:"Избранное",top:"Часто слушаю",all:"Все в индексе"};
  host.innerHTML='<div class="tabs">'+Object.entries(views).map(([v,name])=>
    '<button data-action="collection-view" data-filter="'+v+'" class="tab '+(collection.view===v?"active":"")+'">'+name+'</button>').join("")+
    '</div><form id="collection-search" class="form-row"><input class="select" aria-label="Поиск по коллекции" placeholder="Поиск по коллекции" value="'+esc(collection.q)+'"><button class="button">Найти</button></form>'+
    '<div class="index-actions">'+["nextcloud","smb",...(App.snapshot.usb?.mounted?["usb"]:[]),...(App.snapshot.webdav?.configured?["webdav"]:[])].filter(src=>moduleEnabled(src)).map(src=>'<button class="button small" data-action="index-library" data-source="'+src+'">Обновить индекс '+libraryLabel(src)+'</button>').join("")+
    '<span id="index-status">'+esc(App.snapshot.index_status||"")+'</span></div>'+
    (renderTrackList(collection.items)||'<div class="empty-state">Здесь пока нет треков. Включите музыку или обновите индекс библиотеки.</div>')+
    (collection.more?'<button class="button" data-action="collection-more">Ещё</button>':'');
}
document.addEventListener("submit",e=>{
  if (e.target.id==="collection-search") {
    e.preventDefault(); collection.q=e.target.querySelector("input").value; loadCollection();
  }
});

initAuth();

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch(() => toast("Офлайн-оболочка недоступна"));
}
function showNetworkState() {
  $("#connection-warning").hidden = navigator.onLine;
}
window.addEventListener("offline", showNetworkState);
window.addEventListener("online", showNetworkState);
showNetworkState();

// Yandex Music is a library page. Keep browsing and playback independent.
const ymRoot=$("#view-yandex");
const ymSections={home:"Главная",likes:"Мне нравится",playlists:"Плейлисты",albums:"Альбомы",
  artists:"Исполнители",chart:"Чарт",history:"Недавние"};
const ymKinds={track:"Треки",artist:"Исполнители",album:"Альбомы",playlist:"Плейлисты"};
const ym={generation:0,back:[],request:{},data:{},liked:new Set(),wave:"",busy:false,configured:null,connect:null};
const ymApi=body=>api("/api/yandex",body?{method:"POST",body}:undefined);
const ymButton=(op,label,glyph="",extra="")=>`<button type="button" data-ym="${op}" ${extra}>${glyph?icon(glyph):""}${esc(label)}</button>`;
const ymIcon=(op,label,glyph,i="")=>ymButton(op,"",glyph,`class="ym-icon" data-i="${i}" aria-label="${esc(label)}" title="${esc(label)}"`);
const ymArt=(t,size=300)=>`<span class="ym-cover">${coverMarkup(t.cover_art,size,t.title)}</span>`;

function ymWaveform() {
  const traces=Array.from({length:31},(_,i)=>{
    const f=i/30;
    return `<path d="M0 126 C130 ${60+165*f} 190 ${250-320*f} 304 120 S490 ${20+325*f} 600 112 S740 ${-70+360*f} 900 133"/>`;
  });
  return `<svg class="ym-traces" viewBox="0 0 900 252" preserveAspectRatio="none" aria-hidden="true">
    <defs><linearGradient id="ym-spectrum"><stop stop-color="#65c6ca" stop-opacity="0"/>
    <stop offset=".35" stop-color="#62ead4"/><stop offset=".63" stop-color="#ffdc79"/>
    <stop offset="1" stop-color="#ff8758"/></linearGradient></defs>
    <g stroke="url(#ym-spectrum)" fill="none" stroke-width="1.25">${traces.join("")}</g></svg>`;
}

function ymBanner() {
  return `<section class="ym-wave">${ymWaveform()}<div>
    <span class="ym-kicker">${ym.wave?"АВТОПОДБОР ВКЛЮЧЁН":"ПЕРСОНАЛЬНО ДЛЯ ВАС"}</span>
    <h2>${esc(ym.wave||"Моя волна")}</h2>
    <div class="ym-line">${ymButton("wave",ym.wave?"Новая волна":"Слушать","play",'class="ym-gold"')}
    ${ymButton("stations","Станции","radio")}${ym.wave?ymButton("stopWave","Без автоподбора"):""}</div></div></section>`;
}

function ymConnect() {
  if(!ym.connect) return "";
  return `<section class="ym-connect">
    <strong class="ym-kicker">${icon("inputs")} ВЕГА-109 · CONNECT</strong>
    <h2>Яндекс Музыка Connect</h2>
    <p>В приложении Яндекс Музыки откройте список устройств и выберите «Вега-109». Нужен тот же аккаунт. Звук идёт напрямую на ЦАП.</p>
    <div class="ym-line">${ymButton("connect","Connect","","role=\"switch\" aria-label=\"Яндекс Музыка Connect\"")}
    <span aria-live="polite"></span></div></section>`;
}
function syncYandex(status) {
  if(status.connect) ym.connect=status.connect;
  const panel=ymRoot.querySelector(".ym-connect");
  if(panel && ym.connect) {
    const {enabled,state,message}=ym.connect,button=panel.querySelector("button"),label=panel.querySelector("span");
    panel.dataset.state=state;
    button.setAttribute("aria-checked",String(enabled));
    const caption=enabled?"Выключить Connect":"Включить Connect";
    if(button.textContent!==caption) button.textContent=caption;
    if(label.textContent!==message) label.textContent=message;
  }
  if(ym.configured!==null && !!status.configured!==ym.configured) { openYandex(); return; }
  if(ym.wave!==(status.wave||"")) {
    ym.wave=status.wave||"";
    const hero=ymRoot.querySelector(".ym-wave");
    if(hero) hero.outerHTML=ymBanner();
  }
  ymRoot.querySelectorAll(".ym-song").forEach(row=>{
    const current=App.snapshot?.player?.track;
    row.classList.toggle("current",current?.source==="yandex" && row.dataset.song===current.id);
  });
}

function ymHeader() {
  return `<div class="ym-top">${ymIcon("back","Назад","back")}<h1>Яндекс Музыка</h1>
    ${ym.configured?ymButton("account","Аккаунт"):""}</div>`;
}
function ymLogin(data) {
  ymRoot.innerHTML=ymHeader()+`<section class="ym-login">
    <p class="ym-kicker">ВХОД ПО КОДУ</p><h2>Подключите Яндекс Музыку</h2>
    <p>Подтвердите вход на сайте Яндекса. Для полных треков нужна подписка. Vega использует неофициальный клиент.</p>
    ${data.code?`<strong>${esc(data.code)}</strong><a target="_blank" rel="noopener noreferrer" href="${esc(data.url)}">Открыть Яндекс ↗</a>
      ${ymButton("finish","Проверить вход","check")}`:ymButton("begin","Получить код","link")}
    <p role="status">${esc(data.error||"")}</p></section>`;
}
async function openYandex() {
  if(App.view!=="yandex") ym.origin=App.view;
  showView("yandex");
  ym.configured=null;
  ym.back=[];
  ym.liked.clear();
  ym.request={}; ym.data={};
  ymRoot.innerHTML=ymHeader()+'<p role="status">Подключение…</p>';
  const id=++ym.generation;
  try {
    const data=await ymApi();
    if(id!==ym.generation) return;
    ym.configured=data.configured;
    ym.connect=data.connect||null;
    ym.wave=data.wave||"";
    if(!data.configured) return ymLogin(data);
    ymRoot.innerHTML=ymHeader()+`<form class="ym-search">${icon("search")}<input type="search" maxlength="200" required
      placeholder="Поиск музыки" aria-label="Поиск в Яндекс Музыке">
      <button>Найти</button></form>
      <nav class="ym-tabs" aria-label="Разделы Яндекс Музыки">${Object.entries(ymSections).map(([k,v])=>ymButton(k,v)).join("")}</nav>
      <p role="status" aria-live="polite"></p><div class="ym-results"></div>`;
    ymVisit({action:"home"});
    ymApi({action:"liked"}).then(r=>{
      if(ym.configured && r.ids) { ym.liked=new Set(r.ids); ymHearts(); }
    }).catch(()=>{ /* The catalogue still works if favorites are temporarily unavailable. */ });
  } catch(e) {
    if(id===ym.generation) ymRoot.innerHTML=ymHeader()+`<p role="status">${esc(e.message)}</p>${ymButton("retry","Повторить")}`;
  }
}

function ymHearts() {
  ymRoot.querySelectorAll('[data-ym="heart"]').forEach(button=>{
    const yes=ym.liked.has(button.closest(".ym-song").dataset.song);
    button.setAttribute("aria-pressed",String(yes));
    button.setAttribute("aria-label",button.title=yes?"Убрать из «Мне нравится»":"Мне нравится");
  });
}

function ymCards(cards,rail=false) {
  return `<div class="ym-grid${rail?" rail":""}">${cards.map((c,i)=>
    `<button class="ym-card ${c.kind==="artist"?"round":""}" data-ym="card" data-i="${i}">
      ${ymArt(c)}<strong>${esc(c.title)}</strong><small>${esc(c.subtitle||ymKinds[c.kind]||"Плейлист")}</small></button>`).join("")}</div>`;
}

function ymSongs(tracks) {
  return tracks.map((t,i)=>`<div class="ym-song" data-song="${esc(t.id)}">
    <button class="ym-main" data-ym="play" data-i="${i}">
      ${ymArt(t,100)}<span><strong>${esc(t.title)}</strong><small>${esc(t.artist||t.album||"Яндекс Музыка")}</small></span></button>
    <time>${t.duration?formatTime(t.duration):""}</time>${ymIcon("heart","Мне нравится","heart",i)}
    ${ymIcon("add","В очередь","plus",i)}${ymIcon("more","Действия с треком","more",i)}
    <div class="ym-line ym-options" hidden>
      ${ymButton("similar","Волна по треку","radio")}${ymButton("nextTrack","Слушать следующим","next")}
      ${t.artist_id?ymButton("artist","Исполнитель"):""}${t.album_id?ymButton("album","Альбом")+ymButton("picker","В плейлист","plus"):""}
      ${Number.isInteger(t.playlist_index)?ymButton("remove","Из плейлиста","trash"):""}</div></div>`).join("");
}

function ymRender() {
  const q=ym.request,r=ym.data,op=q.action,home=op==="home",cards=r.playlists||r.cards||[],tracks=r.items||[];
  const output=ymRoot.querySelector(".ym-results");
  if(!output) return;
  let html="";
  if(home) html=ymBanner()+`<div class="ym-heading"><h2>Мои плейлисты</h2>${ymButton("playlists","Все","chevron")}</div>`;
  else if(op==="account") html=ymConnect()+`<h2>Аккаунт Яндекса</h2><p>Музыка доступна всем авторизованным пультам этой Vega.</p>${ymButton("logout","Выйти из Яндекс Музыки")}`;
  else {
    html=`<div class="ym-heading">${q.cover_art?ymArt(q):""}<h2>${esc(q.title||ymSections[op]||"Музыка")}</h2></div>`;
    if(op==="search") html+=`<div class="ym-line ym-filter">${Object.entries(ymKinds).map(([k,v])=>
      ymButton("kind",v,"",`data-kind="${k}" aria-pressed="${q.kind===k}"`)).join("")}</div>`;
    if(["playlists","saved"].includes(op)) {
      if(!q.pick) html+=`<div class="ym-line">${ymButton("playlists","Мои","",`aria-pressed="${op==="playlists"}"`)}${ymButton("saved","Сохранённые","",`aria-pressed="${op==="saved"}"`)}</div>`;
      if(op==="playlists") html+=`<form class="ym-create"><input placeholder="Новый плейлист" aria-label="Название плейлиста" required maxlength="100"><button>Создать</button></form>`;
    }
    if(["artist","discography"].includes(op)) html+=`<div class="ym-line">
      ${ymButton("byArtist","Волна исполнителя","radio")}${ymButton("disc",op==="artist"?"Альбомы":"Треки")}</div>`;
    if(tracks.length) html+=`<div class="ym-line">${ymButton("play","Слушать","play",'class="ym-gold" data-i="0"')}
      ${ymButton("append","В очередь · "+tracks.length,"plus")}</div>`;
  }
  if(r.stations?.length) {
    for(const group of new Set(r.stations.map(s=>s.group))) {
      html+='<h3>'+esc(group)+'</h3><div class="ym-line">'+r.stations.map((s,i)=>s.group===group?
        ymButton("station",s.title,"",'data-i="'+i+'"'):"").join("")+'</div>';
    }
  }
  html+=ymCards(cards,home);
  if(home) {
    if(!cards.length) html+=ymButton("playlists","Создать плейлист","plus");
    html+=`<div class="ym-heading"><h2>Недавно слушали</h2>${ymButton("history","Все","chevron")}</div>`;
  }
  html+=ymSongs(tracks);
  if(!tracks.length && !r.stations?.length && (!cards.length||home) && op!=="account") html+=`<p>${home?"Здесь появятся треки, которые вы слушали на Vega.":op==="search"?"Ничего не найдено. Попробуйте другой запрос.":"Здесь пока нет доступных записей."}</p>`;
  if(q.page||r.more) html+=`<div class="ym-line">${q.page?ymButton("prev","Назад","back"):""}<span>Страница ${(q.page||0)+1}</span>${r.more?ymButton("next","Далее","chevron"):""}</div>`;
  output.innerHTML=html;
  ymHearts();
  syncYandex({configured:true,wave:ym.wave});
}

async function ymVisit(q,remember=false,y=0) {
  if(remember) {
    ym.back.push({q:ym.request,y:scrollY});
    if(ym.back.length>20) ym.back.shift();
  }
  ym.request=q;
  const id=++ym.generation,output=ymRoot.querySelector(".ym-results"),message=ymRoot.querySelector("[role=status]");
  ymRoot.querySelectorAll(".ym-tabs button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.ym===q.action)));
  output.innerHTML=q.action==="home"?ymBanner():"";
  message.textContent="Загрузка…";
  window.scrollTo(0,0);
  try {
    let data={};
    if(q.action==="home") {
      const [lists,recent]=await Promise.allSettled([ymApi({action:"playlists"}),ymApi({action:"history"})]);
      data={playlists:lists.value?.playlists?.slice(0,10),items:recent.value?.items?.slice(0,6)};
      data.error=lists.reason?.message||recent.reason?.message;
    } else if(q.action!=="account") {
      const {action,id:key,kind,query,page}=q;
      data=await ymApi({action,id:key,kind,query,page:page||0});
    }
    if(id!==ym.generation) return;
    ym.data=data;
    message.textContent=data.error||"";
    ymRender();
    if(y) requestAnimationFrame(()=>{if(App.view==="yandex" && id===ym.generation) window.scrollTo(0,y);});
  } catch(e) {
    if(id!==ym.generation) return;
    message.textContent=e.message;
    output.innerHTML=ymButton("reload","Повторить","refresh");
  }
}

function ymBack() {
  const last=ym.back.pop();
  if(last) return ymVisit(last.q,false,last.y);
  if(ym.configured && ym.request.action!=="home") return ymVisit({action:"home"});
  showView(ym.origin==="settings"?"settings":"library");
}
ymRoot.addEventListener("submit",async e=>{
  e.preventDefault();
  const field=e.target.querySelector("input"),value=field.value.trim();
  if(!value||ym.busy) return;
  if(e.target.matches(".ym-search")) return ymVisit({action:"search",query:value,title:"Поиск · "+value,kind:"track"},true);
  ym.busy=true;
  const id=ym.generation;
  try {
    const list=await ymApi({action:"create",title:value});
    if(id!==ym.generation) return;
    if(ym.request.pick) await ymInsert(list);
    else ymVisit({...list,action:"playlist"},true);
  } catch(err) {handleError(err);}
  finally {ym.busy=false;}
});
async function ymInsert(list) {
  const t=ym.request.pick;
  await ymApi({action:"insert",song:t.id,album:t.album_id,id:list.id});
  toast("Добавлено в «"+list.title+"»","success");
  ymBack();
}
ymRoot.addEventListener("click",async e=>{
  const b=e.target.closest("[data-ym]");
  if(!b) return;
  const op=b.dataset.ym,q=ym.request,r=ym.data,i=Number(b.dataset.i??b.closest(".ym-song")?.querySelector(".ym-main")?.dataset.i);
  const t=r.items?.[i];
  if(op==="back") return ymBack();
  if(op==="retry") return openYandex();
  if(op==="reload") return ymVisit(q);
  if(ym.busy) return;
  if(ymSections[op]||op==="saved"||op==="account") {
    if(op!=="account") ym.back=[];
    return ymVisit({action:op,title:op==="saved"?"Плейлисты":""},op==="account"||!!b.closest(".ym-heading"));
  }
  if(op==="kind") return ymVisit({...q,kind:b.dataset.kind,page:0});
  if(op==="prev"||op==="next") return ymVisit({...q,page:(q.page||0)+(op==="next"?1:-1)});
  if(op==="disc") return ymVisit({...q,action:q.action==="artist"?"discography":"artist",page:0});
  if(op==="more") {
    const options=b.closest(".ym-song").querySelector(".ym-options");
    options.hidden=!options.hidden;
    b.setAttribute("aria-expanded",String(!options.hidden));
    if(!options.hidden) options.scrollIntoView({block:"nearest"});
    return;
  }
  if(op==="stations") return ymVisit({action:"stations",title:"Станции"},true);
  if(op==="picker") return ymVisit({action:"playlists",title:"В плейлист · "+t.title,pick:t},true);
  if(op==="album"||op==="artist") return ymVisit({action:op,id:t[op+"_id"],title:t[op],cover_art:t.cover_art},true);
  if(op==="add"||op==="nextTrack") return queueTrack(t,op==="add"?"append":"next");
  const generation=ym.generation;
  ym.busy=true;
  b.disabled=true;
  try {
    if(op==="card") {
      const c=(r.playlists||r.cards)[i];
      if(q.pick) await ymInsert(c);
      else ymVisit({...c,action:c.kind||"playlist"},true);
    } else if(op==="heart") {
      const yes=ym.liked.has(t.id);
      await ymApi({action:yes?"unlike":"like",song:t.id});
      if(yes) ym.liked.delete(t.id); else ym.liked.add(t.id);
      ymHearts();
      if(q.action==="likes"&&yes) ymVisit(q,false,scrollY);
    } else if(op==="remove"&&confirm("Убрать трек из плейлиста Яндекс Музыки?")) {
      await ymApi({action:op,id:q.id,song:t.id,revision:r.revision,index:t.playlist_index});
      ymVisit(q,false,scrollY);
    } else if(op==="append") {
      await api("/api/queue/add",{method:"POST",body:{tracks:r.items,mode:"append"}});
      toast("В очередь добавлено треков · "+r.items.length,"success");
    } else if(op==="play"||["wave","similar","byArtist","station"].includes(op)) {
      if(op==="play" && (!r.more||!["artist","playlist","album","likes","chart"].includes(q.action))) return playTracksNow(r.items,i);
      await ymApi(op==="play"?{action:"play",list:q.action,page:q.page||0,id:q.id,song:t.id,index:i}:
        {action:"wave",station:op==="station"?r.stations[i].id:undefined,artist:op==="byArtist"?q.id:undefined,song:op==="similar"?t.id:undefined});
      if(App.view==="yandex" && generation===ym.generation) showView("now");
    } else if(op==="connect" && ym.connect) {
      const updated=await ymApi({action:"connect",enabled:!ym.connect.enabled});
      if(generation===ym.generation) syncYandex(updated);
    } else if(op==="stopWave") {
      await ymApi({action:op});
      toast("Автоподбор выключен. Треки остались в очереди.");
      syncYandex({configured:true,wave:""});
    } else if(["logout","begin","finish"].includes(op)) {
      if(op==="logout"&&!confirm("Выйти из Яндекс Музыки на Vega и остановить её треки?")) return;
      const data=await ymApi({action:op});
      if(data.configured||op==="logout") return openYandex();
      if(op==="finish"&&data.code) data.error="Ожидаем подтверждения. Повторите проверку через "+data.interval+" с.";
      ymLogin(data);
    }
  } catch(err) {handleError(err);}
  finally {b.disabled=false;ym.busy=false;}
});

function renderPlayerDetails() {
  const panel = $("#player-details"), s = App.snapshot, track = currentDisplayTrack();
  const out = s.output, bt = s.bluetooth, paired = bt.connected_device;
  // Do not reset focus, a pending signal check or the cover on every SSE tick.
  const update = (selector, html) => {
    const node = $(selector, panel);
    if (node.rendered !== html) {
      node.innerHTML = html;
      node.rendered = html;
    }
  };
  const action = (name, glyph, caption, attrs = "") =>
    `<button class="button small" data-action="${name}" ${attrs}>${icon(glyph)}${caption}</button>`;
  const canStar = s.source.active === "nextcloud" && track?.id && !s.music?.active;
  update(".detail-song", `<span class="ym-cover">${coverMarkup(track?.cover_art, 120)}</span>
    <div><strong>${esc(track?.title || sourceLabel(s.source.active))}</strong>
    <small>${esc(track?.artist || track?.album || "")}</small></div>
    ${canStar ? action("favorite", "heart", "", 'title="Избранное Vega" aria-label="Изменить избранное Vega"') : ""}`);
  update(".detail-shortcuts", action("ambient", "display", "Заставка") +
    (lyricTrack(s) ? action("lyrics", "queue", "Текст песни") : "") +
    (s.music ? action("music-open", "radio", "Эфир") : ""));
  const flow = s.signal_flow || (s.signal_details || []).map(title => ({title, icon:"inputs"}));
  update(".detail-flow", flow.map(row => {
    const conversion = row.icon === "change";
    return `<div class="flow-row ${conversion ? "conversion" : ""}">
      <span>${icon(conversion ? "refresh" : esc(row.icon))}</span>
      <div><strong>${esc(row.title)}</strong>${row.detail ? `<div>${esc(row.detail)}</div>` : ""}
      ${row.note ? `<small>${esc(row.note)}</small>` : ""}</div></div>`;
  }).join("") || signalPath(s));
  update(".detail-test", signalButton(out));
  const remaining = Math.ceil((s.sleep_until - s.server_time) / 60);
  update(".detail-tools", `<h3>${icon("clock")} Таймер сна ${remaining > 0 ? `· ${remaining} мин` : ""}</h3>
    <div class="sleep-options">${[15,30,60,0].map(n => `<button class="button small" data-action="timer"
      data-min="${n}">${n ? n+" мин" : "Выкл"}</button>`).join("")}</div>` +
    (moduleEnabled("bluetooth") ? `<div class="detail-bt">${icon("bt")} Bluetooth · ${esc(btStatus(bt))}</div>` : "") +
    (paired?.paired && moduleEnabled("bluetooth") ? action("bt-reconnect","bt","Переподключить Bluetooth",
      `data-address="${esc(paired.address)}"`) : "") +
    (out.active ? action("repair-output", "refresh", "Восстановить звук") : ""));
}
