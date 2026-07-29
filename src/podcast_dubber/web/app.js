"use strict";

const state = {
  view: "discover",
  feed: null,
  feeds: [],
  episodes: [],
  selected: null,
  checked: new Set(),
  staged: [],
  activeJob: null,
  pollTimer: null,
  settings: null,
  voicesLoaded: false,
  knownJobs: [],
  createJobs: [],
  createVoices: { system: [], cloned: [], local_clone_ready: false },
  createVoiceMap: {},
  createFormat: "solo",
  activeCreateJob: null,
  discovery: { mode: "top", items: [], loading: false },
  jobView: { id: null, trackerKey: "", eventCount: 0 },
  createJobView: { id: null, trackerKey: "", eventCount: 0 },
};
const $ = (id) => document.getElementById(id);

const VIEWS = {
  discover: "view-discover",
  episodes: "view-episodes",
  studio: "view-studio",
  create: "view-create",
  voiceprints: "view-voiceprints",
  library: "view-library",
  settings: "view-settings",
};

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

const STATUS_LABELS = { completed: "已完成", failed: "失败", paused: "已暂停", queued: "排队中", running: "处理中" };

const CREATE_STAGES = [
  { id: "research", label: "搜集资料", start: 0, end: 20 },
  { id: "script", label: "撰写稿件", start: 20, end: 50 },
  { id: "notes", label: "生成简介", start: 50, end: 60 },
  { id: "synthesize", label: "语音合成", start: 60, end: 90 },
  { id: "produce", label: "制作成片", start: 90, end: 100 },
];

function stageForCreateJob(job) {
  if (job.stage_progress?.stage) return CREATE_STAGES.find((item) => item.id === job.stage_progress.stage) || CREATE_STAGES[0];
  if (job.status === "completed") return CREATE_STAGES[CREATE_STAGES.length - 1];
  return [...CREATE_STAGES].reverse().find((item) => Number(job.progress || 0) >= item.start) || CREATE_STAGES[0];
}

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

/* ================= 视图路由 ================= */

function currentRoute() {
  const match = /^#\/(\w+)/.exec(window.location.hash || "");
  return match && VIEWS[match[1]] ? match[1] : "discover";
}

