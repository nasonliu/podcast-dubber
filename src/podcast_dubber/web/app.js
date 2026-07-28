"use strict";

const state = {
  feed: null,
  feeds: [],
  episodes: [],
  selected: null,
  activeJob: null,
  pollTimer: null,
  settings: null,
  discovery: { mode: "top", items: [], loading: false },
};
const $ = (id) => document.getElementById(id);

const JOB_STAGES = [
  { id: "prepare", label: "标准化", start: 0, end: 22 },
  { id: "separate", label: "分离音轨", start: 22, end: 38 },
  { id: "transcribe", label: "英文转写", start: 38, end: 48 },
  { id: "analyze", label: "表达分析", start: 48, end: 60 },
  { id: "translate", label: "中文翻译", start: 60, end: 74 },
  { id: "synthesize", label: "中文配音", start: 74, end: 86 },
  { id: "align", label: "时间对齐", start: 86, end: 93 },
  { id: "normalize", label: "响度统一", start: 93, end: 97 },
  { id: "mix", label: "最终混音", start: 97, end: 100 },
];

function stageForJob(job) {
  if (job.stage_progress?.stage) return JOB_STAGES.find((item) => item.id === job.stage_progress.stage) || JOB_STAGES[0];
  if (job.status === "completed") return JOB_STAGES[JOB_STAGES.length - 1];
  return [...JOB_STAGES].reverse().find((item) => Number(job.progress || 0) >= item.start) || JOB_STAGES[0];
}

