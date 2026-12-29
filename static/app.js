/* ASTRO // CONTROL - front-end controller */
(function () {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const ICON = (name, cls = "icon") =>
    `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;

  const PAGES = {
    overview: { title: "总览", eyebrow: "MISSION CONTROL" },
    players: { title: "玩家", eyebrow: "CREW MANIFEST" },
    saves: { title: "存档", eyebrow: "WORLD ARCHIVE" },
    config: { title: "配置", eyebrow: "CONTROL DECK" },
    network: { title: "IPv6 联机", eyebrow: "IPV4 + IPV6 LINK" },
    logs: { title: "日志与 RCON", eyebrow: "EVENT STREAM" },
  };

  const CATEGORY_LABELS = {
    Owner: "服主",
    Admin: "管理员",
    Whitelisted: "白名单",
    Blacklisted: "黑名单",
    Unlisted: "访客",
    Pending: "待定",
  };

  const CATEGORY_OPTIONS = ["Unlisted", "Whitelisted", "Admin", "Blacklisted", "Pending"];

  const ASTRO_DEFAULTS = {
    MaximumPlayerCount: "8",
    MaxServerFramerate: "30",
    MaxServerIdleFramerate: "3",
    AutoSaveGameInterval: "900",
    BackupSaveGamesInterval: "7200",
    PlayerActivityTimeout: "0",
  };

  const BOOLEAN_DEFAULTS = {
    bLoadAutoSave: true,
    DenyUnlistedPlayers: false,
    bWaitForPlayersBeforeShutdown: false,
    bDisableServerTravel: false,
    VerbosePlayerProperties: false,
  };

  const state = {
    page: "overview",
    session: { auth_required: false, authenticated: true },
    paused: false,
    timersStarted: false,
    status: null,
    config: null,
    configDirty: false,
    network: null,
    networkLoading: false,
    saves: null,
    actionBusy: false,
    statusErrorNotified: 0,
    logs: { entries: [], local: [], lastId: 0, filter: "all", forceScroll: false },
  };

  // ------------------------------------------------------------------ helpers
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[ch]));
  }

  function boolValue(value, fallback) {
    if (value === undefined || value === null || value === "") return fallback;
    if (typeof value === "boolean") return value;
    return ["1", "true", "yes", "on"].includes(String(value).trim().toLowerCase());
  }

  function setText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = value == null ? "" : String(value);
  }

  function setDisabled(id, disabled) {
    const el = document.getElementById(id);
    if (el) el.disabled = !!disabled;
  }

  function setDot(el, color) {
    if (!el) return;
    el.classList.remove("green", "orange", "red", "gray", "cyan", "violet");
    if (color) el.classList.add(color);
  }

  function formatUptime(seconds) {
    if (seconds === null || seconds === undefined) return "—";
    let total = Math.max(0, Math.floor(Number(seconds) || 0));
    const days = Math.floor(total / 86400);
    total %= 86400;
    const hours = Math.floor(total / 3600);
    total %= 3600;
    const minutes = Math.floor(total / 60);
    const secs = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    if (days > 0) return `${days}天 ${pad(hours)}:${pad(minutes)}`;
    return `${pad(hours)}:${pad(minutes)}:${pad(secs)}`;
  }

  function formatBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
    return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
  }

  function formatDate(iso) {
    if (!iso) return "—";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso);
    return date.toLocaleString("zh-CN", {
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
    });
  }

  function formatClock(iso) {
    if (!iso) return "--:--:--";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "--:--:--";
    return date.toLocaleTimeString("zh-CN", { hour12: false });
  }

  function formatDurationLong(seconds) {
    if (seconds === null || seconds === undefined) return "—";
    let total = Math.max(0, Math.floor(Number(seconds) || 0));
    const days = Math.floor(total / 86400);
    total %= 86400;
    const hours = Math.floor(total / 3600);
    total %= 3600;
    const minutes = Math.floor(total / 60);
    if (days > 0) return `${days} 天 ${hours} 小时`;
    if (hours > 0) return `${hours} 小时 ${minutes} 分`;
    return `${minutes} 分钟`;
  }

  function initials(name) {
    const chars = Array.from(String(name || "?").trim());
    if (chars.length === 0) return "?";
    return chars.slice(0, 2).join("").toUpperCase();
  }

  function categoryLabel(category) {
    return CATEGORY_LABELS[category] || category || "未分类";
  }

  function sourceLabel(source) {
    return { server: "SERVER", panel: "PANEL", rcon: "RCON", ddns: "DDNS" }[source] || String(source || "LOG").toUpperCase();
  }

  function sourceColor(source) {
    return { server: "cyan", panel: "orange", rcon: "violet", ddns: "green" }[source] || "gray";
  }

  function phaseInfo(server, config) {
    const rcon = (server && server.rcon) || {};
    if (!server || !server.running) {
      if (!config || !config.server_dir_exists) {
        return {
          key: "blocked", tag: "OFFLINE", text: "等待配置", pillClass: "",
          title: "等待连接服务器。", sub: "还没有配置服务器目录。请前往“配置”页指定 Astroneer Dedicated Server 的安装位置。",
        };
      }
      return {
        key: "stopped", tag: "OFFLINE", text: "未启动", pillClass: "",
        title: "准备起飞。", sub: "服务器尚未启动。完成检查清单后，点击启动。",
      };
    }
    if (server.external || server.phase === "external") {
      return {
        key: "external", tag: "EXTERNAL", text: "外部运行", pillClass: "live",
        title: "外部服务器运行中。", sub: "面板检测到由其他方式启动的服务器。可通过 RCON 管理；退出面板不会停止它。",
      };
    }
    if (server.initializing) {
      return {
        key: "starting", tag: "IGNITION", text: "启动中", pillClass: "starting",
        title: "引擎点火中。", sub: "正在加载世界并等待 RCON 响应……",
      };
    }
    if (rcon.available) {
      return {
        key: "running", tag: "ONLINE", text: "运行中", pillClass: "live",
        title: "服务器已上线。", sub: "引擎正在运行，世界已就绪。玩家可以开始探索。",
      };
    }
    if (!rcon.enabled) {
      return {
        key: "running-norcon", tag: "ONLINE", text: "运行中", pillClass: "live",
        title: "服务器已上线。", sub: "服务器进程正在运行，但 RCON 尚未启用，玩家数据与保存命令暂不可用。",
      };
    }
    if (server.uptime_seconds !== null && server.uptime_seconds !== undefined && server.uptime_seconds > 45) {
      return {
        key: "running-rcon-error", tag: "ONLINE", text: "运行中", pillClass: "live",
        title: "服务器已上线。", sub: "服务器进程正在运行，但 RCON 连接失败：" + (rcon.error || "请检查 ConsolePort 与 ConsolePassword。"),
      };
    }
    if (server.initializing || !server.phase || server.phase === "starting") {
      return {
        key: "starting", tag: "IGNITION", text: "启动中", pillClass: "starting",
        title: "引擎点火中。", sub: "正在加载世界并等待 RCON 响应……",
      };
    }
    return {
      key: "starting", tag: "IGNITION", text: "启动中", pillClass: "starting",
      title: "引擎点火中。", sub: "正在加载世界并等待 RCON 响应……",
    };
  }

  // ------------------------------------------------------------------- toasts
  function toast(message, type = "info", timeout = 4200) {
    const wrap = $("#toasts");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = String(message);
    wrap.appendChild(el);
    window.setTimeout(() => {
      el.classList.add("leaving");
      window.setTimeout(() => el.remove(), 220);
    }, timeout);
  }

  // -------------------------------------------------------------------- modal
  function openModal(title, bodyHtml, actions) {
    const overlay = $("#modal-overlay");
    if (!overlay) return;
    $("#modal-title").textContent = title;
    const body = $("#modal-body");
    if (bodyHtml instanceof Node) {
      body.replaceChildren(bodyHtml);
    } else {
      body.innerHTML = bodyHtml || "";
    }
    const actionWrap = $("#modal-actions");
    actionWrap.replaceChildren();
    (actions || []).forEach((action) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = action.className || "btn btn-ghost";
      button.textContent = action.label;
      button.addEventListener("click", () => {
        if (action.keepOpen) {
          action.onClick && action.onClick();
          return;
        }
        closeModal();
        if (action.onClick) action.onClick();
      });
      actionWrap.appendChild(button);
    });
    overlay.classList.remove("hidden");
    window.setTimeout(() => {
      const first = actionWrap.querySelector("button");
      if (first) first.focus();
    }, 20);
  }

  function closeModal() {
    const overlay = $("#modal-overlay");
    if (overlay) overlay.classList.add("hidden");
  }

  function confirmModal(title, message, confirmLabel, onConfirm, options = {}) {
    openModal(title, `<p>${esc(message)}</p>`, [
      { label: "取消", className: "btn btn-ghost" },
      { label: confirmLabel || "确认", className: options.danger ? "btn btn-danger" : "btn btn-primary", onClick: onConfirm },
    ]);
  }

  // ---------------------------------------------------------------------- API
  async function request(url, options = {}) {
    const opts = Object.assign({ credentials: "same-origin" }, options);
    if (opts.json !== undefined) {
      opts.headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    let response;
    try {
      response = await fetch(url, opts);
    } catch (error) {
      throw new Error("无法连接面板服务，请确认面板仍在运行。");
    }
    const contentType = response.headers.get("content-type") || "";
    let data = null;
    if (contentType.includes("application/json")) {
      data = await response.json().catch(() => null);
    }
    if (response.status === 401) {
      const message = (data && data.error) || "未登录";
      if (state.session.auth_required && !state.paused) {
        showLogin(message);
      }
      const error = new Error(message);
      error.status = 401;
      error.data = data;
      throw error;
    }
    if (!response.ok) {
      const error = new Error((data && data.error) || `请求失败（${response.status}）`);
      error.status = response.status;
      error.data = data;
      throw error;
    }
    return data;
  }

  function postJSON(url, payload) {
    return request(url, { method: "POST", json: payload || {} });
  }

  function deleteJSON(url) {
    return request(url, { method: "DELETE" });
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (error) {
      // fall through to legacy copy
    }
    try {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      const ok = document.execCommand("copy");
      textarea.remove();
      return ok;
    } catch (error) {
      return false;
    }
  }

  // ------------------------------------------------------------------ sessions
  function showLogin(message) {
    state.paused = true;
    const app = $("#app");
    const login = $("#login-screen");
    if (app) app.classList.add("hidden");
    if (login) login.classList.remove("hidden");
    const error = $("#login-error");
    if (error) error.textContent = message || "";
    const password = $("#login-password");
    if (password) window.setTimeout(() => password.focus(), 30);
  }

  async function loadSession() {
    const response = await fetch("/api/session", { credentials: "same-origin" });
    if (!response.ok) throw new Error("面板服务无响应");
    return response.json();
  }

  async function startApp() {
    state.paused = false;
    state.session = state.session || {};
    state.session.auth_required = !!state.session.auth_required;
    state.session.authenticated = true;
    $("#login-screen").classList.add("hidden");
    $("#app").classList.remove("hidden");
    const logout = $("#logout-btn");
    if (logout) logout.classList.toggle("hidden", !state.session.auth_required);
    if (!state.timersStarted) {
      state.timersStarted = true;
      window.setInterval(() => {
        if (!state.paused && !document.hidden) refreshStatus(false);
      }, 2500);
      window.setInterval(() => {
        if (!state.paused && !document.hidden) loadLogs(false);
      }, 1800);
    }
    await Promise.allSettled([refreshStatus(true), loadLogs(true)]);
    const hash = window.location.hash.replace("#", "");
    const initialPage = PAGES[hash] ? hash : "overview";
    showPage(initialPage, { updateHash: false });
  }

  async function boot() {
    bindEvents();
    try {
      const session = await loadSession();
      state.session = session;
      if (session.auth_required && !session.authenticated) {
        showLogin("");
        return;
      }
      await startApp();
    } catch (error) {
      showLogin(error.message || "无法连接面板服务");
    }
  }

  async function login(event) {
    event.preventDefault();
    const password = $("#login-password").value;
    const button = $("#login-button");
    const errorBox = $("#login-error");
    errorBox.textContent = "";
    if (!password) {
      errorBox.textContent = "请输入访问密码。";
      return;
    }
    button.disabled = true;
    button.textContent = "验证中…";
    try {
      const response = await fetch("/api/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data.error || "访问密码不正确");
      }
      state.session.authenticated = true;
      $("#login-password").value = "";
      await startApp();
    } catch (error) {
      errorBox.textContent = error.message || "登录失败";
    } finally {
      button.disabled = false;
      button.textContent = "进入控制台";
    }
  }

  async function logout() {
    try {
      await fetch("/api/logout", { method: "POST", credentials: "same-origin" });
    } catch (error) {
      // ignore
    }
    state.session.authenticated = false;
    showLogin("");
  }

  // --------------------------------------------------------------- navigation
  function closeSidebar() {
    const sidebar = $("#sidebar");
    const scrim = $("#sidebar-scrim");
    if (sidebar) sidebar.classList.remove("open");
    if (scrim) scrim.classList.remove("open");
  }

  function showPage(page, options = {}) {
    if (!PAGES[page]) return;
    state.page = page;
    $$(".page").forEach((section) => section.classList.toggle("active", section.id === `page-${page}`));
    $$(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.page === page));
    const meta = PAGES[page];
    setText("page-title", meta.title);
    setText("eyebrow", meta.eyebrow);
    closeSidebar();
    const main = $(".main");
    if (main) main.scrollTop = 0;
    if (options.updateHash !== false) {
      try {
        history.replaceState(null, "", `#${page}`);
      } catch (error) {
        // ignore
      }
    }
    if (page === "overview") {
      renderLogMini();
    } else if (page === "players") {
      renderPlayers();
    } else if (page === "saves") {
      loadSaves();
    } else if (page === "config") {
      loadConfig(false);
    } else if (page === "network") {
      loadNetwork(true);
    } else if (page === "logs") {
      state.logs.forceScroll = true;
      renderLogs();
    }
  }

  // ------------------------------------------------------------------ status
  async function refreshStatus(notify = false) {
    try {
      const data = await request("/api/status");
      state.status = data;
      renderStatus();
    } catch (error) {
      if (error.status === 401) return;
      if (notify) toast(error.message, "error");
      const now = Date.now();
      if (now - state.statusErrorNotified > 15000) {
        state.statusErrorNotified = now;
        if (!state.paused) toast("状态刷新失败：" + error.message, "error");
      }
    }
  }

  function renderStatus() {
    const root = state.status;
    if (!root) return;
    const server = root.server || {};
    const config = root.config || {};
    const rcon = server.rcon || {};
    const stats = rcon.stats || null;
    const players = Array.isArray(rcon.players) ? rcon.players : [];
    const phase = phaseInfo(server, config);

    setText("hero-title", phase.title);
    setText("hero-subtitle", phase.sub);
    setText("hero-phase", phase.tag);
    setText("hero-join", config.join_address || "尚未配置");
    setText("side-path", config.server_dir || "尚未配置服务器");
    setText("side-status-text", phase.text);
    setText("nav-player-count", stats ? String(stats.playersInGame || 0) : "0");

    const topPill = $("#top-status-pill");
    if (topPill) {
      topPill.classList.remove("live", "starting", "error");
      if (phase.pillClass) topPill.classList.add(phase.pillClass);
    }
    const topDot = topPill ? topPill.querySelector(".dot") : null;
    setDot(topDot, phase.pillClass === "live" ? "green" : phase.pillClass === "starting" ? "orange" : "gray");
    setText("top-status-text", phase.text);
    const sideDot = $("#side-status-dot");
    setDot(sideDot, phase.pillClass === "live" ? "green" : phase.pillClass === "starting" ? "orange" : "gray");

    const busy = state.actionBusy;
    setDisabled("btn-start", busy || server.running || !config.server_dir_exists);
    setDisabled("hero-start-btn", busy || server.running || !config.server_dir_exists);
    setDisabled("btn-stop", busy || !server.running);
    setDisabled("hero-stop-btn", busy || !server.running);
    const canSave = !busy && server.running && rcon.available;
    setDisabled("btn-save-game", !canSave);
    setDisabled("hero-save-btn", !canSave);
    setDisabled("saves-save-now-btn", !canSave);
    setDisabled("whitelist-toggle-btn", !canSave);

    const onlineCount = stats ? Number(stats.playersInGame || 0) : 0;
    setText("metric-players", stats ? String(onlineCount) : "—");
    setText("metric-players-max", stats ? `/ ${stats.maxInGamePlayers ?? config.max_players ?? "—"}` : `/ ${config.max_players ?? "—"}`);
    setText("metric-players-note", rcon.available
      ? `共 ${stats.playersKnownToGame ?? players.length} 名已知玩家`
      : (server.running ? (rcon.enabled ? "RCON 连接中…" : "RCON 未启用") : "服务器未启动"));
    if (server.running) {
      setText("metric-uptime", formatUptime(server.uptime_seconds));
      setText("metric-uptime-note", server.started_at ? `启动于 ${formatClock(server.started_at)}` : "外部进程，启动时间未知");
    } else {
      setText("metric-uptime", "—");
      setText("metric-uptime-note", "服务器未启动");
    }
    if (stats) {
      const fps = Number(stats.averageFPS);
      setText("metric-fps", Number.isFinite(fps) && fps >= 0.1 ? fps.toFixed(1) : "待机");
      setText("metric-fps-note", stats.build ? `版本 ${stats.build}` : "RCON 已连接");
    } else {
      setText("metric-fps", "—");
      setText("metric-fps-note", rcon.enabled ? "等待 RCON 数据" : "启用 RCON 后可用");
    }
    setText("metric-save", (stats && stats.saveGameName) || config.active_save || "—");
    setText("metric-save-note", (stats && stats.saveGameName) ? "当前活动存档" : (config.active_save ? "配置中的启动存档" : "未读取到存档名"));

    renderWarnings(root.warnings || []);
    renderChecklist(root.onboarding || []);
    renderOnlineMini(players, rcon, server);
    renderNetworkMini(config);
    renderLogMini();
    const panelInfo = root.panel || {};
    if (panelInfo.version) {
      setText("side-version", `v${panelInfo.version} · MISSION CONTROL`);
    }
    updateConfigLock(!!config.locked || server.running);

    if (state.page === "players") {
      const active = document.activeElement;
      if (!active || !active.closest("#players-tbody")) renderPlayers();
    }
    if (state.page === "saves") {
      updateSaveActionButtons();
    }
  }

  function renderWarnings(warnings) {
    const wrap = $("#warning-list");
    if (!wrap) return;
    if (!warnings.length) {
      wrap.replaceChildren();
      return;
    }
    wrap.innerHTML = warnings.map((warning) =>
      `<div class="warning">${ICON("alert")}<span>${esc(warning)}</span></div>`
    ).join("");
  }

  function renderChecklist(items) {
    const wrap = $("#onboarding-list");
    if (!wrap) return;
    const total = items.length;
    const done = items.filter((item) => item.ok).length;
    setText("onboarding-progress", `${done} / ${total}`);
    if (!items.length) {
      wrap.innerHTML = `<div class="empty-state">${ICON("check")}<strong>全部就绪</strong><small>配置检查未发现待办项。</small></div>`;
      return;
    }
    wrap.innerHTML = items.map((item) => `
      <button class="check-item ${item.ok ? "ok" : ""}" type="button" data-page="${esc(item.page || "overview")}">
        <span class="check-icon">${ICON(item.ok ? "check" : "alert")}</span>
        <span class="check-copy"><strong>${esc(item.label)}</strong><small>${esc(item.hint)}</small></span>
        ${ICON("chevron", "icon icon-sm")}
      </button>
    `).join("");
  }

  function renderOnlineMini(players, rcon, server) {
    const wrap = $("#online-mini-list");
    if (!wrap) return;
    if (!server.running) {
      wrap.innerHTML = `<div class="empty-state">${ICON("rocket")}<strong>服务器未启动</strong><small>启动服务器后这里会显示在线玩家。</small></div>`;
      return;
    }
    if (!rcon.available) {
      wrap.innerHTML = `<div class="empty-state">${ICON("terminal")}<strong>RCON 尚未连接</strong><small>配置 ConsolePort 与 ConsolePassword 后即可查看玩家。</small></div>`;
      return;
    }
    const online = players.filter((player) => player.inGame);
    if (!online.length) {
      wrap.innerHTML = `<div class="empty-state">${ICON("users")}<strong>目前没有玩家在线</strong><small>服务器已经准备好了，等待第一位访客。</small></div>`;
      return;
    }
    wrap.innerHTML = online.slice(0, 6).map((player) => `
      <div class="player-chip">
        <span class="avatar">${esc(initials(player.playerName))}</span>
        <span class="player-chip-copy"><strong>${esc(player.playerName || "未知玩家")}</strong><small>${esc(categoryLabel(player.playerCategory))}</small></span>
        <span class="status-dot online"></span>
      </div>
    `).join("");
  }

  function renderNetworkMini(config) {
    setText("netmini-mode", "IPv6 原生");
    setText("netmini-domain", config.public_domain || "未填写（可选）");
    setText("netmini-ipv6", config.ipv6_enabled ? "已启用" : "未启用");
    setText("netmini-publicip", config.public_ip || "尚未写入");
    setText("netmini-note", "PublicIP 为服务器公网 IPv4；支持 IPv6 的客户端会直接使用服务器的 IPv6 端点，无需 AstroBridge。");
  }

  // ----------------------------------------------------------------- players
  function currentPlayers() {
    const status = state.status && state.status.server ? state.status.server : {};
    const rcon = status.rcon || {};
    return {
      available: !!rcon.available,
      enabled: !!rcon.enabled,
      error: rcon.error || "",
      players: Array.isArray(rcon.players) ? rcon.players : [],
      stats: rcon.stats || null,
      running: !!status.running,
    };
  }

  function renderPlayers() {
    const context = currentPlayers();
    const tbody = $("#players-tbody");
    if (!tbody) return;
    const onlineCount = context.stats ? Number(context.stats.playersInGame || 0) : 0;
    const maxCount = context.stats ? Number(context.stats.maxInGamePlayers || 0) : Number((state.status && state.status.config && state.status.config.max_players) || 0);
    setText("players-count-label", `${onlineCount} / ${maxCount} 在线`);

    const whitelist = context.stats && context.stats.isEnforcingWhitelist;
    const whitelistState = $("#whitelist-state");
    if (whitelistState) {
      whitelistState.textContent = whitelist ? "已启用" : "未启用";
      whitelistState.className = `badge ${whitelist ? "badge-ok" : "badge-muted"}`;
    }
    const whitelistButton = $("#whitelist-toggle-btn");
    if (whitelistButton) {
      whitelistButton.disabled = !context.running || !context.available;
      whitelistButton.textContent = whitelist ? "关闭白名单" : "启用白名单";
    }

    const note = $("#players-note");
    if (note) {
      note.className = "info-line";
      if (!context.running) {
        note.textContent = "服务器未运行，无法读取玩家列表。";
      } else if (!context.enabled) {
        note.textContent = "服务器已运行，但 ConsolePort 未配置，RCON 不可用。";
        note.classList.add("bad");
      } else if (!context.available) {
        note.textContent = context.error || "RCON 尚未连接。";
        note.classList.add("bad");
      } else {
        note.textContent = "玩家列表每 3 秒通过 RCON 刷新一次。";
      }
    }

    if (!context.players.length) {
      tbody.innerHTML = `<tr><td colspan="5"><div class="empty-state">${ICON("users")}<strong>${context.available ? "还没有玩家记录" : "玩家列表暂不可用"}</strong><small>${context.available ? "玩家首次连接后，即使离线也会出现在这里。" : "启动服务器并配置 RCON 后即可查看。"}</small></div></td></tr>`;
      return;
    }

    tbody.innerHTML = context.players.map((player) => {
      const name = player.playerName || "";
      const displayName = name || "等待首次连接";
      const category = player.playerCategory || "Pending";
      const online = !!player.inGame;
      const isOwner = category === "Owner";
      const selectable = !!name && !isOwner && context.available;
      const options = CATEGORY_OPTIONS.map((option) =>
        `<option value="${option}" ${option === category ? "selected" : ""}>${esc(categoryLabel(option))}</option>`
      ).join("");
      const categoryCell = isOwner
        ? `<span class="tag tag-owner">${esc(categoryLabel(category))}</span>`
        : `<select class="player-cat-select" data-name="${esc(name)}" ${selectable ? "" : "disabled"} title="${selectable ? "修改玩家权限" : (name ? "暂时无法修改" : "等待玩家首次连接")}">${options}</select>`;
      const kick = online && !isOwner
        ? `<button class="btn btn-sm btn-danger-ghost kick-btn" type="button" data-guid="${esc(player.playerGuid || "")}" data-name="${esc(displayName)}">踢出</button>`
        : `<span class="badge badge-muted">${isOwner ? "服主" : "离线"}</span>`;
      return `
        <tr>
          <td><span class="status-cell ${online ? "online" : ""}"><span class="status-dot ${online ? "online" : ""}"></span>${online ? "在线" : "离线"}</span></td>
          <td><div class="player-identity"><span class="avatar">${esc(initials(displayName))}</span><span><strong>${esc(displayName)}</strong><small>${online ? "正在游戏世界中" : "已知玩家"}</small></span></div></td>
          <td>${categoryCell}</td>
          <td class="mono" title="${esc(player.playerGuid || "")}">${esc(player.playerGuid || "—")}</td>
          <td class="right"><div class="table-actions">${kick}</div></td>
        </tr>
      `;
    }).join("");
  }

  async function refreshPlayers() {
    const button = $("#players-refresh-btn");
    if (button) button.disabled = true;
    try {
      await postJSON("/api/rcon/test", {});
      await refreshStatus(false);
      renderPlayers();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function kickPlayer(guid, name) {
    confirmModal("踢出玩家", `确定要把 ${name || "该玩家"} 踢出服务器吗？`, "踢出", async () => {
      try {
        await postJSON("/api/players/kick", { guid });
        toast(`已请求踢出 ${name || "玩家"}`, "success");
        await refreshStatus(false);
        renderPlayers();
      } catch (error) {
        toast(error.message, "error");
      }
    }, { danger: true });
  }

  async function changePlayerCategory(name, category, select) {
    if (!name) {
      toast("该玩家尚未拥有可用的 Steam 名称，暂时不能修改权限。", "warn");
      renderPlayers();
      return;
    }
    if (select) select.disabled = true;
    try {
      await postJSON("/api/players/category", { name, category });
      toast(`已将 ${name} 的权限设为 ${categoryLabel(category)}`, "success");
      await refreshStatus(false);
      renderPlayers();
    } catch (error) {
      toast(error.message, "error");
      renderPlayers();
    }
  }

  async function toggleWhitelist() {
    const context = currentPlayers();
    const enabled = !(context.stats && context.stats.isEnforcingWhitelist);
    if (!context.available) return;
    try {
      await postJSON("/api/players/whitelist", { enabled });
      toast(enabled ? "白名单已启用" : "白名单已关闭", "success");
      await refreshStatus(false);
      renderPlayers();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  // ------------------------------------------------------------------- saves
  async function loadSaves() {
    try {
      const data = await request("/api/saves");
      state.saves = data;
      renderSaves();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function activeSaveNote() {
    const data = state.saves;
    if (!data) return "";
    if (data.rcon && data.rcon.error) return `RCON 读取存档失败：${data.rcon.error}`;
    if (data.running) return "服务器正在运行 · 通过 RCON 读取，切换后会立即加载";
    return "服务器未运行 · 设置后将在下次启动时生效";
  }

  function renderSaves() {
    const data = state.saves;
    if (!data) return;
    setText("saves-active-name", data.active || "—");
    setText("saves-active-note", activeSaveNote());
    const files = (data.disk && data.disk.files) || [];
    setText("saves-count-label", `${files.length} 个文件`);

    const tbody = $("#saves-tbody");
    if (tbody) {
      if (!files.length) {
        tbody.innerHTML = `<tr><td colspan="5"><div class="empty-state">${ICON("save")}<strong>还没有存档</strong><small>点击“上传存档”添加 .savegame 文件。专用服务器需要一个有效存档才能稳定运行。</small></div></td></tr>`;
      } else {
        tbody.innerHTML = files.map((file) => {
          const query = `folder=${encodeURIComponent(file.folder)}&filename=${encodeURIComponent(file.filename)}`;
          const loadLabel = data.running ? "切换加载" : "设为启动";
          return `
            <tr>
              <td>
                <div class="player-identity">
                  <span class="avatar">${esc(initials(file.name))}</span>
                  <span><strong>${esc(file.name)}</strong><small>${esc(file.filename)}</small></span>
                </div>
              </td>
              <td><span class="badge badge-muted">${file.folder === "primary" ? "主存档目录" : "游戏默认目录"}</span></td>
              <td class="nowrap">${esc(formatBytes(file.size))}</td>
              <td class="nowrap">${esc(formatDate(file.mtime))}</td>
              <td class="right">
                <div class="table-actions">
                  ${file.active ? `<span class="badge badge-ok">当前活动</span>` : ""}
                  <button class="btn btn-sm btn-ghost load-save-btn" type="button" data-name="${esc(file.name)}" ${file.active ? "disabled" : ""}>${loadLabel}</button>
                  <a class="btn btn-sm btn-ghost" href="/api/saves/download?${query}" download>下载</a>
                </div>
              </td>
            </tr>
          `;
        }).join("");
      }
    }

    const folderWrap = $("#saves-folder-list");
    if (folderWrap) {
      const folders = (data.disk && data.disk.folders) || [];
      folderWrap.innerHTML = folders.map((folder) => `
        <span class="folder-chip"><span class="status-dot ${folder.exists ? "online" : ""}"></span><strong>${folder.id === "primary" ? "主存档目录" : "游戏默认目录"}</strong><code>${esc(folder.path)}</code></span>
      `).join("");
    }

    const backups = data.backups || [];
    const backupWrap = $("#saves-backups-list");
    if (backupWrap) {
      if (!backups.length) {
        backupWrap.innerHTML = `<div class="backup-empty">还没有备份。点击“备份全部”会把当前存档目录中的所有 .savegame 打包成 ZIP。</div>`;
      } else {
        backupWrap.innerHTML = backups.map((backup) => `
          <div class="backup-item">
            <span class="backup-copy"><strong title="${esc(backup.name)}">${esc(backup.name)}</strong><small>${esc(formatBytes(backup.size))} · ${esc(formatDate(backup.mtime))}</small></span>
            <a class="icon-btn icon-btn-sm" href="/api/backups/download?name=${encodeURIComponent(backup.name)}" title="下载备份" aria-label="下载备份">${ICON("download", "icon icon-sm")}</a>
            <button class="icon-btn icon-btn-sm delete-backup-btn" type="button" data-name="${esc(backup.name)}" title="删除备份" aria-label="删除备份">${ICON("trash", "icon icon-sm")}</button>
          </div>
        `).join("");
      }
    }
    updateSaveActionButtons();
  }

  function updateSaveActionButtons() {
    const data = state.saves;
    const running = !!(data && data.running);
    const server = (state.status && state.status.server) || {};
    const rcon = server.rcon || {};
    setDisabled("saves-save-now-btn", !(running && rcon.available));
  }

  function uploadSave(file, overwrite = false) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".savegame")) {
      toast("只能上传 .savegame 文件。", "warn");
      return;
    }
    const folder = "primary";
    toast(overwrite ? "正在覆盖上传存档…" : "正在上传存档…", "info");
    const url = `/api/saves/upload?filename=${encodeURIComponent(file.name)}&folder=${folder}${overwrite ? "&overwrite=1" : ""}`;
    fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    }).then(async (response) => {
      const data = await response.json().catch(() => null);
      if (response.status === 409) {
        openModal("存档已存在", `<p>主存档目录中已存在 <code>${esc(file.name)}</code>。是否覆盖？</p>`, [
          { label: "取消", className: "btn btn-ghost" },
          { label: "覆盖上传", className: "btn btn-danger", onClick: () => uploadSave(file, true) },
        ]);
        return;
      }
      if (response.status === 401) {
        if (state.session.auth_required) showLogin("会话已失效");
        return;
      }
      if (!response.ok) throw new Error((data && data.error) || "上传失败");
      toast(`已上传 ${file.name}`, "success");
      loadSaves();
      refreshStatus(false);
    }).catch((error) => {
      toast(error.message, "error");
    }).finally(() => {
      const input = $("#saves-upload-input");
      if (input) input.value = "";
    });
  }

  async function backupSaves() {
    if (state.saves && !(state.saves.disk.files || []).length) {
      toast("现在没有可备份的存档。", "warn");
      return;
    }
    try {
      const result = await postJSON("/api/saves/backup", {});
      toast(`已创建备份（${result.files} 个文件，${formatBytes(result.size)}）`, "success");
      await loadSaves();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function loadSaveByName(name) {
    if (!name) return;
    const running = state.saves && state.saves.running;
    const message = running
      ? `切换活动存档会强制玩家重新加载世界。确定加载 ${name} 吗？`
      : `把 ${name} 设为下次启动的活动存档？`;
    openModal(running ? "切换活动存档" : "设置启动存档", `<p>${esc(message)}</p>`, [
      { label: "取消", className: "btn btn-ghost" },
      {
        label: running ? "切换并加载" : "设为启动存档",
        className: "btn btn-primary",
        onClick: async () => {
          try {
            const result = await postJSON("/api/saves/load", { name });
            toast(result.message || "已完成", "success");
            await refreshStatus(false);
            await loadSaves();
          } catch (error) {
            toast(error.message, "error");
          }
        },
      },
    ]);
  }

  // ------------------------------------------------------------------ config
  async function loadConfig(force) {
    if (!force && state.configDirty) return;
    try {
      const data = await request("/api/config");
      state.config = data;
      state.configRaw = data;
      state.configDirty = false;
      applyConfigToForm(data);
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function applyConfigToForm(data) {
    const panel = data.panel || {};
    const astro = data.astro || {};
    const engine = data.engine || {};
    setValue("config-server-dir", panel.server_dir || "");
    setValue("config-save-folder", panel.save_folder || "");
    setValue("config-server-name", panel.server_name || "");
    setValue("config-domain", panel.public_domain || "");
    setValue("config-mode", panel.connection_mode || "direct");
    setValue("config-game-port", engine.port || "");
    const ipv6 = $("#config-ipv6");
    if (ipv6) ipv6.checked = !!engine.ipv6_enabled;

    $$("[data-astro]", $("#config-form") || document).forEach((input) => {
      const key = input.dataset.astro;
      if (input.type === "checkbox") {
        input.checked = boolValue(astro[key], Boolean(BOOLEAN_DEFAULTS[key]));
      } else {
        let value = astro[key];
        if (value === undefined || value === null || value === "") {
          if (Object.prototype.hasOwnProperty.call(ASTRO_DEFAULTS, key)) {
            value = ASTRO_DEFAULTS[key];
          } else {
            value = "";
          }
        }
        input.value = value;
      }
    });
    const locked = !!data.locked;
    updateConfigLock(locked);
    const paths = data.paths || {};
    setText("config-paths", [paths.settings, paths.engine].filter(Boolean).join("  ·  "));
    renderConfigWarnings([]);
  }

  function setValue(id, value) {
    const el = document.getElementById(id);
    if (el) el.value = value == null ? "" : String(value);
  }

  function updateConfigLock(locked) {
    const banner = $("#config-locked-banner");
    if (banner) banner.classList.toggle("hidden", !locked);
    setDisabled("config-save-btn", locked);
    const form = $("#config-form");
    if (form) form.classList.toggle("locked", !!locked);
    if (state.config) state.config.locked = !!locked;
  }

  function renderConfigWarnings(warnings) {
    const wrap = $("#config-warnings");
    if (!wrap) return;
    if (!warnings || !warnings.length) {
      wrap.replaceChildren();
      return;
    }
    wrap.innerHTML = warnings.map((warning) =>
      `<div class="warning">${ICON("alert")}<span>${esc(warning)}</span></div>`
    ).join("");
  }

  function generatePassword() {
    const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
    const values = new Uint32Array(24);
    (window.crypto || window.msCrypto).getRandomValues(values);
    return Array.from(values).map((value) => alphabet[value % alphabet.length]).join("");
  }

  function markConfigDirty() {
    if (state.config && !state.config.locked) {
      state.configDirty = true;
    } else {
      state.configDirty = true;
    }
  }

  function collectConfigPayload() {
    const baseAstro = Object.assign({}, (state.config && state.config.astro) || {});
    $$("[data-astro]", $("#config-form") || document).forEach((input) => {
      const key = input.dataset.astro;
      if (input.type === "checkbox") {
        baseAstro[key] = input.checked ? "True" : "False";
        return;
      }
      let value = input.value.trim();
      if (value === "") {
        if (key === "ConsolePort") value = "0";
        else if (Object.prototype.hasOwnProperty.call(ASTRO_DEFAULTS, key)) value = ASTRO_DEFAULTS[key];
        else if (key === "HeartbeatInterval") { delete baseAstro[key]; return; }
      }
      baseAstro[key] = value;
    });
    return {
      panel: {
        server_dir: $("#config-server-dir").value.trim(),
        save_folder: $("#config-save-folder").value.trim(),
        server_name: $("#config-server-name").value.trim(),
        public_domain: $("#config-domain").value.trim(),
        connection_mode: $("#config-mode").value,
      },
      astro: baseAstro,
      engine: {
        port: Number($("#config-game-port").value),
        ipv6_enabled: !!$("#config-ipv6").checked,
      },
    };
  }

  async function saveConfig(event) {
    event.preventDefault();
    if (!state.config) {
      toast("配置尚未加载完成。", "warn");
      return;
    }
    if ((state.config && state.config.locked) || (state.status && state.status.server && state.status.server.running)) {
      toast("请先停止服务器，再保存配置。", "warn");
      return;
    }
    const payload = collectConfigPayload();
    if (!payload.panel.server_dir) {
      toast("服务器目录不能为空。", "warn");
      return;
    }
    if (!payload.engine.port || payload.engine.port < 1 || payload.engine.port > 65535) {
      toast("游戏端口必须在 1-65535 之间。", "warn");
      return;
    }
    const button = $("#config-save-btn");
    if (button) button.disabled = true;
    try {
      const result = await postJSON("/api/config", payload);
      state.config = result.config || state.configRaw;
      state.configRaw = result.config || state.configRaw;
      state.configDirty = false;
      if (result.config) applyConfigToForm(result.config);
      renderConfigWarnings(result.warnings || []);
      toast("配置文件已保存。", "success");
      await refreshStatus(false);
      if (state.page === "network") loadNetwork(true);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      if (button && state.config) button.disabled = !!state.config.locked;
    }
  }

  async function detectServer() {
    try {
      const result = await request("/api/config/detect");
      setValue("config-server-dir", result.server_dir || "");
      setValue("config-save-folder", result.save_folder || "");
      setValue("config-server-name", result.server_name || "");
      if (result.public_domain) setValue("config-domain", result.public_domain);
      state.configDirty = true;
      toast("已自动填入检测到的服务器信息，记得保存。", "success");
    } catch (error) {
      toast(error.message, "error");
    }
  }

  // ------------------------------------------------------------------ network
  function networkLoading(loading) {
    state.networkLoading = loading;
    const button = $("#network-refresh-btn");
    if (button) button.disabled = loading;
    if (loading && state.page === "network") {
      const checks = $("#network-checks");
      if (checks) checks.innerHTML = `<div class="empty-state">${ICON("globe")}<strong>正在检测链路……</strong><small>解析域名 AAAA、检查本机 IPv6 与端口监听</small></div>`;
    }
  }

  async function loadNetwork(force) {
    if (state.networkLoading) return;
    networkLoading(true);
    try {
      const data = await request(`/api/network?refresh=${force ? 1 : 0}`);
      state.network = data;
      renderNetwork(data);
    } catch (error) {
      toast(error.message, "error");
      const checks = $("#network-checks");
      if (checks) checks.innerHTML = `<div class="empty-state">${ICON("alert")}<strong>检测失败</strong><small>${esc(error.message)}</small></div>`;
    } finally {
      networkLoading(false);
    }
  }

  function renderNetwork(data) {
    if (!data) return;
    const mode = "direct";
    const directRadio = $("#net-mode-direct");
    if (directRadio) directRadio.checked = true;
    const domainInput = $("#net-domain");
    if (domainInput) domainInput.value = data.domain || "";
    const publicIpv4Input = $("#net-public-ipv4");
    if (publicIpv4Input) publicIpv4Input.value = data.public_ipv4 || data.external_ipv4 || "";

    setText("net-join-address", data.join_address || "—");
    setText("net-expected-public", data.expected_public_ip || "—");
    setText("net-actual-public", data.public_ip_setting || "（空）");
    setText("net-server-url", data.server_url || "尚未读取到");
    setText("network-checked-at", data.checked_at ? `检测于 ${formatClock(data.checked_at)}` : "—");

    const note = $("#net-mode-note");
    if (note) {
      note.textContent = "IPv6 原生：PublicIP 写入服务器公网 IPv4，服务器同时启用 IPv6。支持 IPv6 的 Astroneer 客户端会使用服务器的 IPv6 端点，无需本地转换客户端；只需要 IPv4 的客户端使用该公网 IPv4。";
    }

    const checksWrap = $("#network-checks");
    if (checksWrap) {
      const checks = data.checks || [];
      checksWrap.innerHTML = checks.map((check) => {
        const status = check.status || (check.ok ? "ok" : "fail");
        const iconName = status === "ok" ? "check" : (status === "fail" ? "x" : "alert");
        return `
          <div class="check-row">
            <span class="check-status ${esc(status)}">${ICON(iconName, "icon icon-sm")}</span>
            <span class="check-copy-row"><strong>${esc(check.label)}</strong><small>${esc(check.detail)}</small></span>
          </div>
        `;
      }).join("") || `<div class="empty-state">${ICON("globe")}<strong>暂无检查项</strong></div>`;
    }

    const locals = data.local_ipv6 || [];
    const stable = locals.filter((item) => !item.temporary);
    const recommended = data.recommended_ipv6 || ((stable[0] || locals[0] || {}).address || "");
    setText("net-local-ipv6", recommended || "未检测到公网 IPv6");
    setText("net-external-ipv6", data.external_ipv6 || "探测失败");
    setText("net-aaaa-records", (data.dns && data.dns.aaaa && data.dns.aaaa.length)
      ? data.dns.aaaa.join(", ")
      : "无 AAAA 记录");

    const localList = $("#net-local-list");
    if (localList) {
      if (!locals.length) {
        localList.innerHTML = `<div class="ip-item"><code>没有检测到公网 IPv6 地址</code></div>`;
      } else {
        localList.innerHTML = locals.slice(0, 8).map((item, index) => {
          const isRecommended = item.address === recommended && index === 0;
          return `
            <div class="ip-item">
              <code>${esc(item.address)}</code>
              ${item.temporary ? `<small>临时</small>` : (isRecommended ? `<small>推荐</small>` : `<small>${esc(item.interface || "IPv6")}</small>`)}
              <button class="icon-btn icon-btn-sm copy-btn" type="button" data-copy-value="${esc(item.address)}" title="复制 IPv6" aria-label="复制 IPv6">${ICON("copy", "icon icon-sm")}</button>
            </div>
          `;
        }).join("");
      }
    }

    const client = data.client || {};
    setText("client-size-badge", client.exe_exists ? formatBytes(client.exe_size) : "未构建");
    const missing = $("#client-missing-banner");
    if (missing) missing.classList.toggle("hidden", !!client.exe_exists);
    const downloadRow = $(".download-row");
    if (downloadRow) downloadRow.classList.toggle("hidden", !client.exe_exists);
    const pkg = $("#client-package-link");
    const exe = $("#client-exe-link");
    if (pkg) pkg.href = client.package_url || "/api/client/package";
    if (exe) exe.href = client.download_url || "/api/client/download";

    const bridgeCard = $("#bridge-card");
    const directCard = $("#direct-client-card");
    const connectLayout = $(".connect-layout");
    if (bridgeCard) bridgeCard.classList.add("hidden");
    const hideClientExtra = data.platform === "linux";
    if (directCard) directCard.classList.toggle("hidden", hideClientExtra);
    if (connectLayout) connectLayout.classList.add("single");

    const guide3 = $("#guide-step-3");
    const guide4 = $("#guide-step-4");
    if (guide3 && guide4) {
      guide3.innerHTML = `<span class="guide-num">03</span><h4>使用原生 IPv6</h4><p>无需运行 AstroBridge。支持 IPv6 的 Astroneer 客户端会通过服务器列表使用 IPv6 端点；只有 IPv4 时使用服务器公网 IPv4。</p>`;
      guide4.innerHTML = `<span class="guide-num">04</span><h4>游戏内加入</h4><p>在游戏中添加或选择服务器并点击“加入游戏”。如果加载后退回主菜单，请打开 <strong>合作 / CO-OP</strong> 标签，再点一次“加入游戏”。</p>`;
    }

    const ddns = data.ddns || {};
    setValue("ddns-provider", ddns.provider || "none");
    const zoneWrap = $("#ddns-zone-wrap");
    if (zoneWrap) zoneWrap.hidden = (ddns.provider || "none") !== "cloudflare";
    setValue("ddns-zone", ddns.zone_name || "");
    const auto = $("#ddns-auto");
    if (auto) auto.checked = !!ddns.auto;
    const token = $("#ddns-token");
    if (token) {
      token.value = "";
      token.placeholder = ddns.token_set ? "已保存，留空保持不变" : "填写 API Token";
    }
    const ddnsStatus = $("#ddns-status");
    if (ddnsStatus) {
      const last = ddns.last;
      ddnsStatus.textContent = last
        ? `${last.ok ? "成功" : "失败"} · ${formatDate(last.time)}\n${last.message || ""}${last.ip ? `\nIPv6: ${last.ip}` : ""}`
        : "尚未同步。";
    }

    const clientConfig = data.client_config || {};
    const directState = $("#direct-client-state");
    if (directState) {
      if (!clientConfig.path) {
        directState.textContent = "尚未检测到本机 Astroneer 客户端配置路径。";
      } else {
        directState.textContent = `配置：${clientConfig.path}\nIPv6：${clientConfig.ipv6_enabled ? "已开启" : "未开启"}${clientConfig.exists ? "" : "（文件尚不存在）"}`;
      }
    }
  }

  async function saveConnectionSettings() {
    const mode = ($("input[name='net-mode']:checked") || {}).value || "direct";
    const domain = $("#net-domain").value.trim();
    const publicIpv4 = (($("#net-public-ipv4") || {}).value || "").trim();
    const payload = { mode, domain, public_ipv4: publicIpv4, write_config: true };
    try {
      await postJSON("/api/network/connection", payload);
      toast("联机设置已写入配置。", "success");
      await refreshStatus(false);
      await loadNetwork(true);
    } catch (error) {
      if (/停止服务器|需要停止/.test(error.message)) {
        openModal("需要停止服务器", "<p>修改 PublicIP 或联机模式需要重启服务器。先保存并停止，然后应用新的联机设置？</p>", [
          { label: "取消", className: "btn btn-ghost" },
          {
            label: "保存并停止后应用",
            className: "btn btn-primary",
            onClick: async () => {
              try {
                await postJSON("/api/server/stop", { save: true });
                await postJSON("/api/network/connection", payload);
                toast("联机设置已应用。请重新启动服务器。", "success");
                await refreshStatus(false);
                await loadNetwork(true);
              } catch (inner) {
                toast(inner.message, "error");
              }
            },
          },
        ]);
      } else {
        toast(error.message, "error");
      }
    }
  }

  async function saveDdnsSettings() {
    const provider = $("#ddns-provider").value;
    const token = $("#ddns-token").value.trim();
    const zone = $("#ddns-zone").value.trim();
    const auto = $("#ddns-auto").checked;
    const hasToken = state.network && state.network.ddns && state.network.ddns.token_set;
    if (provider !== "none" && !token && !hasToken) {
      toast("请填写 DDNS API Token。", "warn");
      return;
    }
    try {
      await postJSON("/api/network/ddns", {
        provider,
        token,
        zone_name: zone,
        auto,
      });
      toast("DDNS 设置已保存。", "success");
      await loadNetwork(true);
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function syncDdns() {
    const button = $("#ddns-sync-btn");
    if (button) button.disabled = true;
    try {
      await postJSON("/api/network/ddns/sync", {});
      toast("AAAA 记录已同步。", "success");
      await loadNetwork(true);
    } catch (error) {
      toast(error.message, "error");
      await loadNetwork(true);
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function enableClientIpv6() {
    openModal("开启本机游戏 IPv6", "<p>这会修改运行面板的这台电脑上的 Astroneer 客户端 Engine.ini，并先创建备份。服务器本身不需要这一步；仅在同一台电脑上运行游戏客户端且需要显式启用 IPv6 时使用。</p>", [
      { label: "取消", className: "btn btn-ghost" },
      {
        label: "修改并备份",
        className: "btn btn-primary",
        onClick: async () => {
          try {
            await postJSON("/api/network/client-ipv6", {});
            toast("已为本机客户端开启 IPv6。", "success");
            await loadNetwork(true);
          } catch (error) {
            toast(error.message, "error");
          }
        },
      },
    ]);
  }

  // ------------------------------------------------------------------- logs
  async function loadLogs(initial) {
    try {
      const data = await request(`/api/logs?since=${state.logs.lastId}&limit=${initial ? 1000 : 500}`);
      if (data && Array.isArray(data.entries)) {
        if (initial) {
          state.logs.entries = data.entries.slice(-2000);
        } else {
          state.logs.entries.push(...data.entries);
          if (state.logs.entries.length > 2000) state.logs.entries = state.logs.entries.slice(-2000);
        }
        state.logs.lastId = Math.max(state.logs.lastId, Number(data.next || 0));
        renderLogMini();
        if (state.page === "logs") renderLogs();
      }
    } catch (error) {
      if (error.status === 401) return;
    }
  }

  function renderLogMini() {
    const wrap = $("#log-mini-list");
    if (!wrap) return;
    const entries = state.logs.entries.slice(-7);
    if (!entries.length) {
      wrap.innerHTML = `<div class="empty-state">${ICON("terminal")}<strong>还没有日志</strong><small>启动服务器或操作面板后，事件会出现在这里。</small></div>`;
      return;
    }
    wrap.innerHTML = entries.map((entry) => `
      <div class="log-mini-line">
        <time>${esc(formatClock(entry.time))}</time>
        <span class="dot ${sourceColor(entry.source)}"></span>
        <span>${esc(entry.message)}</span>
      </div>
    `).join("");
  }

  function renderLogs() {
    const terminal = $("#log-terminal");
    if (!terminal) return;
    const filter = state.logs.filter;
    const serverEntries = state.logs.entries.filter((entry) => filter === "all" || entry.source === filter);
    const localEntries = state.logs.local.filter((entry) => filter === "all" || entry.source === filter);
    const all = serverEntries.concat(localEntries).sort((a, b) => {
      const ta = new Date(a.time).getTime() || 0;
      const tb = new Date(b.time).getTime() || 0;
      return ta - tb;
    });
    const wasNearBottom = terminal.scrollHeight - terminal.scrollTop - terminal.clientHeight < 90;
    if (!all.length) {
      terminal.innerHTML = `<div class="log-empty">暂无日志。启动服务器或发送命令后，日志会显示在这里。</div>`;
      return;
    }
    terminal.innerHTML = all.map((entry) => `
      <div class="log-line source-${esc(entry.source)} level-${esc(entry.level || "info")} ${entry.local ? "local" : ""}">
        <span class="log-time">${esc(formatClock(entry.time))}</span>
        <span class="log-source">${esc(entry.local ? "LOCAL" : sourceLabel(entry.source))}</span>
        <span class="log-msg">${esc(entry.message)}</span>
      </div>
    `).join("");
    const autoScroll = $("#log-autoscroll");
    if (state.page === "logs" && ((autoScroll && autoScroll.checked && (wasNearBottom || state.logs.forceScroll)) || state.logs.forceScroll)) {
      terminal.scrollTop = terminal.scrollHeight;
    }
    state.logs.forceScroll = false;
  }

  function pushLocalLog(message, level = "info") {
    state.logs.local.push({
      time: new Date().toISOString(),
      source: "rcon",
      level,
      local: true,
      message,
    });
    if (state.logs.local.length > 120) state.logs.local = state.logs.local.slice(-120);
    if (state.page === "logs") renderLogs();
    renderLogMini();
  }

  async function sendRconCommand() {
    const input = $("#rcon-command");
    const button = $("#rcon-send-btn");
    const resultBox = $("#rcon-result");
    const command = input.value.trim();
    if (!command) {
      toast("请输入 RCON 命令。", "warn");
      return;
    }
    input.disabled = true;
    button.disabled = true;
    pushLocalLog("> " + command, "info");
    try {
      const response = await postJSON("/api/rcon/command", { command });
      const result = response.result || {};
      let text = "";
      if (result.data !== null && result.data !== undefined) {
        text = typeof result.data === "object" ? JSON.stringify(result.data, null, 2) : String(result.data);
      } else if (result.no_response) {
        text = "（命令已发送，服务器未返回文本；这通常正常。）";
      } else {
        text = result.raw || "（空响应）";
      }
      resultBox.textContent = text;
      resultBox.classList.add("ok");
      pushLocalLog(text, "info");
      if (result.data && result.data.status === false) {
        toast(result.data._message || "命令执行失败", "warn");
      }
      await refreshStatus(false);
      if (state.page === "players") renderPlayers();
    } catch (error) {
      resultBox.textContent = "错误：" + error.message;
      resultBox.classList.remove("ok");
      pushLocalLog("错误：" + error.message, "error");
      toast(error.message, "error");
    } finally {
      input.disabled = false;
      button.disabled = false;
      input.focus();
    }
  }

  // -------------------------------------------------------------- server actions
  function setActionBusy(busy) {
    state.actionBusy = busy;
    renderStatus();
  }

  async function startServer() {
    if (state.actionBusy) return;
    if (!state.status || !state.status.config.server_dir_exists) {
      toast("请先配置有效的服务器目录。", "warn");
      return;
    }
    if (state.status.server.running) return;
    if (!state.status.config.saves_count) {
      openModal("没有可用存档", "<p>当前没有检测到任何 <code>.savegame</code> 存档。专用服务器可能会在启动后自动退出。仍要启动吗？</p>", [
        { label: "取消", className: "btn btn-ghost" },
        { label: "仍然启动", className: "btn btn-primary", onClick: doStart },
      ]);
      return;
    }
    doStart();
  }

  async function doStart() {
    setActionBusy(true);
    try {
      await postJSON("/api/server/start", {});
      toast("开始启动服务器。", "success");
      await refreshStatus(false);
    } catch (error) {
      toast(error.message, "error");
      await refreshStatus(false);
    } finally {
      setActionBusy(false);
    }
  }

  function requestStop() {
    if (state.actionBusy) return;
    const phase = phaseInfo(state.status ? state.status.server : {}, state.status ? state.status.config : {});
    if (phase.key === "external") {
      confirmModal("停止外部服务器", "该服务器不是由面板启动的。RCON 可用时会先优雅关闭；否则将在超时后强制结束进程。继续？", "停止", () => doStop(true, false), { danger: true });
      return;
    }
    openModal("停止服务器", "<p>建议先保存世界再关闭。也可以强制停止，但会丢失上次自动保存之后的进度。</p>", [
      { label: "取消", className: "btn btn-ghost" },
      { label: "强制停止", className: "btn btn-danger", onClick: () => doStop(false, true) },
      { label: "保存并停止", className: "btn btn-primary", onClick: () => doStop(true, false) },
    ]);
  }

  async function doStop(save, force) {
    setActionBusy(true);
    try {
      await postJSON("/api/server/stop", { save, force });
      toast(force ? "服务器已强制停止。" : "服务器已保存并停止。", "success");
      await refreshStatus(false);
      if (state.page === "saves") loadSaves();
    } catch (error) {
      toast(error.message, "error");
      await refreshStatus(false);
    } finally {
      setActionBusy(false);
    }
  }

  async function saveGame() {
    if (state.actionBusy) return;
    try {
      await postJSON("/api/server/save", {});
      toast("已向服务器发送保存命令。", "success");
    } catch (error) {
      toast(error.message, "error");
    }
  }

  // ------------------------------------------------------------------ events
  function bindEvents() {
    $("#login-form").addEventListener("submit", login);
    $("#logout-btn").addEventListener("click", logout);

    document.addEventListener("click", (event) => {
      const pageButton = event.target.closest("[data-page]");
      if (pageButton) {
        event.preventDefault();
        showPage(pageButton.dataset.page);
        return;
      }
      const copyButton = event.target.closest(".copy-btn");
      if (copyButton) {
        const targetId = copyButton.dataset.copyTarget;
        const value = copyButton.dataset.copyValue || (targetId && document.getElementById(targetId) ? document.getElementById(targetId).textContent : "");
        if (value) {
          copyText(value).then((ok) => toast(ok ? "已复制到剪贴板。" : "复制失败，请手动选择文本。", ok ? "success" : "warn"));
        }
      }
    });

    $("#menu-btn").addEventListener("click", () => {
      const sidebar = $("#sidebar");
      const scrim = $("#sidebar-scrim");
      sidebar.classList.toggle("open");
      scrim.classList.toggle("open", sidebar.classList.contains("open"));
    });
    $("#sidebar-scrim").addEventListener("click", closeSidebar);

    $("#modal-close").addEventListener("click", closeModal);
    $("#modal-overlay").addEventListener("click", (event) => {
      if (event.target === event.currentTarget) closeModal();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        if (!$("#modal-overlay").classList.contains("hidden")) closeModal();
        else closeSidebar();
      }
    });

    $("#btn-start").addEventListener("click", startServer);
    $("#hero-start-btn").addEventListener("click", startServer);
    $("#btn-stop").addEventListener("click", requestStop);
    $("#hero-stop-btn").addEventListener("click", requestStop);
    $("#btn-save-game").addEventListener("click", saveGame);
    $("#hero-save-btn").addEventListener("click", saveGame);
    $("#hero-copy-btn").addEventListener("click", () => {
      const value = $("#hero-join").textContent;
      copyText(value).then((ok) => toast(ok ? "连接地址已复制。" : "复制失败。", ok ? "success" : "warn"));
    });

    // players
    $("#players-refresh-btn").addEventListener("click", refreshPlayers);
    $("#whitelist-toggle-btn").addEventListener("click", toggleWhitelist);
    $("#players-tbody").addEventListener("click", (event) => {
      const button = event.target.closest(".kick-btn");
      if (button) kickPlayer(button.dataset.guid, button.dataset.name);
    });
    $("#players-tbody").addEventListener("change", (event) => {
      const select = event.target.closest(".player-cat-select");
      if (select) changePlayerCategory(select.dataset.name, select.value, select);
    });

    // saves
    $("#saves-refresh-btn").addEventListener("click", loadSaves);
    $("#saves-save-now-btn").addEventListener("click", saveGame);
    $("#saves-backup-btn").addEventListener("click", backupSaves);
    $("#saves-upload-btn").addEventListener("click", () => $("#saves-upload-input").click());
    $("#saves-upload-input").addEventListener("change", (event) => {
      const file = event.target.files && event.target.files[0];
      if (file) uploadSave(file);
    });
    $("#saves-tbody").addEventListener("click", (event) => {
      const button = event.target.closest(".load-save-btn");
      if (button) loadSaveByName(button.dataset.name);
    });
    $("#saves-backups-list").addEventListener("click", (event) => {
      const button = event.target.closest(".delete-backup-btn");
      if (!button) return;
      const name = button.dataset.name;
      confirmModal("删除备份", `确定删除备份 ${name} 吗？`, "删除", async () => {
        try {
          await deleteJSON(`/api/backups?name=${encodeURIComponent(name)}`);
          toast("备份已删除。", "success");
          await loadSaves();
        } catch (error) {
          toast(error.message, "error");
        }
      }, { danger: true });
    });

    // config
    $("#config-form").addEventListener("submit", saveConfig);
    $("#config-form").addEventListener("input", markConfigDirty);
    $("#config-form").addEventListener("change", markConfigDirty);
    $("#config-reload-btn").addEventListener("click", () => loadConfig(true));
    $("#config-reset-btn").addEventListener("click", () => loadConfig(true));
    $("#config-detect-btn").addEventListener("click", detectServer);
    $("#config-generate-password").addEventListener("click", () => {
      setValue("cfg-astro-ConsolePassword", generatePassword());
      state.configDirty = true;
      toast("已生成随机 RCON 密码，记得保存。", "success");
    });
    $("#config-enable-rcon").addEventListener("click", () => {
      const portInput = $("#cfg-astro-ConsolePort");
      const passwordInput = $("#cfg-astro-ConsolePassword");
      if (!portInput.value || portInput.value === "0") portInput.value = "39001";
      if (!passwordInput.value) passwordInput.value = generatePassword();
      state.configDirty = true;
      toast("已填入推荐 RCON 端口与随机密码。", "success");
    });

    // network
    $("#network-refresh-btn").addEventListener("click", () => loadNetwork(true));
    $("#net-save-connection-btn").addEventListener("click", saveConnectionSettings);
    $("#ddns-provider").addEventListener("change", () => {
      const zoneWrap = $("#ddns-zone-wrap");
      if (zoneWrap) zoneWrap.hidden = $("#ddns-provider").value !== "cloudflare";
    });
    $("#ddns-save-btn").addEventListener("click", saveDdnsSettings);
    $("#ddns-sync-btn").addEventListener("click", syncDdns);
    $("#direct-client-patch-btn").addEventListener("click", enableClientIpv6);

    // logs
    $("#log-filters").addEventListener("click", (event) => {
      const chip = event.target.closest(".filter-chip");
      if (!chip) return;
      state.logs.filter = chip.dataset.source || "all";
      $$(".filter-chip").forEach((item) => item.classList.toggle("active", item === chip));
      renderLogs();
    });
    $("#log-clear-btn").addEventListener("click", () => {
      state.logs.entries = [];
      state.logs.local = [];
      renderLogMini();
      renderLogs();
    });
    $("#log-autoscroll").addEventListener("change", () => {
      if ($("#log-autoscroll").checked) {
        const terminal = $("#log-terminal");
        if (terminal) terminal.scrollTop = terminal.scrollHeight;
      }
    });
    $("#rcon-send-btn").addEventListener("click", sendRconCommand);
    $("#rcon-command").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        sendRconCommand();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