function showView(name) {
  state.view = name;
  Object.entries(VIEWS).forEach(([key, id]) => $(id).classList.toggle("hidden", key !== name));
  document.querySelectorAll(".nav-item").forEach((item) => {
    const active = item.dataset.view === name;
    item.classList.toggle("active", active);
    if (active) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
  document.querySelector(".content").scrollTop = 0;
  if (name === "settings") loadVoices();
  if (name === "library") loadHistory();
  if (name === "studio") refreshQueue();
  if (name === "create") {
    loadCreateVoices();
    refreshCreateQueue();
  }
  if (name === "voiceprints") loadVoiceprints();
}

function goTo(name) {
  window.location.hash = `#/${name}`;
}

/* ================= 发现屏 ================= */

async function loadFeed(event) {
  event.preventDefault();
  const url = $("rss-url").value.trim();
  if (!url) return;
  await fetchAndShowFeed(url, $("rss-submit"));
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
    goTo("episodes");
  } catch (error) {
    message(statusTarget, error.message);
    if (statusTarget !== $("rss-message")) message($("rss-message"), error.message);
  } finally {
    button.disabled = false;
  }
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

/* ================= 选集屏 ================= */

function showFeed(feed) {
  state.feed = feed;
  state.episodes = feed.episodes || [];
  state.selected = null;
  state.checked.clear();
  $("feed-title").textContent = feed.title;
  $("feed-name").textContent = feed.title;
  $("feed-description").textContent = feed.description || "没有节目简介";
  $("feed-monogram").textContent = feed.title.trim().slice(0, 1).toUpperCase() || "P";
  $("episode-count").textContent = String(state.episodes.length);
  $("episode-search").value = "";
  if (feed.image && /^https?:/.test(feed.image)) {
    $("feed-image").src = feed.image;
    $("feed-image").alt = `${feed.title} 封面`;
    $("feed-image").classList.remove("hidden");
    $("feed-monogram").classList.add("hidden");
  } else {
    $("feed-image").classList.add("hidden");
    $("feed-monogram").classList.remove("hidden");
  }
  renderEpisodes(state.episodes);
  updateBatchBar();
  $("episodes-empty").classList.add("hidden");
  $("episodes-content").classList.remove("hidden");
  $("selection-panel").classList.add("hidden");
}

function filterEpisodes(query) {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return state.episodes;
  return state.episodes.filter((episode) => `${episode.title} ${episode.description}`.toLocaleLowerCase().includes(needle));
}

function renderEpisodes(items) {
  const list = $("episode-list");
  list.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.style.padding = "22px";
    empty.textContent = "没有匹配的单集。";
    list.append(empty);
    return;
  }
  items.forEach((episode) => {
    const row = document.createElement("div");
    row.className = "episode-item";
    row.setAttribute("role", "listitem");
    if (state.selected?.id === episode.id) row.classList.add("selected");

    const check = document.createElement("input");
    check.type = "checkbox";
    check.className = "episode-check";
    check.checked = state.checked.has(episode.id);
    check.setAttribute("aria-label", `选择 ${episode.title}`);
    check.addEventListener("click", (event) => event.stopPropagation());
    check.addEventListener("change", () => {
      if (check.checked) state.checked.add(episode.id);
      else state.checked.delete(episode.id);
      updateBatchBar();
    });

    const title = document.createElement("strong");
    title.textContent = episode.title;
    const meta = document.createElement("span");
    meta.className = "episode-meta";
    meta.textContent = `${formatDate(episode.published)} · ${formatDuration(episode.duration_seconds)}`;
    const description = document.createElement("small");
    description.textContent = episode.description || "无单集简介";

    row.append(check, title, meta, description);
    row.addEventListener("click", () => selectEpisode(episode));
    list.append(row);
  });
}

function selectEpisode(episode) {
  state.selected = episode;
  renderEpisodes(filterEpisodes($("episode-search").value));
  $("selected-date").textContent = `${formatDate(episode.published)} · ${formatDuration(episode.duration_seconds)}`;
  $("selected-title").textContent = episode.title;
  $("selected-description").textContent = episode.description || "该单集没有简介。";
  $("source-audio").src = episode.audio_url;
  $("selection-panel").classList.remove("hidden");
  $("selection-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function updateBatchBar() {
  const count = state.checked.size;
  $("batch-bar").classList.toggle("hidden", count === 0);
  $("batch-count").textContent = `已选 ${count} 期`;
}

function stageEpisodes(episodes) {
  if (!episodes.length) return;
  state.staged = [...episodes];
  renderStaged();
  goTo("studio");
}

/* ================= 制作屏：待译配与启动 ================= */

function renderStaged() {
  const list = $("staged-list");
  list.replaceChildren();
  $("staged-empty").classList.toggle("hidden", state.staged.length > 0);
  state.staged.forEach((episode, index) => {
    const chip = document.createElement("span");
    chip.className = "staged-chip";
    const label = document.createElement("span");
    label.textContent = episode.title;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "✕";
    remove.setAttribute("aria-label", `移除 ${episode.title}`);
    remove.addEventListener("click", () => {
      state.staged.splice(index, 1);
      renderStaged();
    });
    chip.append(label, remove);
    list.append(chip);
  });
}

function collectJobConfig() {
  return {
    translation_provider: $("translation-provider").value,
    translation_model: $("translation-model").value,
    speaker_diarization_enabled: $("speaker-diarization-enabled").checked,
    speaker_identity_enabled: $("speaker-identity-enabled").checked,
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
    voice_clone_mode: $("voice-clone-mode").value,
    voice_clone_authorized: $("voice-clone-authorized").checked,
  };
}

async function startBatch() {
  message($("start-message"), "");
  if (!state.staged.length) return message($("start-message"), "请先在「选集」勾选要译配的单集");
  if (!state.feed) return message($("start-message"), "请先读取一个播客节目");
  if (!$("rights-confirmed").checked) return message($("start-message"), "请先确认个人译配权限");
  if ($("voice-clone-mode").value !== "off" && !$("voice-clone-authorized").checked) {
    return message($("start-message"), "已开启声音克隆但未勾选授权确认，请先到「设置 → 声音克隆」勾选授权");
  }
  const button = $("start-job");
  button.disabled = true;
  const config = collectJobConfig();
  const created = [];
  const failures = [];
  try {
    for (const episode of state.staged) {
      const payload = {
        rss_url: state.feed.url,
        feed_title: state.feed.title,
        feed_description: state.feed.description || "",
        feed_image: state.feed.image || "",
        episode,
        rights_confirmed: true,
        qwen_api_key: $("qwen-key").value.trim(),
        qwen_host: $("qwen-host").value.trim(),
        deepseek_api_key: $("deepseek-key").value.trim(),
        deepseek_host: $("deepseek-host").value.trim(),
        config,
      };
      try {
        const job = await api("/api/jobs", { method: "POST", body: JSON.stringify(payload) });
        created.push(job);
      } catch (error) {
        failures.push(`「${episode.title}」：${error.message}`);
      }
    }
    $("qwen-key").value = "";
    $("deepseek-key").value = "";
    if (created.length) {
      state.staged = [];
      state.checked.clear();
      renderStaged();
      updateBatchBar();
      if (state.feed) renderEpisodes(filterEpisodes($("episode-search").value));
      openJobProgress(created[0]);
      startPolling();
      loadHistory();
    }
    if (failures.length) {
      message($("start-message"), `已加入队列 ${created.length} 期，${failures.length} 期启动失败 — ${failures.join("；")}`);
    } else {
      message($("start-message"), `已加入队列 ${created.length} 期，后端将逐个制作`, true);
    }
  } finally {
    button.disabled = false;
  }
}

/* ================= 制作屏：队列与进度 ================= */

function workingJobs() {
  return state.knownJobs.filter((job) => ["queued", "running"].includes(job.status));
}

function updateNavDot() {
  $("nav-studio-dot").classList.toggle("hidden", workingJobs().length === 0);
}

async function refreshQueue() {
  try {
    const { jobs } = await api("/api/jobs");
    state.knownJobs = jobs || [];
  } catch (_) {
    return;
  }
  renderQueueList();
  updateNavDot();
}

function renderQueueList() {
  const active = workingJobs();
  const section = $("queue-section");
  const list = $("queue-list");
  list.replaceChildren();
  section.classList.toggle("hidden", active.length === 0);
  active.forEach((job) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "queue-item";
    if (job.job_id === state.activeJob) item.classList.add("watching");
    const dot = document.createElement("span");
    dot.className = `queue-status ${job.status}`;
    const title = document.createElement("strong");
    title.textContent = job.title || "未命名任务";
    const stateLabel = document.createElement("span");
    stateLabel.className = "queue-state-label";
    stateLabel.textContent = STATUS_LABELS[job.status] || "处理中";
    const progress = document.createElement("span");
    progress.className = "queue-progress";
    progress.textContent = `${job.progress || 0}%`;
    item.append(dot, title, stateLabel, progress);
    item.addEventListener("click", () => openJobProgress(job));
    list.append(item);
  });
}

function eventLine(event) {
  const item = document.createElement("li");
  const eventTime = event.time ? new Date(event.time * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  item.textContent = `${eventTime}${eventTime ? " · " : ""}${event.message}`;
  return item;
}

function renderJob(job) {
  const view = state.jobView;
  const isNewJob = view.id !== job.job_id;
  if (isNewJob) {
    view.id = job.job_id;
    view.trackerKey = "";
    view.eventCount = 0;
    $("job-events").replaceChildren();
  }

  $("progress-title").textContent = job.title || "任务进度";
  $("job-message").textContent = job.message;
  $("job-percent").textContent = `${job.progress}%`;
  $("progress-bar").style.width = `${job.progress}%`;
  $("overall-progress").setAttribute("aria-valuenow", String(job.progress || 0));
  $("job-status-dot").style.background = job.status === "failed" ? "var(--red)" : job.status === "completed" ? "var(--mint)" : "var(--amber)";

  const activeStage = stageForJob(job);
  const activeIndex = JOB_STAGES.findIndex((item) => item.id === activeStage.id);
  const completedStages = job.status === "completed" ? JOB_STAGES.length : Math.max(0, activeIndex);
  $("job-completed-count").textContent = `${completedStages}/${JOB_STAGES.length} 个阶段 · ${job.progress}%`;

  // 阶段步骤条：只在阶段或状态变化时重建，避免轮询闪烁
  const trackerKey = `${activeStage.id}:${job.status}`;
  if (trackerKey !== view.trackerKey) {
    view.trackerKey = trackerKey;
    const tracker = $("job-stage-tracker");
    tracker.replaceChildren();
    JOB_STAGES.forEach((stage, index) => {
      const item = document.createElement("li");
      item.textContent = stage.label;
      if (job.status === "completed" || index < activeIndex) item.className = "done";
      else if (index === activeIndex) item.className = job.status === "failed" ? "failed" : "active";
      tracker.append(item);
    });
  }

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

  // 活动记录：增量 prepend，不整树重建
  const events = $("job-events");
  const all = job.events || [];
  if (!isNewJob && all.length < view.eventCount) {
    events.replaceChildren();
    view.eventCount = 0;
  }
  if (all.length > view.eventCount) {
    const fresh = all.slice(view.eventCount);
    for (let index = fresh.length - 1; index >= 0; index -= 1) {
      events.prepend(eventLine(fresh[index]));
    }
    view.eventCount = all.length;
  }

  if (job.status === "completed" && job.media?.mp3) {
    $("job-result").classList.remove("hidden");
    $("result-title").textContent = job.title;
    if ($("result-audio").getAttribute("src") !== job.media.mp3) $("result-audio").src = job.media.mp3;
    const openButton = $("result-open-folder");
    openButton.onclick = () => openFolder(job.job_id, openButton, $("result-folder-message"));
  } else {
    $("job-result").classList.add("hidden");
  }
}

function openJobProgress(job) {
  state.activeJob = job.job_id;
  $("progress-section").classList.remove("hidden");
  renderJob(job);
  if (["queued", "running"].includes(job.status)) startPolling();
  if (state.view === "studio") {
    $("progress-section").scrollIntoView({ behavior: "smooth", block: "start" });
  } else {
    goTo("studio");
  }
}

function startPolling() {
  if (state.pollTimer) return;
  pollTick();
  state.pollTimer = setInterval(pollTick, 2000);
}

function stopPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = null;
}

async function pollTick() {
  let activeWorking = false;
  let reachedTerminal = false;
  if (state.activeJob) {
    try {
      const job = await api(`/api/jobs/${encodeURIComponent(state.activeJob)}`);
      renderJob(job);
      if (["queued", "running"].includes(job.status)) activeWorking = true;
      if (["completed", "failed"].includes(job.status)) reachedTerminal = true;
    } catch (_) { /* 下一轮轮询会重试 */ }
  }
  let createActiveWorking = false;
  if (state.activeCreateJob) {
    try {
      const job = await api(`/api/create/jobs/${encodeURIComponent(state.activeCreateJob)}`);
      renderCreateJob(job);
      if (["queued", "running"].includes(job.status)) createActiveWorking = true;
      if (["completed", "failed"].includes(job.status)) reachedTerminal = true;
    } catch (_) { /* 下一轮轮询会重试 */ }
  }
  await refreshQueue();
  await refreshCreateQueue();
  if (reachedTerminal) loadHistory();
  if (!activeWorking && !createActiveWorking && workingJobs().length === 0 && createWorkingJobs().length === 0) stopPolling();
}

/* ================= 创作屏 ================= */

function updateCreateMinutes() {
  const minutes = Number($("create-minutes").value);
  $("create-minutes-value").textContent = `${minutes} 分钟 · 约 ${minutes * 250} 字`;
}

function setCreateFormat(format) {
  state.createFormat = format;
  document.querySelectorAll(".segment").forEach((button) => {
    const active = button.dataset.format === format;
    button.classList.toggle("active", active);
    button.setAttribute("aria-checked", String(active));
  });
  $("create-guest-row").classList.toggle("hidden", format !== "dialogue");
  updateCreateCloneWarning();
}

async function loadCreateVoices() {
  try {
    const data = await api("/api/create/voices");
    state.createVoices = {
      system: data.system || [],
      cloned: data.cloned || [],
      local_clone_ready: Boolean(data.local_clone_ready),
    };
    populateCreateVoices();
  } catch (_) { /* 声纹加载失败不阻塞界面 */ }
}

function populateCreateVoices() {
  state.createVoiceMap = {};
  const { system, cloned, local_clone_ready } = state.createVoices;
  [$("create-voice-host"), $("create-voice-guest")].forEach((select) => {
    const previous = select.value;
    select.replaceChildren();
    const systemGroup = document.createElement("optgroup");
    systemGroup.label = "系统声线";
    system.forEach((voice) => {
      const value = `system|${voice.id}`;
      state.createVoiceMap[value] = { kind: "system", voice: voice.id, label: voice.label };
      systemGroup.add(new Option(`${voice.label}｜${voice.profile}`, value));
    });
    select.append(systemGroup);
    if (cloned.length) {
      const cloneGroup = document.createElement("optgroup");
      cloneGroup.label = "克隆声纹";
      cloned.forEach((voice) => {
        const kindLabel = voice.kind === "qwen-clone" ? "云端克隆" : "本机克隆";
        const value = `${voice.kind}|${voice.voice || voice.ref_audio}`;
        state.createVoiceMap[value] = { kind: voice.kind, voice: voice.voice || "", ref_audio: voice.ref_audio || "", label: voice.label };
        const option = new Option(`${voice.label}（${kindLabel}）`, value);
        if (voice.kind === "local-clone" && !local_clone_ready) {
          option.disabled = true;
          option.textContent = `${voice.label}（本机克隆 · 本机服务未启动）`;
        }
        cloneGroup.add(option);
      });
      select.append(cloneGroup);
    }
    if (previous && state.createVoiceMap[previous]) select.value = previous;
  });
  updateCreateCloneWarning();
}

function createRoleVoice(selectId) {
  const value = $(selectId).value;
  const info = state.createVoiceMap[value];
  if (!info) return null;
  if (info.kind === "local-clone") return { kind: "local-clone", ref_audio: info.ref_audio };
  return { kind: info.kind, voice: info.voice };
}

function createUsesClone() {
  const host = state.createVoiceMap[$("create-voice-host").value];
  const guest = state.createVoiceMap[$("create-voice-guest").value];
  const hostClone = host && host.kind !== "system";
  const guestClone = state.createFormat === "dialogue" && guest && guest.kind !== "system";
  return Boolean(hostClone || guestClone);
}

function updateCreateCloneWarning() {
  const blocked = createUsesClone() && state.settings?.voice_clone_authorized !== true;
  $("create-clone-warning").classList.toggle("hidden", !blocked);
  return blocked;
}

async function startCreate(event) {
  event.preventDefault();
  message($("create-message"), "");
  const topic = $("create-topic").value.trim();
  if (!topic) return message($("create-message"), "请先填写节目主题");
  if (createUsesClone() && state.settings?.voice_clone_authorized !== true) {
    updateCreateCloneWarning();
    return message($("create-message"), "已选择克隆声纹但未确认授权，请先到「设置 → 声音克隆」勾选授权");
  }
  if (!$("create-rights").checked) return message($("create-message"), "请先勾选原创确认");

  const role_voices = { host: createRoleVoice("create-voice-host") };
  if (!role_voices.host) return message($("create-message"), "请先选择主播声纹");
  if (state.createFormat === "dialogue") {
    const guest = createRoleVoice("create-voice-guest");
    if (!guest) return message($("create-message"), "双人对谈需要选择嘉宾声纹");
    role_voices.guest = guest;
  }

  const button = $("create-start");
  button.disabled = true;
  try {
    const job = await api("/api/create/jobs", {
      method: "POST",
      body: JSON.stringify({
        topic,
        format: state.createFormat,
        target_minutes: Number($("create-minutes").value),
        style_prompt: $("create-style").value.trim(),
        reference_text: $("create-reference").value.trim(),
        search: $("create-search").checked,
        script_provider: $("create-script-provider").value,
        role_voices,
        intro_music: $("create-intro-music").value.trim(),
        outro_music: $("create-outro-music").value.trim(),
        teaser: $("create-teaser").checked,
        rights_confirmed: true,
        voice_clone_authorized: Boolean(state.settings?.voice_clone_authorized),
        qwen_api_key: $("qwen-key").value.trim(),
        deepseek_api_key: $("deepseek-key").value.trim(),
      }),
    });
    $("qwen-key").value = "";
    $("deepseek-key").value = "";
    message($("create-message"), "已加入创作队列", true);
    openCreateJobProgress(job);
    startPolling();
    loadHistory();
  } catch (error) {
    message($("create-message"), error.message);
  } finally {
    button.disabled = false;
  }
}

function createWorkingJobs() {
  return state.createJobs.filter((job) => ["queued", "running"].includes(job.status));
}

async function refreshCreateQueue() {
  try {
    const { jobs } = await api("/api/create/jobs");
    state.createJobs = jobs || [];
  } catch (_) {
    return;
  }
  renderCreateQueueList();
  $("nav-create-dot").classList.toggle("hidden", createWorkingJobs().length === 0);
}

function renderCreateQueueList() {
  const active = createWorkingJobs();
  const section = $("create-queue-section");
  const list = $("create-queue-list");
  list.replaceChildren();
  section.classList.toggle("hidden", active.length === 0);
  active.forEach((job) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "queue-item";
    if (job.job_id === state.activeCreateJob) item.classList.add("watching");
    const dot = document.createElement("span");
    dot.className = `queue-status ${job.status}`;
    const title = document.createElement("strong");
    title.textContent = job.title || "未命名创作";
    const stateLabel = document.createElement("span");
    stateLabel.className = "queue-state-label";
    stateLabel.textContent = STATUS_LABELS[job.status] || "处理中";
    const progress = document.createElement("span");
    progress.className = "queue-progress";
    progress.textContent = `${job.progress || 0}%`;
    item.append(dot, title, stateLabel, progress);
    item.addEventListener("click", () => openCreateJobProgress(job));
    list.append(item);
  });
}