function formatElapsed(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "暂不估算";
  if (seconds < 60) return `约 ${Math.max(1, Math.round(seconds))} 秒`;
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `约 ${minutes} 分钟` : `约 ${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
}

function relativeActivity(timestamp) {
  if (!timestamp) return "暂无记录";
  const seconds = Math.max(0, Math.round(Date.now() / 1000 - Number(timestamp)));
  if (seconds < 8) return "刚刚";
  if (seconds < 60) return `${seconds} 秒前`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
  return new Date(Number(timestamp) * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

const presets = {
  balanced: { voice: 1.1, background: 1, limiter: 0.85, loudness: -18, rate: 1, duck: 0.1, fade: 0.35, separation: "auto" },
  dialogue: { voice: 1.15, background: 1, limiter: 0.82, loudness: -17, rate: 1, duck: 0.06, fade: 0.3, separation: "auto" },
  ambience: { voice: 1.02, background: 1, limiter: 0.85, loudness: -19, rate: 1, duck: 0.18, fade: 0.5, separation: "auto" },
};

function message(target, text, ok = false) {
  target.textContent = text || "";
  target.style.color = ok ? "var(--mint)" : "var(--red)";
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `请求失败（${response.status}）`);
  return body;
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds)) return "时长未知";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours ? `${hours}小时${minutes}分` : `${minutes}分钟`;
}

function formatDate(value) {
  if (!value) return "发布日期未知";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleDateString("zh-CN", { year: "numeric", month: "short", day: "numeric" });
}

function renderEpisodes(items) {
  const list = $("episode-list");
  list.replaceChildren();
  items.forEach((episode) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "episode-item";
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(state.selected?.id === episode.id));
    const title = document.createElement("strong");
    title.textContent = episode.title;
    const meta = document.createElement("span");
    meta.textContent = `${formatDate(episode.published)} · ${formatDuration(episode.duration_seconds)}`;
    const description = document.createElement("small");
    description.textContent = episode.description || "无单集简介";
    button.append(title, meta, description);
    button.addEventListener("click", () => selectEpisode(episode));
    list.append(button);
  });
}

function selectEpisode(episode) {
  state.selected = episode;
  renderEpisodes(filterEpisodes($("episode-search").value));
  $("selected-date").textContent = `${formatDate(episode.published)} · ${formatDuration(episode.duration_seconds)}`;
  $("selected-title").textContent = episode.title;
  $("selected-description").textContent = episode.description || "该单集没有简介。";
  $("source-audio").src = episode.audio_url;
  $("selection-section").classList.remove("hidden");
  $("config-section").classList.remove("hidden");
  $("selection-section").scrollIntoView({ behavior: "smooth", block: "start" });
}

function filterEpisodes(query) {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return state.episodes;
  return state.episodes.filter((episode) => `${episode.title} ${episode.description}`.toLocaleLowerCase().includes(needle));
}

function showFeed(feed) {
  state.feed = feed;
  state.episodes = feed.episodes;
  state.selected = null;
  $("feed-name").textContent = feed.title;
  $("feed-title").textContent = feed.title;
  $("feed-description").textContent = feed.description || "没有节目简介";
  $("feed-monogram").textContent = feed.title.trim().slice(0, 1).toUpperCase() || "P";
  $("episode-count").textContent = String(feed.episodes.length);
  if (feed.image && /^https?:/.test(feed.image)) {
    $("feed-image").src = feed.image;
    $("feed-image").alt = `${feed.title} 封面`;
    $("feed-image").classList.remove("hidden");
    $("feed-monogram").classList.add("hidden");
  } else {
    $("feed-image").classList.add("hidden");
    $("feed-monogram").classList.remove("hidden");
  }
  renderEpisodes(feed.episodes);
  $("feed-section").classList.remove("hidden");
  $("selection-section").classList.add("hidden");
  $("config-section").classList.add("hidden");
}

async function fetchAndShowFeed(url, button, statusTarget = $("rss-message")) {
  button.disabled = true;
  message(statusTarget, "正在读取这个节目的 RSS…", true);
  try {
    const feed = await api("/api/rss", { method: "POST", body: JSON.stringify({ url }) });
    showFeed(feed);
    message(statusTarget, `已读取 ${feed.title}，共 ${feed.episodes.length} 期`, true);
    if (statusTarget !== $("rss-message")) message($("rss-message"), `已读取 ${feed.episodes.length} 期节目`, true);
    $("rss-url").value = feed.url;
    localStorage.setItem("podcastDubber.lastRss", feed.url);
    await loadSavedFeeds();
    $("feed-section").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    message($("rss-message"), error.message);
  } finally {
    button.disabled = false;
  }
}

async function loadFeed(event) {
  event.preventDefault();
  const url = $("rss-url").value.trim();
  if (!url) return;
  await fetchAndShowFeed(url, $("rss-submit"));
}

function renderSavedFeeds(feeds) {
  const section = $("saved-feeds-section");
  const list = $("saved-feed-list");
  list.replaceChildren();
  section.classList.toggle("hidden", !feeds.length);
  feeds.forEach((feed) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "saved-feed";
    const visual = feed.image && /^https?:/.test(feed.image)
      ? Object.assign(document.createElement("img"), { src: feed.image, alt: "" })
      : Object.assign(document.createElement("span"), { className: "saved-feed-monogram", textContent: feed.title.trim().slice(0, 1).toUpperCase() || "P" });
    const text = document.createElement("span");
    const title = document.createElement("strong");
    title.textContent = feed.title;
    const meta = document.createElement("small");
    meta.textContent = Number.isFinite(feed.episode_count) ? `${feed.episode_count} 期 · 点击刷新` : "已保存 RSS · 点击刷新";
    text.append(title, meta);
    button.append(visual, text);
    button.addEventListener("click", () => fetchAndShowFeed(feed.url, button));
    list.append(button);
  });
}

async function loadSavedFeeds() {
  const { feeds } = await api("/api/feeds");
  state.feeds = feeds || [];
  renderSavedFeeds(state.feeds);
}

function setDiscoveryLoading(loading) {
  state.discovery.loading = loading;
  $("discovery-section").setAttribute("aria-busy", String(loading));
  $("discovery-search-submit").disabled = loading;
  $("discovery-top").disabled = loading;
  $("discovery-country").disabled = loading;
}

function discoveryMonogram(show) {
  const monogram = document.createElement("span");
  monogram.className = "discovery-monogram";
  monogram.textContent = show.title.trim().slice(0, 1).toUpperCase() || "P";
  monogram.setAttribute("aria-hidden", "true");
  return monogram;
}

function renderDiscovery(items, mode) {
  const list = $("discovery-list");
  list.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state discovery-empty";
    empty.textContent = mode === "search" ? "没有找到可显示的节目，可以换一个关键词。" : "当前热门榜没有返回节目。";
    list.append(empty);
    return;
  }
  items.forEach((show) => {
    const item = document.createElement("article");
    item.className = "discovery-item";
    item.setAttribute("role", "listitem");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "discovery-card";
    button.disabled = !show.available;
    button.setAttribute("aria-label", show.available ? `读取 ${show.title} 的 RSS` : `${show.title} 暂时没有可用 RSS`);

    const visual = document.createElement("span");
    visual.className = "discovery-visual";
    if (show.artwork_url && /^https?:/.test(show.artwork_url)) {
      const image = document.createElement("img");
      image.src = show.artwork_url;
      image.alt = "";
      image.loading = "lazy";
      image.referrerPolicy = "no-referrer";
      image.addEventListener("error", () => image.replaceWith(discoveryMonogram(show)), { once: true });
      visual.append(image);
    } else {
      visual.append(discoveryMonogram(show));
    }
    if (Number.isFinite(show.rank)) {
      const rank = document.createElement("b");
      rank.className = "discovery-rank";
      rank.textContent = `#${show.rank}`;
      visual.append(rank);
    }

    const text = document.createElement("span");
    text.className = "discovery-card-text";
    const title = document.createElement("strong");
    title.textContent = show.title;
    const author = document.createElement("small");
    author.textContent = show.author || "作者未知";
    const details = document.createElement("span");
    details.className = "discovery-card-meta";
    const parts = [];
    if (show.genres?.length) parts.push(show.genres[0]);
    if (Number.isFinite(show.episode_count)) parts.push(`${show.episode_count} 期`);
    details.textContent = parts.join(" · ") || show.source;
    const action = document.createElement("span");
    action.className = "discovery-card-action";
    action.textContent = show.available ? "选择节目 →" : "暂无 RSS";
    text.append(title, author, details, action);
    button.append(visual, text);
    if (show.available) {
      button.addEventListener("click", () => fetchAndShowFeed(show.feed_url, button, $("discovery-message")));
    }
    item.append(button);
    list.append(item);
  });
}