function renderCreateJob(job) {
  const view = state.createJobView;
  const isNewJob = view.id !== job.job_id;
  if (isNewJob) {
    view.id = job.job_id;
    view.trackerKey = "";
    view.eventCount = 0;
    $("create-job-events").replaceChildren();
  }

  $("create-progress-title").textContent = job.title || "创作进度";
  $("create-job-message").textContent = job.message;
  $("create-job-percent").textContent = `${job.progress}%`;
  $("create-progress-bar").style.width = `${job.progress}%`;
  $("create-overall-progress").setAttribute("aria-valuenow", String(job.progress || 0));
  $("create-job-status-dot").style.background = job.status === "failed" ? "var(--red)" : job.status === "completed" ? "var(--mint)" : "var(--amber)";

  const activeStage = stageForCreateJob(job);
  const activeIndex = CREATE_STAGES.findIndex((item) => item.id === activeStage.id);
  const completedStages = job.status === "completed" ? CREATE_STAGES.length : Math.max(0, activeIndex);
  $("create-job-completed-count").textContent = `${completedStages}/${CREATE_STAGES.length} 个阶段 · ${job.progress}%`;

  // 阶段步骤条：只在阶段或状态变化时重建，避免轮询闪烁
  const trackerKey = `${activeStage.id}:${job.status}`;
  if (trackerKey !== view.trackerKey) {
    view.trackerKey = trackerKey;
    const tracker = $("create-job-stage-tracker");
    tracker.replaceChildren();
    CREATE_STAGES.forEach((stage, index) => {
      const item = document.createElement("li");
      item.textContent = stage.label;
      if (job.status === "completed" || index < activeIndex) item.className = "done";
      else if (index === activeIndex) item.className = job.status === "failed" ? "failed" : "active";
      tracker.append(item);
    });
  }

  const detail = job.stage_progress || {};
  const current = Number(detail.current || 0);
  const total = detail.total == null ? null : Number(detail.total);
  const unit = detail.unit || "项";
  const stagePercent = total > 0 ? Math.min(100, Math.round(current / total * 100)) : 0;
  $("create-job-stage-name").textContent = detail.label || activeStage.label;
  $("create-job-stage-detail").textContent = detail.detail || job.message || "正在处理";
  $("create-job-stage-count").textContent = total == null ? "等待服务返回" : `${current}/${total} ${unit}`;
  $("create-job-detail-current").textContent = total == null ? `${current} ${unit}` : `${current}/${total} ${unit}`;
  $("create-job-stage-bar").style.width = `${stagePercent}%`;
  $("create-stage-progress").classList.toggle("indeterminate", total == null && job.status === "running");
  $("create-stage-progress").setAttribute("aria-valuenow", String(stagePercent));
  $("create-job-last-activity").textContent = relativeActivity(Number(detail.last_activity_at || job.updated_at || 0));

  // 活动记录：增量 prepend，不整树重建
  const events = $("create-job-events");
  const all = job.events || [];
  if (!isNewJob && all.length < view.eventCount) {
    events.replaceChildren();
    view.eventCount = 0;
  }
  if (all.length > view.eventCount) {
    const fresh = all.slice(view.eventCount);
    for (let index = fresh.length - 1; index >= 0; index -= 1) {
      events.prepend(eventLine(fresh[index]));
    }
    view.eventCount = all.length;
  }

  if (job.status === "completed" && job.media?.mp3) {
    $("create-job-result").classList.remove("hidden");
    $("create-result-title").textContent = job.title;
    if ($("create-result-audio").getAttribute("src") !== job.media.mp3) $("create-result-audio").src = job.media.mp3;
    loadShownotes(job.media.shownotes);
    const openButton = $("create-result-open-folder");
    openButton.onclick = () => openFolder(job.job_id, openButton, $("create-result-folder-message"), "/api/create/jobs");
  } else {
    $("create-job-result").classList.add("hidden");
  }
}

async function loadShownotes(url) {
  const pre = $("create-shownotes");
  if (!url) {
    $("create-shownotes-wrap").classList.add("hidden");
    return;
  }
  $("create-shownotes-wrap").classList.remove("hidden");
  if (pre.dataset.loaded === url) return;
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`读取失败（${response.status}）`);
    pre.textContent = await response.text();
    pre.dataset.loaded = url;
  } catch (_) {
    pre.textContent = "Show Notes 读取失败。";
  }
}

function openCreateJobProgress(job) {
  state.activeCreateJob = job.job_id;
  $("create-progress-section").classList.remove("hidden");
  renderCreateJob(job);
  if (["queued", "running"].includes(job.status)) startPolling();
  if (state.view === "create") {
    $("create-progress-section").scrollIntoView({ behavior: "smooth", block: "start" });
  } else {
    goTo("create");
  }
}

/* ================= 声纹屏 ================= */

const vpRecorder = {
  stream: null,
  recorder: null,
  chunks: [],
  timer: null,
  startAt: 0,
  blob: null,
  url: null,
  format: "webm",
  seconds: 0,
};
let vpImportTimer = null;

function vpRecordingSupported() {
  return Boolean(navigator.mediaDevices?.getUserMedia) && typeof MediaRecorder !== "undefined";
}

function initVoiceprintRecorder() {
  if (vpRecordingSupported()) return;
  $("vp-record-unsupported").classList.remove("hidden");
  $("vp-recorder-ui").classList.add("hidden");
}

function vpSetRecordStatus(text, kind = "") {
  const target = $("vp-record-status");
  target.textContent = text;
  target.className = `vp-status-line${kind ? ` ${kind}` : ""}`;
}