async function loadDiscoveryTop() {
  const country = $("discovery-country").value;
  setDiscoveryLoading(true);
  message($("discovery-message"), "正在读取热门榜…", true);
  try {
    const result = await api(`/api/discovery/top?country=${encodeURIComponent(country)}&limit=25`);
    state.discovery = { mode: "top", items: result.items || [], loading: true };
    $("discovery-result-title").textContent = `${result.region_name || "英文地区"}热门节目`;
    renderDiscovery(state.discovery.items, "top");
    const available = state.discovery.items.filter((item) => item.available).length;
    message($("discovery-message"), `已载入 ${state.discovery.items.length} 档节目，${available} 档可直接选择`, true);
  } catch (error) {
    message($("discovery-message"), error.message);
    if (!state.discovery.items.length) renderDiscovery([], "top");
  } finally {
    setDiscoveryLoading(false);
  }
}

async function searchDiscovery(event) {
  event.preventDefault();
  const query = $("discovery-query").value.trim();
  if (query.length < 2) {
    message($("discovery-message"), "请输入至少两个字符再搜索");
    return;
  }
  setDiscoveryLoading(true);
  message($("discovery-message"), `正在搜索“${query}”…`, true);
  try {
    const country = $("discovery-country").value;
    const result = await api(`/api/discovery/search?q=${encodeURIComponent(query)}&country=${encodeURIComponent(country)}&limit=20`);
    state.discovery = { mode: "search", items: result.items || [], loading: true };
    $("discovery-result-title").textContent = `“${result.query || query}”的搜索结果`;
    renderDiscovery(state.discovery.items, "search");
    message($("discovery-message"), `找到 ${state.discovery.items.length} 档节目`, true);
  } catch (error) {
    message($("discovery-message"), error.message);
  } finally {
    setDiscoveryLoading(false);
  }
}

function updateModels(selectedModel = "") {
  const provider = $("translation-provider").value;
  const model = $("translation-model");
  model.replaceChildren();
  const models = provider === "deepseek"
    ? [["deepseek-v4-flash", "DeepSeek V4 Flash · 推荐"], ["deepseek-v4-pro", "DeepSeek V4 Pro · 高质量"]]
    : [["qwen-plus", "Qwen Plus · 推荐"]];
  models.forEach(([value, label]) => model.add(new Option(label, value)));
  if (selectedModel && [...model.options].some((option) => option.value === selectedModel)) model.value = selectedModel;
  $("deepseek-fields").classList.toggle("hidden", provider !== "deepseek");
  updateSettingsSummary();
}

function setRange(id, value) {
  $(id).value = String(value);
  const labels = {
    "voice-target-lufs": `${Math.round(value)} LUFS`,
    "voice-true-peak-db": `${Number(value).toFixed(1)} dBTP`,
    "duck-fade-seconds": `${Number(value).toFixed(2)} 秒`,
    "tts-speech-rate": `${Number(value).toFixed(2)}×`,
  };
  $(`${id}-value`).textContent = labels[id] || `${Math.round(value * 100)}%`;
  updateSettingsSummary();
}