async function vpStartRecording() {
  vpSetRecordStatus("");
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const mime = ["audio/webm;codecs=opus", "audio/webm"].find((type) => MediaRecorder.isTypeSupported(type)) || "";
    const recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    vpRecorder.stream = stream;
    vpRecorder.recorder = recorder;
    vpRecorder.chunks = [];
    vpRecorder.format = (recorder.mimeType || mime).includes("webm") ? "webm" : "wav";
    recorder.addEventListener("dataavailable", (event) => {
      if (event.data.size) vpRecorder.chunks.push(event.data);
    });
    recorder.addEventListener("stop", vpRecordingStopped, { once: true });
    recorder.start();
    vpRecorder.startAt = Date.now();
    $("vp-record-button").textContent = "停止录音";
    $("vp-record-again").classList.add("hidden");
    $("vp-record-playback").classList.add("hidden");
    $("vp-submit").disabled = true;
    vpSetRecordStatus("正在录音，请朗读上面任意一段文字…", "ok");
    vpRecorder.timer = window.setInterval(() => {
      const seconds = Math.floor((Date.now() - vpRecorder.startAt) / 1000);
      $("vp-record-timer").textContent = `${seconds} 秒`;
    }, 500);
  } catch (_) {
    vpSetRecordStatus("无法使用麦克风，请检查系统麦克风权限，或改用下方导入音频。", "bad");
  }
}

function vpStopRecording() {
  if (vpRecorder.recorder && vpRecorder.recorder.state !== "inactive") vpRecorder.recorder.stop();
  if (vpRecorder.stream) vpRecorder.stream.getTracks().forEach((track) => track.stop());
  if (vpRecorder.timer) window.clearInterval(vpRecorder.timer);
  vpRecorder.timer = null;
}

function vpRecordingStopped() {
  const seconds = Math.round((Date.now() - vpRecorder.startAt) / 1000);
  vpRecorder.seconds = seconds;
  vpRecorder.blob = new Blob(vpRecorder.chunks, { type: vpRecorder.recorder?.mimeType || "audio/webm" });
  if (vpRecorder.url) URL.revokeObjectURL(vpRecorder.url);
  vpRecorder.url = URL.createObjectURL(vpRecorder.blob);
  const playback = $("vp-record-playback");
  playback.src = vpRecorder.url;
  playback.classList.remove("hidden");
  $("vp-record-button").textContent = "开始录音";
  $("vp-record-again").classList.remove("hidden");
  $("vp-record-timer").textContent = `已录 ${seconds} 秒`;
  if (seconds < 15) {
    $("vp-submit").disabled = true;
    vpSetRecordStatus(`只录到 ${seconds} 秒，不足 15 秒，请重录。`, "bad");
  } else if (seconds > 60) {
    $("vp-submit").disabled = true;
    vpSetRecordStatus(`录了 ${seconds} 秒，超过 60 秒上限，请重录。`, "bad");
  } else {
    $("vp-submit").disabled = false;
    vpSetRecordStatus(`已录 ${seconds} 秒，可以先试听，满意后保存。`, "ok");
  }
}

function vpResetRecording() {
  vpRecorder.blob = null;
  vpRecorder.seconds = 0;
  if (vpRecorder.url) URL.revokeObjectURL(vpRecorder.url);
  vpRecorder.url = null;
  $("vp-record-playback").classList.add("hidden");
  $("vp-record-playback").removeAttribute("src");
  $("vp-record-timer").textContent = "0 秒";
  $("vp-record-again").classList.add("hidden");
  $("vp-submit").disabled = true;
  vpSetRecordStatus("");
}

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve(String(reader.result).split(",")[1] || ""));
    reader.addEventListener("error", () => reject(new Error("录音读取失败")));
    reader.readAsDataURL(blob);
  });
}

async function vpSubmit() {
  message($("vp-submit-message"), "");
  if (!vpRecorder.blob) return message($("vp-submit-message"), "请先录制一段人声");
  if (vpRecorder.seconds < 15 || vpRecorder.seconds > 60) {
    return message($("vp-submit-message"), "录音时长需要在 15–60 秒之间，请重录");
  }
  const label = $("vp-label").value.trim() || "我的声音";
  const button = $("vp-submit");
  button.disabled = true;
  const original = button.querySelector("span").textContent;
  button.querySelector("span").textContent = "正在保存…";
  try {
    const audio = await blobToBase64(vpRecorder.blob);
    await api("/api/voiceprints", {
      method: "POST",
      body: JSON.stringify({
        label,
        audio,
        format: vpRecorder.format,
        enroll_cloud: $("vp-enroll-cloud").checked,
      }),
    });
    message($("vp-submit-message"), `已保存声纹「${label}」`, true);
    vpResetRecording();
    loadVoiceprints();
  } catch (error) {
    message($("vp-submit-message"), error.message);
  } finally {
    button.querySelector("span").textContent = original;
    button.disabled = !vpRecorder.blob;
  }
}

async function vpImport() {
  message($("vp-import-message"), "");
  const path = $("vp-import-path").value.trim();
  if (!path) return message($("vp-import-message"), "请填写音频文件的本机路径");
  const button = $("vp-import-submit");
  button.disabled = true;
  $("vp-import-progress-wrap").classList.remove("hidden");
  $("vp-import-bar").style.width = "0%";
  $("vp-import-detail").textContent = "正在提交…";
  try {
    const { task_id } = await api("/api/voiceprints/import", {
      method: "POST",
      body: JSON.stringify({ path, enroll_cloud: $("vp-import-enroll-cloud").checked }),
    });
    vpPollImport(task_id);
  } catch (error) {
    message($("vp-import-message"), error.message);
    $("vp-import-progress-wrap").classList.add("hidden");
    button.disabled = false;
  }
}

function vpPollImport(taskId) {
  if (vpImportTimer) window.clearInterval(vpImportTimer);
  const tick = async () => {
    try {
      const task = await api(`/api/voiceprints/import/${encodeURIComponent(taskId)}`);
      $("vp-import-bar").style.width = `${Number(task.progress || 0)}%`;
      $("vp-import-detail").textContent = task.detail || "正在识别…";
      if (task.status === "completed") {
        window.clearInterval(vpImportTimer);
        vpImportTimer = null;
        const count = Number(task.result?.count || 0);
        message($("vp-import-message"), `识别出 ${count} 个声纹，已加入声纹库`, true);
        $("vp-import-detail").textContent = "识别完成";
        $("vp-import-submit").disabled = false;
        loadVoiceprints();
      } else if (task.status === "failed") {
        window.clearInterval(vpImportTimer);
        vpImportTimer = null;
        message($("vp-import-message"), task.detail || "识别失败");
        $("vp-import-submit").disabled = false;
      }
    } catch (_) { /* 下一轮轮询会重试 */ }
  };
  tick();
  vpImportTimer = window.setInterval(tick, 800);
}

async function loadVoiceprints() {
  try {
    const data = await api("/api/voiceprints");
    state.voiceprints = data.voiceprints || [];
    const localReady = Boolean(data.local_clone_ready);
    const status = $("vp-local-status");
    status.textContent = `本机克隆服务：${localReady ? "在线" : "未启动"}`;
    status.className = `vp-status-line ${localReady ? "ok" : ""}`;
    renderVoiceprints();
  } catch (_) { /* 声纹列表加载失败不阻塞界面 */ }
}

function vpKindBadge(kind) {
  const labels = { system: "系统声线", "qwen-clone": "云端克隆", "local-clone": "本机克隆" };
  const badge = document.createElement("span");
  badge.className = `vp-kind ${kind || "none"}`;
  badge.textContent = labels[kind] || "未配声线";
  return badge;
}