function applyPreset(name) {
  const preset = presets[name];
  if (!preset) return;
  document.querySelectorAll(".preset").forEach((item) => item.classList.toggle("active", item.dataset.preset === name));
  setRange("voice-volume", preset.voice);
  setRange("background-volume", preset.background);
  setRange("limiter", preset.limiter);
  setRange("voice-target-lufs", preset.loudness);
  setRange("tts-speech-rate", preset.rate);
  setRange("original-ducking-level", preset.duck);
  setRange("duck-fade-seconds", preset.fade);
  $("voice-loudness-enabled").checked = true;
  $("preserve-tts-speed").checked = true;
  $("separation").value = preset.separation;
  updateSettingsSummary();
}

function populateVoices(catalog) {
  [$("voice-primary"), $("voice-secondary")].forEach((select) => {
    select.replaceChildren();
    select.add(new Option("自动听感匹配｜按音高、语速和能量推荐", "auto"));
    catalog.forEach((voice) => select.add(new Option(`${voice.label}｜${voice.profile}`, voice.id)));
  });
  $("voice-primary").value = "auto";
  $("voice-secondary").value = "auto";
}

function selectedLabel(id) {
  const element = $(id);
  return element?.selectedOptions?.[0]?.textContent?.split("｜")[0] || "—";
}

function updateSettingsSummary() {
  if (!$("summary-model")) return;
  $("summary-model").textContent = selectedLabel("translation-model");
  const diarization = $("speaker-diarization-enabled").checked
    ? ($("expected-speakers").value === "0" ? "自动分角色" : `按 ${$("expected-speakers").value} 人分角色`)
    : "单一角色";
  $("summary-voice").textContent = `${selectedLabel("voice-primary")} · ${diarization} · ${Number($("tts-speech-rate").value).toFixed(2)}×`;
  const loudness = $("voice-loudness-enabled").checked ? `${$("voice-target-lufs").value} LUFS` : "响度关闭";
  $("summary-mix").textContent = `人声 ${Math.round(Number($("voice-volume").value) * 100)}% · ${loudness} · 原声避让 ${Math.round(Number($("original-ducking-level").value) * 100)}%`;
}

function collectPreferences() {
  return {
    qwen_host: $("qwen-host").value.trim(),
    deepseek_host: $("deepseek-host").value.trim(),
    translation_provider: $("translation-provider").value,
    translation_model: $("translation-model").value,
    speaker_diarization_enabled: $("speaker-diarization-enabled").checked,
    expected_speakers: Number($("expected-speakers").value),
    voice_primary: $("voice-primary").value,
    voice_secondary: $("voice-secondary").value,
    separation: $("separation").value,
    voice_volume: Number($("voice-volume").value),
    background_volume: Number($("background-volume").value),
    limiter: Number($("limiter").value),
    voice_loudness_enabled: $("voice-loudness-enabled").checked,
    voice_target_lufs: Number($("voice-target-lufs").value),
    voice_true_peak_db: Number($("voice-true-peak-db").value),
    preserve_tts_speed: $("preserve-tts-speed").checked,
    tts_speech_rate: Number($("tts-speech-rate").value),
    original_ducking_level: Number($("original-ducking-level").value),
    duck_fade_seconds: Number($("duck-fade-seconds").value),
  };
}

function showSettingsMessage(text, kind = "") {
  const target = $("settings-message");
  target.textContent = text;
  target.className = kind;
}

function applyKeyStatus(provider, info = {}) {
  const target = $(`${provider}-key-status`);
  const input = $(`${provider}-key`);
  target.classList.toggle("configured", Boolean(info.configured));
  const labels = { keychain: "已存钥匙串", session: "本次已设置", none: "未设置" };
  target.textContent = labels[info.storage] || (info.configured ? "已设置" : "未设置");
  input.placeholder = info.configured ? "已安全设置；留空继续使用" : provider === "qwen" ? "sk-ws-…" : "sk-…";
}

function applySettings(settings) {
  state.settings = settings;
  $("qwen-host").value = settings.qwen_host || "";
  $("deepseek-host").value = settings.deepseek_host || "https://api.deepseek.com";
  $("translation-provider").value = settings.translation_provider || "deepseek";
  updateModels(settings.translation_model || "");
  $("speaker-diarization-enabled").checked = settings.speaker_diarization_enabled !== false;
  const expectedSpeakers = String(settings.expected_speakers ?? 0);
  if ([...$("expected-speakers").options].some((option) => option.value === expectedSpeakers)) {
    $("expected-speakers").value = expectedSpeakers;
  }
  if ([...$("voice-primary").options].some((option) => option.value === settings.voice_primary)) $("voice-primary").value = settings.voice_primary;
  if ([...$("voice-secondary").options].some((option) => option.value === settings.voice_secondary)) $("voice-secondary").value = settings.voice_secondary;
  $("separation").value = settings.separation || "auto";
  setRange("voice-volume", Number(settings.voice_volume ?? 1.1));
  setRange("background-volume", Number(settings.background_volume ?? 1));
  setRange("limiter", Number(settings.limiter ?? 0.85));
  $("voice-loudness-enabled").checked = settings.voice_loudness_enabled !== false;
  setRange("voice-target-lufs", Number(settings.voice_target_lufs ?? -18));
  setRange("voice-true-peak-db", Number(settings.voice_true_peak_db ?? -1.5));
  $("preserve-tts-speed").checked = settings.preserve_tts_speed !== false;
  setRange("tts-speech-rate", Number(settings.tts_speech_rate ?? 1));
  setRange("original-ducking-level", Number(settings.original_ducking_level ?? 0.10));
  setRange("duck-fade-seconds", Number(settings.duck_fade_seconds ?? 0.35));
  applyKeyStatus("qwen", settings.keys?.qwen);
  applyKeyStatus("deepseek", settings.keys?.deepseek);
  updateDiarizationControls();
  updateSettingsSummary();
}

function updateDiarizationControls() {
  const enabled = $("speaker-diarization-enabled").checked;
  $("expected-speakers").disabled = !enabled;
  updateSettingsSummary();
}

async function loadSettings() {
  const settings = await api("/api/settings");
  applySettings(settings);
}

function openSettings() {
  showSettingsMessage("");
  $("settings-dialog").showModal();
}

function closeSettings() {
  $("settings-dialog").close();
}