async function vpPlayReference(vp, button, audio, statusEl) {
  button.disabled = true;
  statusEl.textContent = "";
  try {
    const { url } = await api(`/api/voiceprints/${encodeURIComponent(vp.feed_key)}/${encodeURIComponent(vp.identity_id)}/reference-url`, { method: "POST", body: "{}" });
    audio.src = url;
    audio.classList.remove("hidden");
    await audio.play().catch(() => {});
  } catch (error) {
    statusEl.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function vpSpeak(vp, input, button, audio, statusEl) {
  const text = input.value.trim();
  statusEl.textContent = "";
  if (!text) {
    statusEl.textContent = "先输入一句想听的话";
    return;
  }
  button.disabled = true;
  const original = button.textContent;
  button.textContent = "合成中…";
  try {
    const { url } = await api(`/api/voiceprints/${encodeURIComponent(vp.feed_key)}/${encodeURIComponent(vp.identity_id)}/speak`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    audio.src = url;
    audio.classList.remove("hidden");
    await audio.play().catch(() => {});
  } catch (error) {
    statusEl.textContent = error.message;
  } finally {
    button.textContent = original;
    button.disabled = false;
  }
}

function vpInlineRename(head, nameEl, vp, statusEl) {
  const input = document.createElement("input");
  input.type = "text";
  input.className = "vp-rename-input";
  input.value = vp.label;
  input.maxLength = 40;
  input.setAttribute("aria-label", "新的声纹名称");
  nameEl.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  const finish = async (commit) => {
    if (done) return;
    done = true;
    const next = input.value.trim();
    if (!commit || !next || next === vp.label) {
      input.replaceWith(nameEl);
      return;
    }
    try {
      await api(`/api/voiceprints/${encodeURIComponent(vp.feed_key)}/${encodeURIComponent(vp.identity_id)}/rename`, {
        method: "POST",
        body: JSON.stringify({ label: next }),
      });
      loadVoiceprints();
    } catch (error) {
      statusEl.textContent = error.message;
      input.replaceWith(nameEl);
    }
  };
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") finish(true);
    if (event.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));
}

async function vpDelete(vp, button) {
  const confirmed = window.confirm(`确定删除声纹「${vp.label}」？此操作不可恢复。`);
  if (!confirmed) return;
  button.disabled = true;
  try {
    await api(`/api/voiceprints/${encodeURIComponent(vp.feed_key)}/${encodeURIComponent(vp.identity_id)}/delete`, { method: "POST", body: "{}" });
    loadVoiceprints();
  } catch (error) {
    button.textContent = error.message;
    window.setTimeout(() => {
      button.textContent = "删除";
      button.disabled = false;
    }, 2600);
  }
}

function renderVoiceprints() {
  const list = $("vp-list");
  list.replaceChildren();
  if (!state.voiceprints.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "还没有声纹。录制一段声音或导入音频开始。";
    list.append(empty);
    return;
  }
  state.voiceprints.forEach((vp) => {
    const row = document.createElement("article");
    row.className = "vp-row";

    const head = document.createElement("div");
    head.className = "vp-row-head";
    const name = document.createElement("strong");
    name.className = "vp-name";
    name.textContent = vp.label;
    name.title = "点击重命名";
    const status = document.createElement("span");
    status.className = "vp-row-status";
    status.setAttribute("role", "status");
    name.addEventListener("click", () => vpInlineRename(head, name, vp, status));
    head.append(name, vpKindBadge(vp.kind || ""));
    if (vp.own) {
      const own = document.createElement("span");
      own.className = "vp-own";
      own.textContent = "我的声纹";
      head.append(own);
    }

    const meta = document.createElement("div");
    meta.className = "vp-meta";
    const source = document.createElement("span");
    source.textContent = `来源：${vp.own ? "我的声纹" : vp.source || "未知节目"}`;
    const samples = document.createElement("span");
    samples.textContent = `${Number(vp.sample_count || 0)} 个样本`;
    const updated = document.createElement("span");
    updated.textContent = vp.updated_at ? `更新于 ${new Date(vp.updated_at * 1000).toLocaleString("zh-CN")}` : "";
    meta.append(source, samples, updated);

    const audio = document.createElement("audio");
    audio.controls = true;
    audio.preload = "none";
    audio.classList.add("hidden");

    const actions = document.createElement("div");
    actions.className = "vp-actions";
    const playButton = document.createElement("button");
    playButton.type = "button";
    playButton.className = "view-progress-button";
    playButton.textContent = "▶ 试听原声";
    playButton.addEventListener("click", () => vpPlayReference(vp, playButton, audio, status));
    actions.append(playButton);

    const speakWrap = document.createElement("div");
    speakWrap.className = "vp-speak";
    const speakInput = document.createElement("input");
    speakInput.type = "text";
    speakInput.maxLength = 120;
    speakInput.placeholder = "输入一句想听的话…";
    speakInput.setAttribute("aria-label", `让 ${vp.label} 说一句话`);
    const speakButton = document.createElement("button");
    speakButton.type = "button";
    speakButton.className = "redo-button";
    speakButton.textContent = "说一句话";
    speakButton.addEventListener("click", () => vpSpeak(vp, speakInput, speakButton, audio, status));
    speakInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") vpSpeak(vp, speakInput, speakButton, audio, status);
    });
    speakWrap.append(speakInput, speakButton);
    actions.append(speakWrap);

    const renameButton = document.createElement("button");
    renameButton.type = "button";
    renameButton.className = "tool-button";
    renameButton.textContent = "重命名";
    renameButton.addEventListener("click", () => vpInlineRename(head, name, vp, status));
    actions.append(renameButton);

    if (vp.own) {
      const deleteButton = document.createElement("button");
      deleteButton.type = "button";
      deleteButton.className = "tool-button";
      deleteButton.textContent = "删除";
      deleteButton.addEventListener("click", () => vpDelete(vp, deleteButton));
      actions.append(deleteButton);
    }

    row.append(head, meta, audio, actions, status);
    list.append(row);
  });
}

/* ================= 打开成品文件夹 ================= */

function flashButton(button, text, restoreAfter = 2600) {
  const original = button.dataset.originalText || button.textContent.trim();
  button.dataset.originalText = original;
  button.textContent = text;
  window.setTimeout(() => {
    button.textContent = original;
    delete button.dataset.originalText;
  }, restoreAfter);
}

async function openFolder(jobId, button, statusEl = null, basePath = "/api/jobs") {
  button.disabled = true;
  try {
    await api(`${basePath}/${encodeURIComponent(jobId)}/open-folder`, { method: "POST", body: "{}" });
    if (statusEl) message(statusEl, "已打开文件夹", true);
    flashButton(button, "已打开文件夹");
  } catch (error) {
    if (statusEl) message(statusEl, error.message);
    flashButton(button, error.message, 3200);
  } finally {
    button.disabled = false;
  }
}

/* ================= 作品库 ================= */