async function saveSettings(event) {
  event.preventDefault();
  const button = $("save-settings");
  button.disabled = true;
  showSettingsMessage("正在保存…");
  try {
    const settings = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({
        preferences: collectPreferences(),
        qwen_api_key: $("qwen-key").value.trim(),
        deepseek_api_key: $("deepseek-key").value.trim(),
        save_to_keychain: $("save-keychain").checked,
      }),
    });
    $("qwen-key").value = "";
    $("deepseek-key").value = "";
    applySettings(settings);
    showSettingsMessage("设置已保存", "ok");
  } catch (error) {
    showSettingsMessage(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function clearSavedKeys() {
  const button = $("clear-keys");
  button.disabled = true;
  showSettingsMessage("正在清除…");
  try {
    const settings = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({ clear_qwen_key: true, clear_deepseek_key: true }),
    });
    $("qwen-key").value = "";
    $("deepseek-key").value = "";
    applySettings(settings);
    showSettingsMessage("已从内存和 macOS 钥匙串清除", "ok");
  } catch (error) {
    showSettingsMessage(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function testConnection(provider) {
  const button = $(`test-${provider}`);
  const result = $(`${provider}-test-result`);
  button.disabled = true;
  result.className = "connection-result";
  result.textContent = "测试中…";
  try {
    const response = await api("/api/settings/test", {
      method: "POST",
      body: JSON.stringify({
        provider,
        api_key: $(`${provider}-key`).value.trim(),
        host: $(provider === "qwen" ? "qwen-host" : "deepseek-host").value.trim(),
        model: $("translation-model").value,
      }),
    });
    result.textContent = response.message;
    result.classList.add("ok");
  } catch (error) {
    result.textContent = error.message;
    result.classList.add("error");
  } finally {
    button.disabled = false;
  }
}

async function startJob() {
  message($("start-message"), "");
  if (!state.selected || !state.feed) return message($("start-message"), "请先选择一个播客单集");
  if (!$("rights-confirmed").checked) return message($("start-message"), "请先确认个人译配权限");
  const button = $("start-job");
  button.disabled = true;
  try {
    const payload = {
      rss_url: state.feed.url,
      feed_title: state.feed.title,
      feed_description: state.feed.description || "",
      feed_image: state.feed.image || "",
      episode: state.selected,
      rights_confirmed: true,
      qwen_api_key: $("qwen-key").value.trim(),
      qwen_host: $("qwen-host").value.trim(),
      deepseek_api_key: $("deepseek-key").value.trim(),
      deepseek_host: $("deepseek-host").value.trim(),
      config: {
        translation_provider: $("translation-provider").value,
        translation_model: $("translation-model").value,
        speaker_diarization_enabled: $("speaker-diarization-enabled").checked,
        expected_speakers: Number($("expected-speakers").value),
        voice_primary: $("voice-primary").value,
        voice_secondary: $("voice-secondary").value,
        separation: $("separation").value,
        voice_volume: Number($("voice-volume").value),
        background_volume: Number($("background-volume").value),
        limiter: Number($("limiter").value),
        voice_loudness_enabled: $("voice-loudness-enabled").checked,
        voice_target_lufs: Number($("voice-target-lufs").value),
        voice_true_peak_db: Number($("voice-true-peak-db").value),
        preserve_tts_speed: $("preserve-tts-speed").checked,
        tts_speech_rate: Number($("tts-speech-rate").value),
        original_ducking_level: Number($("original-ducking-level").value),
        duck_fade_seconds: Number($("duck-fade-seconds").value),
      },
    };
    const job = await api("/api/jobs", { method: "POST", body: JSON.stringify(payload) });
    $("qwen-key").value = "";
    $("deepseek-key").value = "";
    openJobProgress(job);
  } catch (error) {
    message($("start-message"), error.message);
  } finally {
    button.disabled = false;
  }
}

function renderJob(job) {
  $("progress-title").textContent = job.title || "制作进度";
  $("job-message").textContent = job.message;
  $("job-percent").textContent = `${job.progress}%`;
  $("progress-bar").style.width = `${job.progress}%`;
  $("overall-progress").setAttribute("aria-valuenow", String(job.progress || 0));
  $("job-status-dot").style.background = job.status === "failed" ? "var(--red)" : job.status === "completed" ? "var(--mint)" : "var(--amber)";

  const activeStage = stageForJob(job);
  const activeIndex = JOB_STAGES.findIndex((item) => item.id === activeStage.id);
  const completedStages = job.status === "completed" ? JOB_STAGES.length : Math.max(0, activeIndex);
  $("job-completed-count").textContent = `${completedStages}/${JOB_STAGES.length} 个阶段 · ${job.progress}%`;
  const tracker = $("job-stage-tracker");
  tracker.replaceChildren();
  JOB_STAGES.forEach((stage, index) => {
    const item = document.createElement("li");
    item.textContent = stage.label;
    if (job.status === "completed" || index < activeIndex) item.className = "done";
    else if (index === activeIndex) item.className = job.status === "failed" ? "failed" : "active";
    tracker.append(item);
  });

  const detail = job.stage_progress || {};
  const current = Number(detail.current || 0);
  const total = detail.total == null ? null : Number(detail.total);
  const attempt = Number(detail.attempt || 0);
  const maxAttempts = Number(detail.max_attempts || 0);
  const detectedSpeakers = Number(detail.speaker_count || 0);
  const unit = detail.unit || "项";
  const stagePercent = total > 0 ? Math.min(100, Math.round(current / total * 100)) : 0;
  $("job-stage-name").textContent = detail.label || activeStage.label;
  $("job-stage-detail").textContent = detail.detail || job.message || "正在处理";
  $("job-stage-count").textContent = total == null
    ? (attempt > 0 && maxAttempts > 0 ? `第 ${attempt}/${maxAttempts} 次` : "等待服务返回")
    : `${current}/${total} ${unit}`;
  $("job-detail-current").textContent = detectedSpeakers > 0
    ? `${total == null ? `${current} ${unit}` : `${current}/${total} ${unit}`} · ${detectedSpeakers} 名说话人`
    : (total == null ? `${current} ${unit}` : `${current}/${total} ${unit}`);
  $("job-stage-bar").style.width = `${stagePercent}%`;
  $("stage-progress").classList.toggle("indeterminate", total == null && job.status === "running");
  $("stage-progress").setAttribute("aria-valuenow", String(stagePercent));
  const rate = Number(detail.rate_per_minute || 0);
  $("job-rate").textContent = job.status === "completed" ? "已结束" : rate > 0 ? `${rate.toFixed(rate >= 10 ? 0 : 1)} ${unit}/分钟` : "正在采样";
  $("job-eta").textContent = job.status === "completed" ? "已完成" : detail.eta_seconds != null ? formatElapsed(Number(detail.eta_seconds)) : "暂不估算";
  const activity = Number(detail.last_activity_at || job.updated_at || 0);
  $("job-last-activity").textContent = relativeActivity(activity);
  const idleSeconds = activity ? Date.now() / 1000 - activity : 0;
  const warning = $("job-stall-warning");
  if (job.status === "running" && idleSeconds > 120) {
    warning.textContent = "超过 2 分钟没有新进度，可能正在等待远程模型返回；本机任务仍会继续运行。";
    warning.classList.remove("hidden");
  } else {
    warning.classList.add("hidden");
  }

  const events = $("job-events");
  events.replaceChildren();
  [...(job.events || [])].reverse().forEach((event) => {
    const item = document.createElement("li");
    const eventTime = event.time ? new Date(event.time * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
    item.textContent = `${eventTime}${eventTime ? " · " : ""}${event.message}`;
    events.append(item);
  });
  if (job.status === "completed" && job.media?.mp3) {
    $("job-result").classList.remove("hidden");
    $("result-title").textContent = job.title;
    $("result-audio").src = job.media.mp3;
    $("download-mp3").href = job.media.mp3;
    $("download-mp3").download = job.media.mp3_filename || `${job.title}.mp3`;
    $("download-wav").href = job.media.wav;
    $("download-disclosure").href = job.media.disclosure;
  } else {
    $("job-result").classList.add("hidden");
  }
}

function openJobProgress(job, shouldScroll = true) {
  state.activeJob = job.job_id;
  $("progress-section").classList.remove("hidden");
  renderJob(job);
  if (["queued", "running"].includes(job.status)) startPolling();
  if (shouldScroll) $("progress-section").scrollIntoView({ behavior: "smooth", block: "start" });
}

function startPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  const poll = async () => {
    if (!state.activeJob) return;
    try {
      const job = await api(`/api/jobs/${encodeURIComponent(state.activeJob)}`);
      renderJob(job);
      if (["completed", "failed"].includes(job.status)) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        loadHistory();
      }
    } catch (_) { /* the next poll can recover */ }
  };
  poll();
  state.pollTimer = setInterval(poll, 2000);
}

async function resumeJob(jobId, button) {
  button.disabled = true;
  const original = button.textContent;
  button.textContent = "正在恢复…";
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}/resume`, {
      method: "POST",
      body: JSON.stringify({ config: collectPreferences() }),
    });
    openJobProgress(job);
    loadHistory();
  } catch (error) {
    button.textContent = error.message;
    button.classList.add("error");
    return;
  }
  button.textContent = original;
  button.disabled = false;
}

async function redoAsrJob(jobId, button) {
  const confirmed = window.confirm("将新建一个按说话人重新识别、翻译和配音的版本，会再次产生模型费用。原成品会完整保留。是否继续？");
  if (!confirmed) return;
  button.disabled = true;
  const original = button.textContent;
  button.textContent = "正在创建角色版…";
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}/redo-asr`, {
      method: "POST",
      body: JSON.stringify({ config: collectPreferences() }),
    });
    openJobProgress(job);
    loadHistory();
  } catch (error) {
    button.textContent = error.message;
    button.classList.add("error");
    return;
  }
  button.textContent = original;
  button.disabled = false;
}