async function resumeJob(jobId, button) {
  button.disabled = true;
  const original = button.textContent;
  button.textContent = "正在恢复…";
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}/resume`, {
      method: "POST",
      body: JSON.stringify({ config: collectJobConfig() }),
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
      body: JSON.stringify({ config: collectJobConfig() }),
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
    const [dubResult, createResult] = await Promise.all([
      api("/api/jobs").catch(() => ({ jobs: [] })),
      api("/api/create/jobs").catch(() => ({ jobs: [] })),
    ]);
    const jobs = [...(dubResult.jobs || []), ...(createResult.jobs || [])]
      .sort((a, b) => Number(b.updated_at || 0) - Number(a.updated_at || 0));
    const list = $("history-list");
    list.replaceChildren();
    if (!jobs.length) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "还没有作品。";
      list.append(empty);
      return;
    }
    jobs.forEach((job) => {
      const isCreate = job.kind === "create";
      const card = document.createElement("article");
      card.className = "history-card";
      const header = document.createElement("header");
      const block = document.createElement("div");
      const title = document.createElement("h3");
      title.textContent = job.title;
      if (isCreate) {
        const badge = document.createElement("span");
        badge.className = "kind-badge";
        badge.textContent = "创作";
        title.append(badge);
      }
      const date = document.createElement("span");
      date.textContent = job.updated_at ? new Date(job.updated_at * 1000).toLocaleString("zh-CN") : "历史任务";
      const feed = document.createElement("span");
      feed.className = "history-feed";
      feed.textContent = job.feed_title ? `节目：${job.feed_title}` : isCreate ? "AI 创作节目" : "节目：未分类播客";
      if (job.parent_job_id) feed.textContent += " · 按角色重制版";
      block.append(title, feed, date);
      const status = document.createElement("span");
      status.className = "state";
      if (job.status === "failed") status.classList.add("failed");
      if (["queued", "running"].includes(job.status)) status.classList.add("working");
      status.textContent = `${STATUS_LABELS[job.status] || "处理中"}${job.status === "completed" ? "" : ` · ${job.progress}%`}`;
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
      stageName.textContent = `当前：${job.stage_progress?.label || (isCreate ? stageForCreateJob(job).label : stageForJob(job).label)}`;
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
      } else {
        const note = document.createElement("span");
        note.textContent = job.message;
        card.append(note);
      }

      const actions = document.createElement("div");
      actions.className = "history-actions";
      const view = document.createElement("button");
      view.type = "button";
      view.className = "view-progress-button";
      view.textContent = ["queued", "running"].includes(job.status) ? "查看实时进度" : "查看进度详情";
      view.addEventListener("click", () => (isCreate ? openCreateJobProgress(job) : openJobProgress(job)));
      actions.append(view);
      if (!isCreate && ["failed", "paused"].includes(job.status)) {
        const resume = document.createElement("button");
        resume.type = "button";
        resume.className = "resume-button";
        resume.textContent = "继续制作";
        resume.addEventListener("click", () => resumeJob(job.job_id, resume));
        actions.append(resume);
      }
      if (!isCreate && job.media?.mp3) {
        const redo = document.createElement("button");
        redo.type = "button";
        redo.className = "redo-button";
        redo.textContent = "重新按角色制作";
        redo.addEventListener("click", () => redoAsrJob(job.job_id, redo));
        actions.append(redo);
      }
      if (job.media?.mp3) {
        const openButton = document.createElement("button");
        openButton.type = "button";
        openButton.className = "open-folder-button";
        openButton.textContent = "打开成品文件夹";
        openButton.addEventListener("click", () => openFolder(job.job_id, openButton, null, isCreate ? "/api/create/jobs" : "/api/jobs"));
        actions.append(openButton);
      }
      card.append(actions);
      list.append(card);
    });
  } catch (_) { /* 作品库加载失败不阻塞界面 */ }
}

/* ================= 设置屏 ================= */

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

function cloneModeLabel() {
  const mode = $("voice-clone-mode").value;
  if (mode === "qwen") return "云端克隆";
  if (mode === "local") return "本机克隆";
  return "";
}

function updateSettingsSummary() {
  if (!$("summary-model")) return;
  $("summary-model").textContent = selectedLabel("translation-model");
  const diarization = $("speaker-diarization-enabled").checked
    ? ($("expected-speakers").value === "0" ? "自动分角色" : `按 ${$("expected-speakers").value} 人分角色`)
    : "单一角色";
  const identity = $("speaker-identity-enabled").checked ? "跨期声纹" : "仅本期角色";
  const clone = cloneModeLabel();
  $("summary-voice").textContent = `${selectedLabel("voice-primary")} · ${diarization} · ${identity} · ${Number($("tts-speech-rate").value).toFixed(2)}×${clone ? ` · ${clone}` : ""}`;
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
    speaker_identity_enabled: $("speaker-identity-enabled").checked,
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
    voice_clone_mode: $("voice-clone-mode").value,
    voice_clone_authorized: $("voice-clone-authorized").checked,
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
  const labels = { keychain: "已安全保存", session: "本次已设置", none: "未设置" };
  target.textContent = labels[info.storage] || (info.configured ? "已设置" : "未设置");
  input.placeholder = info.configured ? "已安全设置；留空继续使用" : provider === "qwen" ? "sk-ws-…" : "sk-…";
}

function updateCloneUI() {
  const mode = $("voice-clone-mode").value;
  $("clone-local-hint").classList.toggle("hidden", mode !== "local");
  $("clone-warning").classList.toggle("hidden", mode === "off" || $("voice-clone-authorized").checked);
  updateSettingsSummary();
}

function applySettings(settings) {
  state.settings = settings;
  $("qwen-host").value = settings.qwen_host || "";
  $("deepseek-host").value = settings.deepseek_host || "https://api.deepseek.com";
  $("translation-provider").value = settings.translation_provider || "deepseek";
  updateModels(settings.translation_model || "");
  $("speaker-diarization-enabled").checked = settings.speaker_diarization_enabled !== false;
  $("speaker-identity-enabled").checked = settings.speaker_identity_enabled !== false;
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
  const cloneMode = settings.voice_clone_mode || "off";
  if ([...$("voice-clone-mode").options].some((option) => option.value === cloneMode)) $("voice-clone-mode").value = cloneMode;
  $("voice-clone-authorized").checked = Boolean(settings.voice_clone_authorized);
  applyKeyStatus("qwen", settings.keys?.qwen);
  applyKeyStatus("deepseek", settings.keys?.deepseek);
  updateDiarizationControls();
  updateCloneUI();
  updateSettingsSummary();
  updateCreateCloneWarning();
}

function updateDiarizationControls() {
  const enabled = $("speaker-diarization-enabled").checked;
  $("expected-speakers").disabled = !enabled;
  $("speaker-identity-enabled").disabled = !enabled;
  updateSettingsSummary();
}

async function loadSettings() {
  const settings = await api("/api/settings");
  applySettings(settings);
}

async function saveSettings(event) {
  event.preventDefault();
  if ($("voice-clone-mode").value !== "off" && !$("voice-clone-authorized").checked) {
    showSettingsMessage("已开启声音克隆但未勾选授权确认，请先勾选「我确认拥有每位说话人的明确授权」", "error");
    updateCloneUI();
    return;
  }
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
    loadVoices();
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
    showSettingsMessage("已从内存和系统安全存储清除", "ok");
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

/* ================= 节目声线表 ================= */

async function loadVoices() {
  try {
    const data = await api("/api/voices");
    state.voicesLoaded = true;
    renderVoices(data);
  } catch (_) { /* 声线表加载失败不阻塞界面 */ }
}

function renderVoices(data) {
  const list = $("voices-list");
  list.replaceChildren();
  const feeds = Object.values(data.feeds || {});
  const kindLabels = { system: "系统声线", "qwen-clone": "云端克隆", "local-clone": "本机克隆" };
  const nonEmpty = feeds.filter((feed) => Object.keys(feed.speakers || {}).length > 0);
  if (!nonEmpty.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "还没有固定的声线。完成一次译配后，每个说话人的声线会显示在这里。";
    list.append(empty);
    return;
  }
  nonEmpty.forEach((feed) => {
    const box = document.createElement("div");
    box.className = "voices-feed";
    const title = document.createElement("div");
    title.className = "voices-feed-title";
    title.textContent = feed.feed_title || "未命名播客";
    box.append(title);
    Object.entries(feed.speakers || {}).forEach(([speaker, info]) => {
      const row = document.createElement("div");
      row.className = "voices-row";
      const name = document.createElement("span");
      name.className = "speaker";
      name.textContent = info.identity_label || speaker;
      const kind = document.createElement("span");
      const kindKey = info.kind || "system";
      kind.className = `kind ${kindKey}`;
      kind.textContent = kindLabels[kindKey] || kindKey;
      const label = document.createElement("span");
      label.className = "voice-label";
      const confidence = Number(info.match_score);
      const confidenceText = Number.isFinite(confidence) && confidence > 0
        ? ` · 匹配 ${Math.round(confidence * 100)}%`
        : "";
      label.textContent = `${info.label || info.voice || "—"}${confidenceText}`;
      row.append(name, kind, label);
      box.append(row);
    });
    list.append(box);
  });
}

/* ================= 初始化 ================= */

async function init() {
  window.addEventListener("hashchange", () => showView(currentRoute()));

  $("rss-form").addEventListener("submit", loadFeed);
  $("discovery-search-form").addEventListener("submit", searchDiscovery);
  $("discovery-top").addEventListener("click", loadDiscoveryTop);
  $("discovery-country").addEventListener("change", loadDiscoveryTop);

  $("episode-search").addEventListener("input", (event) => renderEpisodes(filterEpisodes(event.target.value)));
  $("episode-select-all").addEventListener("click", () => {
    state.episodes.forEach((episode) => state.checked.add(episode.id));
    renderEpisodes(filterEpisodes($("episode-search").value));
    updateBatchBar();
  });
  $("episode-select-none").addEventListener("click", () => {
    state.checked.clear();
    renderEpisodes(filterEpisodes($("episode-search").value));
    updateBatchBar();
  });
  $("batch-start").addEventListener("click", () => {
    stageEpisodes(state.episodes.filter((episode) => state.checked.has(episode.id)));
  });
  $("selected-start").addEventListener("click", () => {
    if (state.selected) stageEpisodes([state.selected]);
  });

  $("staged-clear").addEventListener("click", () => {
    state.staged = [];
    renderStaged();
  });
  $("start-job").addEventListener("click", startBatch);
  $("edit-settings").addEventListener("click", () => goTo("settings"));
  $("refresh-history").addEventListener("click", loadHistory);
  document.querySelectorAll(".preset").forEach((button) => button.addEventListener("click", () => applyPreset(button.dataset.preset)));

  $("create-form").addEventListener("submit", startCreate);
  $("create-minutes").addEventListener("input", updateCreateMinutes);
  document.querySelectorAll(".segment").forEach((button) => {
    button.addEventListener("click", () => setCreateFormat(button.dataset.format));
  });
  $("create-voice-host").addEventListener("change", updateCreateCloneWarning);
  $("create-voice-guest").addEventListener("change", updateCreateCloneWarning);

  $("vp-record-button").addEventListener("click", () => {
    if (vpRecorder.recorder && vpRecorder.recorder.state === "recording") vpStopRecording();
    else vpStartRecording();
  });
  $("vp-record-again").addEventListener("click", vpResetRecording);
  $("vp-submit").addEventListener("click", vpSubmit);
  $("vp-import-submit").addEventListener("click", vpImport);

  $("translation-provider").addEventListener("change", () => updateModels());
  $("translation-model").addEventListener("change", updateSettingsSummary);
  $("voice-primary").addEventListener("change", updateSettingsSummary);
  $("voice-secondary").addEventListener("change", updateSettingsSummary);
  $("speaker-diarization-enabled").addEventListener("change", updateDiarizationControls);
  $("speaker-identity-enabled").addEventListener("change", updateSettingsSummary);
  $("expected-speakers").addEventListener("change", updateSettingsSummary);
  $("separation").addEventListener("change", updateSettingsSummary);
  $("voice-clone-mode").addEventListener("change", updateCloneUI);
  $("voice-clone-authorized").addEventListener("change", updateCloneUI);
  $("settings-form").addEventListener("submit", saveSettings);
  $("clear-keys").addEventListener("click", clearSavedKeys);
  $("test-qwen").addEventListener("click", () => testConnection("qwen"));
  $("test-deepseek").addEventListener("click", () => testConnection("deepseek"));
  ["voice-volume", "background-volume", "limiter", "voice-target-lufs", "voice-true-peak-db", "tts-speech-rate", "original-ducking-level", "duck-fade-seconds"].forEach((id) => {
    $(id).addEventListener("input", () => setRange(id, Number($(id).value)));
  });
  $("voice-loudness-enabled").addEventListener("change", updateSettingsSummary);
  $("preserve-tts-speed").addEventListener("change", updateSettingsSummary);

  updateModels();
  applyPreset("balanced");
  updateCloneUI();
  updateCreateMinutes();
  initVoiceprintRecorder();
  $("rss-url").value = localStorage.getItem("podcastDubber.lastRss") || "";
  showView(currentRoute());

  try {
    const health = await api("/api/health");
    populateVoices(health.voice_catalog || []);
    const ffmpegOk = Boolean(health.ffmpeg);
    $("sidebar-ffmpeg-text").textContent = ffmpegOk ? "FFmpeg 就绪" : "FFmpeg 未安装";
    $("sidebar-ffmpeg-dot").classList.add(ffmpegOk ? "ok" : "bad");
    if (!health.ready) message($("rss-message"), "需要先安装 FFmpeg 才能制作音频");
    await loadSavedFeeds();
    await loadSettings();
  } catch (error) {
    $("sidebar-ffmpeg-text").textContent = "服务连接失败";
    $("sidebar-ffmpeg-dot").classList.add("bad");
    message($("rss-message"), error.message);
  }
  loadDiscoveryTop();
  loadHistory();
  loadCreateVoices();
  await refreshQueue();
  await refreshCreateQueue();
  const working = workingJobs();
  const createWorking = createWorkingJobs();
  if (working.length && !state.activeJob) {
    openJobProgress(working[0]);
  } else if (createWorking.length && !state.activeCreateJob) {
    openCreateJobProgress(createWorking[0]);
  }
}

document.addEventListener("DOMContentLoaded", init);