async function loadHistory() {
  try {
    const { jobs } = await api("/api/jobs");
    const list = $("history-list");
    list.replaceChildren();
    if (!jobs.length) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "还没有作品。";
      list.append(empty);
      return;
    }
    const automaticJob = !state.activeJob ? jobs.find((job) => ["queued", "running"].includes(job.status)) : null;
    jobs.forEach((job) => {
      const card = document.createElement("article");
      card.className = "history-card";
      const header = document.createElement("header");
      const block = document.createElement("div");
      const title = document.createElement("h3");
      title.textContent = job.title;
      const date = document.createElement("span");
      date.textContent = job.updated_at ? new Date(job.updated_at * 1000).toLocaleString("zh-CN") : "历史任务";
      const feed = document.createElement("span");
      feed.className = "history-feed";
      feed.textContent = job.feed_title ? `节目：${job.feed_title}` : "节目：未分类播客";
      if (job.parent_job_id) feed.textContent += " · 按角色重制版";
      block.append(title, feed, date);
      const status = document.createElement("span");
      status.className = "state";
      const statusLabels = { completed: "已完成", failed: "失败", paused: "已暂停", queued: "排队中", running: "处理中" };
      status.textContent = `${statusLabels[job.status] || "处理中"}${job.status === "completed" ? "" : ` · ${job.progress}%`}`;
      header.append(block, status);
      card.append(header);
      const miniProgress = document.createElement("div");
      miniProgress.className = "history-progress";
      const miniFill = document.createElement("i");
      miniFill.style.width = `${job.progress || 0}%`;
      miniProgress.append(miniFill);
      card.append(miniProgress);
      const historyStage = document.createElement("div");
      historyStage.className = "history-stage";
      const stageName = document.createElement("span");
      stageName.textContent = `当前：${job.stage_progress?.label || stageForJob(job).label}`;
      const stageCount = document.createElement("span");
      stageCount.textContent = job.stage_progress?.total != null
        ? `${job.stage_progress.current}/${job.stage_progress.total} ${job.stage_progress.unit || "项"}`
        : relativeActivity(job.stage_progress?.last_activity_at || job.updated_at);
      historyStage.append(stageName, stageCount);
      card.append(historyStage);
      if (job.media?.mp3) {
        const audio = document.createElement("audio");
        audio.controls = true;
        audio.preload = "none";
        audio.src = job.media.mp3;
        card.append(audio);
        const view = document.createElement("button");
        view.type = "button";
        view.className = "view-progress-button";
        view.textContent = "查看制作详情 →";
        view.addEventListener("click", () => openJobProgress(job));
        card.append(view);
        const redo = document.createElement("button");
        redo.type = "button";
        redo.className = "redo-button";
        redo.textContent = "重新按角色制作";
        redo.addEventListener("click", () => redoAsrJob(job.job_id, redo));
        card.append(redo);
      } else {
        const note = document.createElement("span");
        note.textContent = job.message;
        card.append(note);
        if (["queued", "running", "failed", "paused"].includes(job.status)) {
          const view = document.createElement("button");
          view.type = "button";
          view.className = "view-progress-button";
          view.textContent = ["queued", "running"].includes(job.status) ? "查看实时进度 →" : "查看进度详情 →";
          view.addEventListener("click", () => openJobProgress(job));
          card.append(view);
        }
        if (["failed", "paused"].includes(job.status)) {
          const resume = document.createElement("button");
          resume.type = "button";
          resume.className = "resume-button";
          resume.textContent = "继续制作";
          resume.addEventListener("click", () => resumeJob(job.job_id, resume));
          card.append(resume);
        }
      }
      list.append(card);
    });
    if (automaticJob) openJobProgress(automaticJob, false);
  } catch (_) { /* history is non-blocking */ }
}

async function init() {
  $("rss-form").addEventListener("submit", loadFeed);
  $("discovery-search-form").addEventListener("submit", searchDiscovery);
  $("discovery-top").addEventListener("click", loadDiscoveryTop);
  $("discovery-country").addEventListener("change", loadDiscoveryTop);
  $("episode-search").addEventListener("input", (event) => renderEpisodes(filterEpisodes(event.target.value)));
  $("translation-provider").addEventListener("change", () => updateModels());
  $("translation-model").addEventListener("change", updateSettingsSummary);
  $("voice-primary").addEventListener("change", updateSettingsSummary);
  $("voice-secondary").addEventListener("change", updateSettingsSummary);
  $("speaker-diarization-enabled").addEventListener("change", updateDiarizationControls);
  $("expected-speakers").addEventListener("change", updateSettingsSummary);
  $("separation").addEventListener("change", updateSettingsSummary);
  $("start-job").addEventListener("click", startJob);
  $("refresh-history").addEventListener("click", loadHistory);
  document.querySelectorAll(".preset").forEach((button) => button.addEventListener("click", () => applyPreset(button.dataset.preset)));
  $("open-settings").addEventListener("click", openSettings);
  $("edit-settings").addEventListener("click", openSettings);
  $("close-settings").addEventListener("click", closeSettings);
  $("settings-cancel").addEventListener("click", closeSettings);
  $("settings-form").addEventListener("submit", saveSettings);
  $("clear-keys").addEventListener("click", clearSavedKeys);
  $("test-qwen").addEventListener("click", () => testConnection("qwen"));
  $("test-deepseek").addEventListener("click", () => testConnection("deepseek"));
  $("settings-dialog").addEventListener("click", (event) => {
    if (event.target === $("settings-dialog")) closeSettings();
  });
  ["voice-volume", "background-volume", "limiter", "voice-target-lufs", "voice-true-peak-db", "tts-speech-rate", "original-ducking-level", "duck-fade-seconds"].forEach((id) => {
    $(id).addEventListener("input", () => setRange(id, Number($(id).value)));
  });
  $("voice-loudness-enabled").addEventListener("change", updateSettingsSummary);
  $("preserve-tts-speed").addEventListener("change", updateSettingsSummary);
  updateModels();
  applyPreset("balanced");
  $("rss-url").value = localStorage.getItem("podcastDubber.lastRss") || "";
  try {
    const health = await api("/api/health");
    populateVoices(health.voice_catalog || []);
    await loadSavedFeeds();
    await loadSettings();
    if (!health.ready) message($("rss-message"), "需要先安装 FFmpeg 才能制作音频");
  } catch (error) {
    message($("rss-message"), error.message);
  }
  loadDiscoveryTop();
  loadHistory();
}

document.addEventListener("DOMContentLoaded", init);
