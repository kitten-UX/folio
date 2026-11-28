(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const state = {
    token: "",
    csrf: "",
    status: null,
    view: "feed",
    feedLoaded: false,
    feedLoading: false,
    eventCache: new Map(),
    network: null,
    networkLoading: false,
    settingsDraft: { keywords: [], blacklist: [], follow: [] },
    replyParent: null,
    detailEvent: null,
    profileAddress: "",
    pendingMnemonic: "",
    onboardingBack: "",
    confirmResolve: null,
    snackbarTimer: 0,
    pollTimer: 0,
  };

  class ApiError extends Error {
    constructor(message, status, code) {
      super(message);
      this.status = status;
      this.code = code;
    }
  }

  const escapeHtml = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[char]));

  const formatBytes = (bytes) => {
    if (!bytes) return "0 KB";
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  };

  const timeAgo = (timestamp) => {
    const seconds = Math.max(0, Math.floor(Date.now() / 1000) - Number(timestamp));
    if (seconds < 45) return "刚刚";
    if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`;
    if (seconds < 86400 * 7) return `${Math.floor(seconds / 86400)} 天前`;
    return new Date(Number(timestamp) * 1000).toLocaleDateString("zh-CN");
  };

  const fullTime = (timestamp) =>
    new Date(Number(timestamp) * 1000).toLocaleString("zh-CN", { hour12: false });

  // ----------------------------------------------------------------- token / api
  const urlToken = new URLSearchParams(location.search).get("token");
  if (urlToken) {
    sessionStorage.setItem("forum_token", urlToken);
    history.replaceState(null, "", location.pathname + location.hash);
  }
  state.token = sessionStorage.getItem("forum_token") || "";

  async function api(path, options = {}) {
    const method = options.method || "GET";
    const headers = { "X-Forum-Token": state.token };
    if (method !== "GET") {
      headers["X-CSRF-Token"] = state.csrf;
      headers["Content-Type"] = "application/json";
    }
    let response;
    try {
      response = await fetch(path, {
        method,
        headers,
        credentials: "same-origin",
        cache: "no-store",
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
      });
    } catch (error) {
      throw new ApiError("无法连接本地服务，请确认进程仍在运行", 0, "network");
    }
    let data = {};
    try {
      data = await response.json();
    } catch (error) {
      data = {};
    }
    if (!response.ok) {
      let message = data.detail || `请求失败（${response.status}）`;
      if (Array.isArray(message)) {
        message = message.map((item) => item.msg || String(item)).join("；");
      }
      if (response.status === 423) showLockScreen();
      throw new ApiError(message, response.status, data.code || "");
    }
    return data;
  }

  function setBoot(text) {
    const detail = $("#boot-detail");
    if (detail) detail.textContent = text;
  }

  function showBootError(message) {
    const boot = $("#boot");
    const detail = $("#boot-detail");
    if (detail) detail.textContent = message;
    if (boot) {
      boot.classList.add("boot--error");
      const dots = $(".boot__mark", boot);
      if (dots) dots.hidden = true;
    }
  }

  // ------------------------------------------------------------------ snackbar
  function snackbar(message, actionLabel, action) {
    const box = $("#snackbar");
    const text = $("#snackbar-text");
    const button = $("#snackbar-action");
    if (!box || !text || !button) return;
    text.textContent = message;
    button.hidden = !actionLabel;
    button.textContent = actionLabel || "";
    button.onclick = action ? () => { action(); hideSnackbar(); } : null;
    box.hidden = false;
    requestAnimationFrame(() => box.classList.add("is-visible"));
    clearTimeout(state.snackbarTimer);
    state.snackbarTimer = window.setTimeout(hideSnackbar, 5200);
  }

  function hideSnackbar() {
    const box = $("#snackbar");
    if (box) box.classList.remove("is-visible");
  }

  function handleError(error) {
    if (error instanceof ApiError && error.status === 423) {
      showLockScreen();
      return;
    }
    snackbar(error.message || "操作失败");
  }

  // -------------------------------------------------------------------- dialogs
  function openDialog(id) {
    const dialog = document.getElementById(id);
    if (!dialog) return;
    if (typeof dialog.showModal === "function") {
      try {
        dialog.showModal();
      } catch (error) {
        // Already open (double click): keep the existing modal.
      }
    } else {
      dialog.setAttribute("open", "");
    }
  }

  function closeDialog(id) {
    const dialog = document.getElementById(id);
    if (!dialog) return;
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
  }

  function confirmDialog({ title, body, okText = "确认", danger = false }) {
    $("#confirm-title").textContent = title;
    $("#confirm-body").textContent = body;
    const ok = $("#confirm-ok");
    ok.textContent = okText;
    ok.classList.toggle("md-btn--filled", !danger);
    ok.style.background = danger ? "var(--md-error)" : "";
    ok.style.color = danger ? "var(--md-on-error)" : "";
    openDialog("dialog-confirm");
    return new Promise((resolve) => {
      state.confirmResolve = resolve;
    });
  }

  function settleConfirm(value) {
    if (state.confirmResolve) {
      const resolve = state.confirmResolve;
      state.confirmResolve = null;
      resolve(value);
    }
    closeDialog("dialog-confirm");
  }

  // ------------------------------------------------------------------ identity
  function applyIdentity(identity) {
    if (!identity) return;
    const chipAvatar = $("#chip-avatar");
    if (chipAvatar) chipAvatar.innerHTML = identity.identicon || "";
    const chipText = $("#chip-text");
    if (chipText) chipText.textContent = identity.fingerprint || identity.address.slice(-8);
  }

  function showOnboarding() {
    $("#boot").hidden = true;
    $("#lock-screen").hidden = true;
    $("#app").hidden = true;
    $("#onboarding").hidden = false;
    const back = $("#onboarding-back");
    if (back) {
      back.hidden = !state.onboardingBack;
      $("#onboarding-back-label").textContent = `返回 ${state.onboardingBack || "原账号"}`;
    }
    $("#create-password").focus();
  }

  function showLockScreen() {
    const status = state.status;
    if (!status || !status.identity) {
      showOnboarding();
      return;
    }
    $("#boot").hidden = true;
    $("#app").hidden = true;
    $("#onboarding").hidden = true;
    $("#lock-screen").hidden = false;
    $$(".md-dialog").forEach((dialog) => {
      if (dialog.open && dialog.id !== "dialog-mnemonic") dialog.close();
    });
    const avatar = $("#lock-avatar");
    if (avatar) avatar.innerHTML = status.identity.identicon || "";
    const address = $("#lock-address");
    if (address) address.textContent = status.identity.address;
    const encrypted = status.encrypted !== false;
    $("#unlock-password-field").hidden = !encrypted;
    $("#unlock-hint").hidden = encrypted;
    $("#unlock-password").value = "";
    if (encrypted) $("#unlock-password").focus();
  }

  function showApp() {
    $("#boot").hidden = true;
    $("#onboarding").hidden = true;
    $("#lock-screen").hidden = true;
    $("#app").hidden = false;
    applyIdentity(state.status?.identity);
    if (!state.feedLoaded) loadFeed();
    loadNetwork();
  }

  async function refreshStatus() {
    state.status = await api("/api/status");
    if (!state.status.identity) {
      showOnboarding();
      return state.status;
    }
    if (state.status.locked) {
      showLockScreen();
      return state.status;
    }
    showApp();
    return state.status;
  }

  // ---------------------------------------------------------------------- feed
  function setAvatar(element, event) {
    if (!element) return;
    element.innerHTML = event.identicon || "";
    element.title = event.address || "";
  }

  function renderEmpty(container, title, body) {
    container.innerHTML = `
      <div class="empty-state">
        <svg class="icon"><use href="#i-home"/></svg>
        <h3>${escapeHtml(title)}</h3>
        <p class="md-body-medium">${escapeHtml(body)}</p>
      </div>`;
  }

  function renderPost(event) {
    const article = document.createElement("article");
    article.className = `post-card${event.pinned ? " is-pinned" : ""}`;
    article.dataset.id = event.id;
    const isOwn = Boolean(event.own);
    const parent = event.parent;
    const parentHtml = parent
      ? `<div class="quote-block${parent.deleted ? " quote-block--deleted" : ""}">
           <span class="quote-block__label">${parent.deleted ? "父帖已被作者删除" : `回复 ${escapeHtml((parent.address || "").slice(-8))} · 内嵌父帖`}</span>
           ${parent.deleted ? "（已被删除）" : escapeHtml(parent.content || "")}
         </div>`
      : "";
    article.innerHTML = `
      <header class="post-head">
        <button class="avatar" type="button" data-action="profile" aria-label="查看个人主页" data-avatar></button>
        <div class="post-meta">
          <div class="post-author">
            <span>${escapeHtml(event.fingerprint || event.address.slice(-8))}</span>
            ${isOwn ? '<span class="badge">我</span>' : ""}
            ${event.pinned ? '<span class="badge badge--outline">收藏</span>' : ""}
            ${event.featured ? '<span class="badge badge--outline">置顶</span>' : ""}
          </div>
          <div class="post-sub">
            <span title="${escapeHtml(fullTime(event.created_at))}">${escapeHtml(timeAgo(event.created_at))}</span>
            <span>·</span>
            <span>${event.kind === 2 ? "回复" : "主帖"}</span>
          </div>
        </div>
        <button class="icon-btn" type="button" data-action="more" aria-label="更多">
          <svg class="icon"><use href="#i-info"/></svg>
        </button>
      </header>
      ${parentHtml}
      ${event.kind === 1
        ? `<h3 class="post-title">${escapeHtml(event.title || event.content.slice(0, 30))}</h3>`
        : `<p class="post-content">${escapeHtml(event.content)}</p>`}
      <footer class="post-actions">
        <button class="post-action" type="button" data-action="reply">
          <svg class="icon"><use href="#i-reply"/></svg>回复
        </button>
        <button class="post-action" type="button" data-action="pin">
          <svg class="icon"><use href="#i-pin"/></svg>${event.pinned ? "取消收藏" : "收藏"}
        </button>
        <button class="post-action" type="button" data-action="protect">
          <svg class="icon"><use href="#i-shield"/></svg>保护
        </button>
        ${isOwn ? `
        <button class="post-action" type="button" data-action="feature">
          <svg class="icon"><use href="#i-pin"/></svg>${event.featured ? "取消置顶" : "置顶"}
        </button>
        <button class="post-action" type="button" data-action="keepalive">
          <svg class="icon"><use href="#i-cloud"/></svg>保活
        </button>
        <button class="post-action post-action--danger" type="button" data-action="delete">
          <svg class="icon"><use href="#i-delete"/></svg>删除
        </button>` : ""}
        <span class="post-divider"></span>
        <span class="md-label-medium muted" title="${escapeHtml(event.id)}">${escapeHtml(event.id.slice(0, 10))}</span>
      </footer>`;
    setAvatar($("[data-avatar]", article), event);
    state.eventCache.set(event.id, event);
    return article;
  }

  function renderFeed(events) {
    const list = $("#feed-list");
    if (!list) return;
    list.innerHTML = "";
    if (!events.length) {
      renderEmpty(list, "本地还没有内容", "点“随机拉取”从中继取一批帖子，或发第一条。");
      return;
    }
    const fragment = document.createDocumentFragment();
    events.forEach((event) => fragment.appendChild(renderPost(event)));
    list.appendChild(fragment);
  }

  function renderPinned(events) {
    const list = $("#pinned-list");
    if (!list) return;
    list.innerHTML = "";
    if (!events.length) {
      renderEmpty(list, "还没有收藏", "收藏的内容永久保留，不会参与缓存淘汰。");
      return;
    }
    const fragment = document.createDocumentFragment();
    events.forEach((event) => fragment.appendChild(renderPost(event)));
    list.appendChild(fragment);
  }

  async function loadFeed() {
    if (state.feedLoading) return;
    state.feedLoading = true;
    const list = $("#feed-list");
    if (list && !state.feedLoaded) {
      list.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>';
    }
    try {
      const data = await api("/api/feed?limit=50");
      state.feedLoaded = true;
      renderFeed(data.events);
      const subtitle = $("#feed-subtitle");
      if (subtitle) {
        subtitle.textContent = `本地缓存 · ${data.stats.cache_events} 条 · ${formatBytes(data.stats.cache_bytes)} · 收藏 ${data.stats.pinned_events}`;
      }
    } catch (error) {
      handleError(error);
      if (list) renderEmpty(list, "加载失败", error.message || "");
    } finally {
      state.feedLoading = false;
    }
  }

  async function loadPinned() {
    try {
      const data = await api("/api/pinned");
      renderPinned(data.events);
    } catch (error) {
      handleError(error);
    }
  }

  function renderNetworkRelays(relays) {
    const box = $("#network-relays");
    if (!box) return;
    box.innerHTML = "";
    if (!relays.length) {
      box.innerHTML = '<p class="supporting">未配置中继。</p>';
      return;
    }
    relays.forEach((relay) => {
      const row = document.createElement("div");
      row.className = "network-row";
      const dot = document.createElement("span");
      dot.className = `network-dot ${relay.online ? "is-online" : "is-offline"}`;
      const body = document.createElement("div");
      body.className = "network-row__body";
      const url = document.createElement("div");
      url.className = "network-row__url";
      url.textContent = relay.url;
      const meta = document.createElement("div");
      meta.className = `network-row__meta${relay.online ? "" : " network-row__error"}`;
      meta.textContent = relay.online
        ? `${relay.active_nodes} 节点 · ${relay.events} 事件 · ${relay.latency_ms}ms`
        : `离线：${relay.error}`;
      body.append(url, meta);
      row.append(dot, body);
      box.append(row);
    });
  }

  function renderKnownRelays(urls) {
    const box = $("#network-known");
    if (!box) return;
    box.innerHTML = "";
    if (!urls.length) {
      box.innerHTML = '<p class="supporting">还没有发现其他中继；点“发现中继”或先拉取一次。</p>';
      return;
    }
    urls.forEach((url) => {
      const row = document.createElement("div");
      row.className = "network-row";
      const dot = document.createElement("span");
      dot.className = "network-dot is-online";
      const body = document.createElement("div");
      body.className = "network-row__body";
      const text = document.createElement("div");
      text.className = "network-row__url";
      text.textContent = url;
      const meta = document.createElement("div");
      meta.className = "network-row__meta";
      meta.textContent = "已保存到本地";
      body.append(text, meta);
      row.append(dot, body);
      box.append(row);
    });
  }

  async function discoverRelays() {
    try {
      const result = await api("/api/relays/discover", { method: "POST" });
      snackbar(`已发现并保存 ${result.relays.length} 个中继`);
      await loadNetwork();
    } catch (error) {
      handleError(error);
    }
  }

  async function loadNetwork(showErrors = false) {
    if (state.networkLoading) return;
    state.networkLoading = true;
    const label = $("#network-label");
    const dot = $("#network-dot");
    if (label && state.network === null) label.textContent = "检查中";
    try {
      const data = await api("/api/network");
      state.network = data;
      if (label) label.textContent = `${data.online_nodes} 节点`;
      if (dot) {
        dot.classList.toggle("is-online", data.active_relays > 0);
        dot.classList.toggle("is-offline", data.active_relays === 0);
      }
      const nodes = $("#network-nodes");
      if (nodes) nodes.textContent = data.online_nodes;
      const summary = $("#network-summary");
      if (summary) {
        summary.textContent = `${data.active_relays}/${data.configured_relays} 个中继在线 · 近 ${data.window_seconds}s 心跳`;
      }
      renderNetworkRelays(data.relays || []);
      renderKnownRelays(data.known_relays || []);
      if (showErrors) snackbar("网络状态已刷新");
    } catch (error) {
      if (label) label.textContent = "网络";
      if (dot) {
        dot.classList.remove("is-online");
        dot.classList.add("is-offline");
      }
      const nodes = $("#network-nodes");
      if (nodes) nodes.textContent = "—";
      const summary = $("#network-summary");
      if (summary) summary.textContent = "无法获取网络状态";
      const box = $("#network-relays");
      if (box) box.innerHTML = `<p class="supporting supporting--error">${escapeHtml(error.message)}</p>`;
      if (showErrors) handleError(error);
    } finally {
      state.networkLoading = false;
    }
  }

  function openNetwork() {
    openDialog("dialog-network");
    loadNetwork(true);
  }

  async function openAccounts() {
    openDialog("dialog-accounts");
    await loadAccounts();
  }

  async function loadAccounts() {
    const box = $("#account-list");
    if (!box) return;
    box.innerHTML = '<p class="supporting">正在读取账号…</p>';
    try {
      const data = await api("/api/accounts");
      box.innerHTML = "";
      data.accounts.forEach((account) => {
        const row = document.createElement("button");
        row.type = "button";
        row.className = `account-row${account.current ? " is-current" : ""}`;
        row.innerHTML = `
          <span class="avatar avatar--xs">${account.identicon || ""}</span>
          <span class="account-row__body">
            <span class="account-row__name">${escapeHtml(account.name)}${account.current ? " · 当前" : ""}</span>
            <span class="account-row__meta">${escapeHtml(account.address || "尚未创建身份")}</span>
          </span>`;
        row.addEventListener("click", () => switchAccount(account.name));
        box.appendChild(row);
      });
    } catch (error) {
      box.innerHTML = `<p class="supporting supporting--error">${escapeHtml(error.message)}</p>`;
    }
  }

  async function switchAccount(name) {
    try {
      const result = await api("/api/accounts/switch", { method: "POST", body: { name } });
      closeDialog("dialog-accounts");
      state.status = result.status;
      state.feedLoaded = false;
      state.network = null;
      if (!result.status.identity) {
        showOnboarding();
      } else if (result.status.locked) {
        showLockScreen();
      } else {
        state.onboardingBack = "";
        showApp();
        await loadFeed();
        await loadNetwork();
      }
      snackbar(`已切换到账号 ${name}`);
    } catch (error) {
      handleError(error);
    }
  }

  function randomAccountName() {
    const alphabet = "abcdefghjkmnpqrstuvwxyz23456789";
    let suffix = "";
    const bytes = new Uint8Array(5);
    crypto.getRandomValues(bytes);
    bytes.forEach((byte) => {
      suffix += alphabet[byte % alphabet.length];
    });
    return `acct-${suffix}`;
  }

  async function addAccount() {
    const name = randomAccountName();
    try {
      const data = await api("/api/accounts");
      const current = (data.accounts || []).find((account) => account.current && account.has_identity);
      if (current) state.onboardingBack = current.name;
    } catch (error) {
      // 记不住原账号也不阻塞：仍可切换。
    }
    await switchAccount(name);
  }

  async function doPull() {
    const button = $("#btn-pull");
    if (button) button.disabled = true;
    try {
      const result = await api("/api/pull", { method: "POST", body: { limit: 20 } });
      const parts = [`拉取 ${result.fetched} 条`, `新增 ${result.added}`];
      if (result.filtered) parts.push(`过滤 ${result.filtered}`);
      if (result.rejected) parts.push(`拒收 ${result.rejected}`);
      if (result.errors && result.errors.length) parts.push("中继离线");
      snackbar(parts.join(" · "));
      await loadFeed();
    } catch (error) {
      handleError(error);
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function doRefresh() {
    const button = $("#btn-refresh");
    if (button) button.disabled = true;
    try {
      const result = await api("/api/refresh", { method: "POST", body: { limit: 20 } });
      snackbar(`已清空 ${result.cleared} 条缓存，重新拉取新增 ${result.added} 条`);
      await loadFeed();
      if (state.view === "pinned") await loadPinned();
    } catch (error) {
      handleError(error);
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ------------------------------------------------------------------- compose
  function contentLimit() {
    return Number(state.status?.settings?.max_content_chars || 5000);
  }

  function openCompose() {
    const limit = contentLimit();
    const textarea = $("#compose-content");
    const titleInput = $("#compose-title");
    textarea.value = "";
    textarea.maxLength = limit;
    titleInput.value = "";
    $("#compose-count").textContent = `0 / ${limit}`;
    $("#compose-title-count").textContent = "0 / 30";
    $("#compose-submit").disabled = false;
    openDialog("dialog-compose");
    titleInput.focus();
  }

  function openReply(event) {
    state.replyParent = event;
    const quote = $("#reply-quote");
    if (event.parent && event.parent.deleted) {
      quote.textContent = "父帖已被作者删除";
      quote.classList.add("quote-block--deleted");
    } else {
      quote.textContent = event.content;
      quote.classList.remove("quote-block--deleted");
    }
    const textarea = $("#reply-content");
    const limit = contentLimit();
    textarea.value = "";
    textarea.maxLength = limit;
    $("#reply-count").textContent = `0 / ${limit}`;
    openDialog("dialog-reply");
    textarea.focus();
  }

  function openDetail(event) {
    state.detailEvent = event;
    $("#detail-title").textContent = event.kind === 1 ? (event.title || "无标题") : "回复";
    $("#detail-meta").textContent = `${event.fingerprint} · ${timeAgo(event.created_at)} · ${event.kind === 1 ? "主帖" : "回复"}${event.featured ? " · 置顶" : ""}`;
    const parentBox = $("#detail-parent");
    parentBox.innerHTML = "";
    if (event.parent) {
      const quote = document.createElement("div");
      quote.className = `quote-block${event.parent.deleted ? " quote-block--deleted" : ""}`;
      quote.textContent = event.parent.deleted ? "（父帖已被删除）" : event.parent.content;
      parentBox.appendChild(quote);
    }
    $("#detail-body").textContent = event.content;
    $("#detail-delete").hidden = !event.own;
    const protections = Array.isArray(event.protections) ? event.protections : [];
    const protectButton = $("#detail-protect");
    if (protections.length) {
      protectButton.textContent = `保护(${protections.filter((p) => p.status === "ok").length}/${protections.length})`;
    } else {
      protectButton.textContent = "保护";
    }
    openDialog("dialog-detail");
  }

  async function loadMy() {
    const list = $("#my-list");
    if (!list) return;
    try {
      const profile = await api("/api/me");
      renderMyProfile(profile);
      renderAvatarWorkshop(profile);
      list.innerHTML = "";
      profile.events.forEach((event) => {
        list.appendChild(renderPost(event));
      });
      renderProtectServers();
    } catch (error) {
      handleError(error);
    }
  }

  function renderMyProfile(profile) {
    const card = $("#my-profile-card");
    if (!card) return;
    card.innerHTML = `
      <button class="avatar avatar--xl" type="button" data-action="profile" aria-label="查看个人主页">${profile.identicon}</button>
      <div class="profile-card__body">
        <div class="account-row__name">${escapeHtml(profile.name || `账号 ${profile.fingerprint}`)}</div>
        <div class="account-row__meta">${escapeHtml(profile.address)}</div>
        <div class="account-row__meta">${profile.events.length} 条本地内容 · ${profile.featured_ids.length} 条置顶</div>
      </div>
      <button class="md-btn md-btn--tonal" type="button" data-action="profile" data-address="${escapeHtml(profile.address)}">个人主页</button>`;
  }

  function renderAvatarWorkshop(profile) {
    const box = $("#avatar-workshop");
    if (!box) return;
    box.innerHTML = "";
    [24, 48, 72, 96].forEach((size) => {
      const wrapper = document.createElement("div");
      wrapper.style.textAlign = "center";
      const avatar = document.createElement("span");
      avatar.className = size >= 72 ? "avatar avatar--xl" : "avatar";
      avatar.innerHTML = profile.identicon;
      const label = document.createElement("div");
      label.className = "supporting";
      label.textContent = `${size}px`;
      wrapper.append(avatar, label);
      box.appendChild(wrapper);
    });
  }

  async function openProfile(address) {
    try {
      const profile = await api(`/api/profile/${encodeURIComponent(address)}`);
      state.profileAddress = address;
      const body = $("#profile-body");
      body.innerHTML = `
        <div class="profile-card">
          <span class="avatar avatar--xl">${profile.identicon}</span>
          <div class="profile-card__body">
            <div class="account-row__name">${escapeHtml(profile.name || `账号 ${profile.fingerprint}`)}</div>
            <div class="account-row__meta">${escapeHtml(profile.address)}</div>
            <div class="account-row__meta">${profile.follow ? "已关注" : "未关注"}</div>
          </div>
        </div>
        <div class="md-field md-field--area">
          <textarea id="profile-note" rows="3" maxlength="500" placeholder=" ">${escapeHtml(profile.note || "")}</textarea>
          <label for="profile-note">备注</label>
        </div>
        <div class="dialog-actions">
          <button class="md-btn md-btn--text" type="button" id="profile-note-save">保存备注</button>
        </div>
        <h3 class="md-title-medium">置顶</h3>
        <div id="profile-featured" class="feed-list"></div>
        <h3 class="md-title-medium" style="margin-top:12px">内容</h3>
        <div id="profile-events" class="feed-list"></div>`;
      const featuredIds = new Set(profile.featured_ids || []);
      const featuredBox = $("#profile-featured");
      const eventsBox = $("#profile-events");
      profile.events.forEach((event) => {
        const view = { ...event, featured: featuredIds.has(event.id) };
        (featuredIds.has(event.id) ? featuredBox : eventsBox).appendChild(renderPost(view));
      });
      if (!profile.events.length) {
        eventsBox.innerHTML = '<p class="supporting">本地还没有这个人的内容；先随机拉取。</p>';
      }
      $("#profile-note-save").addEventListener("click", async () => {
        try {
          await api("/api/note", {
            method: "POST",
            body: { address, note: $("#profile-note").value },
          });
          snackbar("备注已保存");
        } catch (error) {
          handleError(error);
        }
      });
      $("#profile-follow").textContent = profile.follow ? "取消关注" : "关注";
      openDialog("dialog-profile");
    } catch (error) {
      handleError(error);
    }
  }

  async function toggleProfileFollow() {
    const address = state.profileAddress;
    if (!address) return;
    const profile = await api(`/api/profile/${encodeURIComponent(address)}`);
    if (profile.follow) {
      await api("/api/settings", { method: "POST", body: { follow: state.status.settings.follow.filter((pubkey) => pubkey !== profile.pubkey) } });
      snackbar("已取消关注");
    } else {
      await api("/api/settings", { method: "POST", body: { follow: [...state.status.settings.follow, profile.address] } });
      snackbar("已关注");
    }
    state.status = await api("/api/status");
    $("#profile-follow").textContent = profile.follow ? "关注" : "取消关注";
    await refreshStatus();
  }

  async function toggleFeature(model) {
    try {
      await api("/api/feature", {
        method: "POST",
        body: { id: model.id, featured: !model.featured },
      });
      snackbar(model.featured ? "已取消置顶" : "置顶广播已发布");
      state.feedLoaded = false;
      await loadFeed();
      if (state.view === "my") await loadMy();
    } catch (error) {
      handleError(error);
    }
  }

  async function protectEvent(model) {
    const servers = state.status?.settings?.protect_servers || [];
    const server = servers[0] || { host: "56.10.14.116", port: 7700, key: "" };
    const ok = await confirmDialog({
      title: "请求保护",
      body: `将向 ${server.host}:${server.port} 发送这条内容的保护请求。`,
      okText: "发送",
    });
    if (!ok) return;
    try {
      const result = await api("/api/protect", {
        method: "POST",
        body: { id: model.id, host: server.host, port: server.port, key: server.key || "" },
      });
      snackbar(result.status === "ok" ? "保护成功" : `保护返回：${result.status}`);
    } catch (error) {
      handleError(error);
    }
  }

  function renderProtectServers() {
    const box = $("#protect-server-list");
    if (!box) return;
    const servers = state.status?.settings?.protect_servers || [];
    box.innerHTML = "";
    if (!servers.length) {
      box.innerHTML = '<p class="supporting">还没有自定义服务器；默认使用 56.10.14.116:7700。</p>';
      return;
    }
    servers.forEach((server, index) => {
      const row = document.createElement("div");
      row.className = "network-row";
      row.innerHTML = `
        <span class="network-dot is-online"></span>
        <div class="network-row__body">
          <div class="network-row__url">${escapeHtml(server.host)}:${server.port}</div>
          <div class="network-row__meta">${server.key ? "带密钥" : "无密钥"}${server.note ? ` · ${escapeHtml(server.note)}` : ""}</div>
        </div>`;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "icon-btn";
      remove.innerHTML = '<svg class="icon"><use href="#i-delete"/></svg>';
      remove.addEventListener("click", async () => {
        const next = servers.filter((_, i) => i !== index);
        try {
          await api("/api/settings", { method: "POST", body: { protect_servers: next } });
          state.status = await api("/api/status");
          renderProtectServers();
          snackbar("已移除保护服务器");
        } catch (error) {
          handleError(error);
        }
      });
      row.appendChild(remove);
      box.appendChild(row);
    });
  }

  async function addProtectServer() {
    const host = $("#protect-host").value.trim();
    const port = Number($("#protect-port").value || 7700);
    const key = $("#protect-key").value.trim();
    if (!host) {
      snackbar("先输入保护服务器地址");
      return;
    }
    const servers = state.status?.settings?.protect_servers || [];
    try {
      await api("/api/settings", {
        method: "POST",
        body: { protect_servers: [...servers, { host, port, key }] },
      });
      $("#protect-host").value = "";
      $("#protect-port").value = "";
      $("#protect-key").value = "";
      state.status = await api("/api/status");
      renderProtectServers();
      snackbar("保护服务器已添加");
    } catch (error) {
      handleError(error);
    }
  }

  async function submitPost(event) {
    event.preventDefault();
    const textarea = $("#compose-content");
    const title = $("#compose-title").value.trim();
    const content = textarea.value.trim();
    if (!title) {
      snackbar("先写一个标题（30 字以内）");
      $("#compose-title").focus();
      return;
    }
    if (title.length > 30) {
      snackbar("标题不能超过 30 字");
      return;
    }
    if (!content) {
      snackbar("写点正文再发");
      return;
    }
    const button = $("#compose-submit");
    button.disabled = true;
    try {
      const result = await api("/api/post", { method: "POST", body: { title, content } });
      closeDialog("dialog-compose");
      snackbar(result.relayed ? "已发布并转播" : "已保存到本地（中继离线，稍后重试）");
      await loadFeed();
    } catch (error) {
      handleError(error);
    } finally {
      button.disabled = false;
    }
  }

  async function submitReply(event) {
    event.preventDefault();
    if (!state.replyParent) return;
    const content = $("#reply-content").value.trim();
    if (!content) {
      snackbar("写点内容再回复");
      return;
    }
    try {
      const result = await api("/api/reply", {
        method: "POST",
        body: { parent_id: state.replyParent.id, content },
      });
      closeDialog("dialog-reply");
      snackbar(result.relayed ? "回复已发布" : "回复已保存（中继离线）");
      await loadFeed();
    } catch (error) {
      handleError(error);
    }
  }

  // -------------------------------------------------------------------- actions
  async function togglePin(event) {
    try {
      await api("/api/pin", { method: "POST", body: { id: event.id, pinned: !event.pinned } });
      snackbar(event.pinned ? "已取消收藏" : "已收藏，永久保留");
      await loadFeed();
      if (state.view === "pinned") await loadPinned();
    } catch (error) {
      handleError(error);
    }
  }

  async function deleteEvent(event) {
    const ok = await confirmDialog({
      title: "删除这条内容？",
      body: "墓碑会广播给其他节点，但删除只是“请求”：已经缓存或忽略墓碑的节点仍可能保留副本。",
      okText: "删除",
      danger: true,
    });
    if (!ok) return;
    try {
      await api("/api/delete", { method: "POST", body: { id: event.id } });
      snackbar("已发布删除墓碑");
      await loadFeed();
      if (state.view === "pinned") await loadPinned();
    } catch (error) {
      handleError(error);
    }
  }

  async function showKeepalive(event) {
    const body = $("#keepalive-body");
    body.innerHTML = '<p class="md-body-medium muted">正在询问中继…</p>';
    openDialog("dialog-keepalive");
    try {
      const result = await api(`/api/keepalive?ids=${encodeURIComponent(event.id)}`);
      const count = result.counts?.[event.id] ?? 0;
      body.innerHTML = `
        <div class="keepalive-number">${count}</div>
        <p class="md-body-medium">个节点向中继声明持有该帖。</p>
        <p class="supporting">这是估算值，可被伪造；不代表内容不会消失。</p>`;
    } catch (error) {
      body.innerHTML = `<p class="supporting supporting--error">${escapeHtml(error.message)}</p>`;
    }
  }

  // ------------------------------------------------------------------ settings
  const shortKey = (key) => `${key.slice(0, 6)}…${key.slice(-4)}`;

  function renderChipSet(container, values, kind) {
    if (!container) return;
    container.innerHTML = "";
    values.forEach((value) => {
      const chip = document.createElement("span");
      chip.className = "filter-chip";
      const label = value.length === 64 ? shortKey(value) : value;
      chip.innerHTML = `<span>${escapeHtml(label)}</span>
        <button type="button" data-remove="${escapeHtml(value)}" data-kind="${kind}" aria-label="移除">
          <svg class="icon"><use href="#i-close"/></svg>
        </button>`;
      container.appendChild(chip);
    });
  }

  function fillSettings() {
    const settings = state.status?.settings;
    if (!settings) return;
    state.settingsDraft = {
      keywords: [...(settings.keywords || [])],
      blacklist: [...(settings.blacklist || [])],
      follow: [...(settings.follow || [])],
    };
    $("#set-cache-events").value = settings.cache_max_events;
    $("#set-cache-mb").value = settings.cache_max_mb;
    $("#set-timeout").value = settings.vault_timeout;
    $("#set-content-limit").value = settings.max_content_chars;
    $("#set-rate").value = settings.rebroadcast_per_sec;
    $("#set-relays").value = (settings.relay_urls || []).join("\n");
    $("#set-ai-enabled").checked = Boolean(settings.ai_filter_enabled);
    $("#set-ai-endpoint").value = settings.ai_filter_endpoint || "";
    $("#set-ai-model").value = settings.ai_filter_model || "";
    const keyInput = $("#set-ai-key");
    keyInput.value = "";
    keyInput.placeholder = " ";
    $("#ai-key-label").textContent = settings.ai_filter_configured
      ? "API Key（已保存，留空不改）"
      : "API Key";
    renderChipSet($("#keyword-chips"), state.settingsDraft.keywords, "keywords");
    renderChipSet($("#blacklist-chips"), state.settingsDraft.blacklist, "blacklist");
    renderChipSet($("#follow-chips"), state.settingsDraft.follow, "follow");
    renderFilterLists();
  }

  function renderFilterLists() {
    const box = $("#filter-list-box");
    if (!box) return;
    const lists = state.status?.filter_lists || [];
    const errors = state.status?.filter_list_errors || [];
    box.innerHTML = "";
    if (!lists.length) {
      box.innerHTML = '<p class="supporting">尚未订阅任何过滤列表。</p>';
    }
    lists.forEach((item) => {
      const row = document.createElement("div");
      row.className = "filter-item";
      row.innerHTML = `<svg class="icon"><use href="#i-shield"/></svg>
        <div><div>${escapeHtml(item.name)}</div>
        <div class="filter-item__meta">签发者 ${escapeHtml(shortKey(item.issuer))} · ${item.keywords.length} 关键词 / ${item.pubkeys.length} 地址</div></div>`;
      box.appendChild(row);
    });
    errors.forEach((text) => {
      const row = document.createElement("p");
      row.className = "supporting supporting--error";
      row.textContent = text;
      box.appendChild(row);
    });
  }

  async function saveSettings(event) {
    event.preventDefault();
    const relays = $("#set-relays").value
      .split(/\s+/)
      .map((item) => item.trim())
      .filter(Boolean);
    const patch = {
      cache_max_events: Number($("#set-cache-events").value),
      cache_max_mb: Number($("#set-cache-mb").value),
      vault_timeout: Number($("#set-timeout").value),
      max_content_chars: Number($("#set-content-limit").value),
      rebroadcast_per_sec: Number($("#set-rate").value),
      relay_urls: relays,
      keywords: state.settingsDraft.keywords,
      blacklist: state.settingsDraft.blacklist,
      follow: state.settingsDraft.follow,
      ai_filter_enabled: $("#set-ai-enabled").checked,
      ai_filter_endpoint: $("#set-ai-endpoint").value.trim(),
      ai_filter_model: $("#set-ai-model").value.trim(),
    };
    const key = $("#set-ai-key").value.trim();
    if (key) patch.ai_filter_api_key = key;
    try {
      await api("/api/settings", { method: "POST", body: patch });
      snackbar("设置已保存");
      await refreshStatus();
      fillSettings();
      await loadFeed();
      loadNetwork();
    } catch (error) {
      handleError(error);
    }
  }

  function addDraftValue(kind, value) {
    const text = value.trim();
    if (!text) return;
    if (state.settingsDraft[kind].includes(text)) {
      snackbar("已经存在");
      return;
    }
    if (kind !== "keywords" && text.length !== 52 && text.length !== 64) {
      snackbar("请输入 52 位地址或 64 位公钥");
      return;
    }
    state.settingsDraft[kind].push(text);
    const map = {
      keywords: "#keyword-chips",
      blacklist: "#blacklist-chips",
      follow: "#follow-chips",
    };
    renderChipSet($(map[kind]), state.settingsDraft[kind], kind);
  }

  // ------------------------------------------------------------------ onboarding
  let createWords = 12;
  let createFmt = "words";

  function bindOnboarding() {
    $$(".onboarding__tabs .segmented__item").forEach((tab) => {
      tab.addEventListener("click", () => {
        $$(".onboarding__tabs .segmented__item").forEach((item) => {
          item.classList.toggle("is-selected", item === tab);
          item.setAttribute("aria-selected", item === tab ? "true" : "false");
        });
        $("#create-form").hidden = tab.dataset.tab !== "create";
        $("#import-form").hidden = tab.dataset.tab !== "import";
      });
    });

    $$("[data-m]").forEach((button) => {
      button.addEventListener("click", () => {
        const mode = button.dataset.m;
        if (mode === "chars") {
          createWords = 12;
          createFmt = "pair";
          $("#mnemonic-mode-hint").textContent =
            "12 字 = 24 个连续汉字，正好写满 12 格备份卡，每格 2 个字。";
        } else {
          createWords = Number(mode);
          createFmt = "words";
          $("#mnemonic-mode-hint").textContent =
            "标准 BIP39 中文词表模式；创建后显示一次，导入时支持任意模式自动识别。";
        }
        $$("[data-m]").forEach((item) => {
          item.classList.toggle("is-selected", item === button);
          item.setAttribute("aria-checked", item === button ? "true" : "false");
        });
      });
    });

    $("#vanity-speedtest").addEventListener("click", async () => {
      const hint = $("#vanity-hint");
      const suffix = $("#create-vanity").value.trim().toLowerCase();
      const button = $("#vanity-speedtest");
      button.disabled = true;
      hint.textContent = "正在测速…";
      try {
        const result = await api(`/api/vanity/benchmark?suffix=${encodeURIComponent(suffix)}`);
        const rate = result.attempts_per_sec || 0;
        if (!suffix || !result.estimated_seconds) {
          hint.textContent = `本机速率约 ${rate.toLocaleString()} 次/秒（末位 a/q 计 2 种，其余每位 32 种）。`;
        } else {
          const seconds = result.estimated_seconds;
          const display =
            seconds < 1
              ? "<1 秒"
              : seconds < 90
                ? `${Math.round(seconds)} 秒`
                : seconds < 5400
                  ? `${Math.round(seconds / 60)} 分钟`
                  : `${(seconds / 3600).toFixed(1)} 小时`;
          const warning =
            seconds > 600
              ? "；远超最长搜索时间，大概率超时，建议换短后缀"
              : seconds > 120
                ? "；建议调大“最长搜索秒数”"
                : "";
          hint.textContent = `速率约 ${rate.toLocaleString()} 次/秒；“${suffix}”期望尝试 ${result.expected_attempts.toLocaleString()} 次，平均约 ${display}${warning}。`;
        }
      } catch (error) {
        hint.textContent = "测速失败，请确认本地服务仍在运行。";
      } finally {
        button.disabled = false;
      }
    });

    $("#create-vanity").addEventListener("input", (event) => {
      const raw = event.target.value.trim();
      const suffix = raw.toLowerCase();
      event.target.value = suffix;
      const hint = $("#vanity-hint");
      if (!suffix) {
        hint.textContent = "地址末位只能是 a 或 q；例如 67a、2xq 这样的后缀。";
        return;
      }
      if (!/^[a-z2-7]{1,6}$/.test(suffix)) {
        hint.textContent = "只允许 a-z 与 2-7；0、1、8、9 不能用于地址后缀。";
        return;
      }
      if (!/[aq]$/.test(suffix)) {
        hint.textContent = `地址末位只能是 a 或 q（base32 填充位决定），以“${suffix.slice(-1)}”结尾的后缀永远搜不到；请改用 ${suffix.slice(0, -1)}a 或 ${suffix.slice(0, -1)}q。`;
        return;
      }
      const space = 2 * 32 ** (suffix.length - 1);
      const estimate = space / 10000;
      hint.textContent = `预计平均 ${estimate < 1 ? "<1" : Math.round(estimate)} 秒（按 1 万次/秒估算）；若超时，提示里会显示实际尝试次数和速率。`;
    });

    $("#create-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const errorBox = $("#create-error");
      errorBox.hidden = true;
      const password = $("#create-password").value;
      const confirm = $("#create-password2").value;
      if ((password || confirm) && password.length < 8) {
        errorBox.textContent = "密码至少 8 位（或两端都留空表示不设密码）";
        errorBox.hidden = false;
        return;
      }
      if ((password || confirm) && password !== confirm) {
        errorBox.textContent = "两次密码不一致";
        errorBox.hidden = false;
        return;
      }
      const suffix = $("#create-vanity").value.trim().toLowerCase();
      $("#create-vanity").value = suffix;
      if (suffix && !/^[a-z2-7]{1,6}$/.test(suffix)) {
        errorBox.textContent = "靓号后缀只能使用 a-z 与 2-7；0、1、8、9 不允许";
        errorBox.hidden = false;
        return;
      }
      if (suffix && !/[aq]$/.test(suffix)) {
        errorBox.textContent = `地址末位只能是 a 或 q；请改用 ${suffix.slice(0, -1)}a 或 ${suffix.slice(0, -1)}q`;
        errorBox.hidden = false;
        return;
      }
      const button = $("#create-submit");
      button.disabled = true;
      const startedAt = Date.now();
      const searchTimer = setInterval(() => {
        const seconds = ((Date.now() - startedAt) / 1000).toFixed(1);
        button.textContent = suffix
          ? `正在搜索“${suffix}”… ${seconds}s`
          : `正在生成密钥… ${seconds}s`;
      }, 100);
      try {
        const result = await api("/api/identity", {
          method: "POST",
          body: {
            password,
            words: createWords,
            fmt: createFmt,
            vanity_suffix: suffix,
            max_seconds: Math.min(600, Math.max(5, Number($("#create-max-seconds").value) || 120)),
          },
        });
        state.pendingMnemonic = result.mnemonic;
        if (result.vanity_attempts) {
          snackbar(`靓号已找到，尝试 ${result.vanity_attempts} 次`);
        }
        openMnemonic(result.mnemonic);
      } catch (error) {
        errorBox.textContent =
          error.code === "identity_exists"
            ? "这个账号已有身份，无法再搜靓号；请在顶栏“切换账号”里新建账号后再搜。"
            : error.message;
        errorBox.hidden = false;
      } finally {
        clearInterval(searchTimer);
        button.disabled = false;
        button.innerHTML = '<svg class="icon"><use href="#i-person"/></svg>创建并解锁';
      }
    });

    $("#import-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const errorBox = $("#import-error");
      errorBox.hidden = true;
      const mnemonic = $("#import-mnemonic").value.trim();
      const password = $("#import-password").value;
      const confirm = $("#import-password2").value;
      if (!mnemonic) {
        errorBox.textContent = "请输入助记词";
        errorBox.hidden = false;
        return;
      }
      if ((password || confirm) && (password.length < 8 || password !== confirm)) {
        errorBox.textContent = "密码至少 8 位且两次一致（或两端都留空表示不加密）";
        errorBox.hidden = false;
        return;
      }
      try {
        await api("/api/identity/import", { method: "POST", body: { mnemonic, password } });
        await refreshStatus();
        state.feedLoaded = false;
        await loadFeed();
      } catch (error) {
        errorBox.textContent = error.message;
        errorBox.hidden = false;
      }
    });
  }

  function mnemonicCells(mnemonic) {
    const parts = mnemonic.trim().split(/\s+/).filter(Boolean);
    if (parts.length === 1 && parts[0].length % 2 === 0 && /[\u4e00-\u9fff]/.test(parts[0])) {
      const text = parts[0];
      return Array.from({ length: text.length / 2 }, (_, i) => text.slice(i * 2, i * 2 + 2));
    }
    return parts;
  }

  function openMnemonic(mnemonic) {
    const grid = $("#mnemonic-grid");
    grid.innerHTML = "";
    state.pendingMnemonicText = mnemonic;
    mnemonicCells(mnemonic).forEach((word, index) => {
      const cell = document.createElement("div");
      cell.className = "mnemonic-word";
      cell.innerHTML = `<span>${String(index + 1).padStart(2, "0")}</span>${escapeHtml(word)}`;
      grid.appendChild(cell);
    });
    $("#mnemonic-saved").checked = false;
    $("#mnemonic-continue").disabled = true;
    openDialog("dialog-mnemonic");
  }

  function bindMnemonic() {
    $("#mnemonic-saved").addEventListener("change", (event) => {
      $("#mnemonic-continue").disabled = !event.target.checked;
    });
    $("#mnemonic-copy").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(
          mnemonicCells(state.pendingMnemonicText).join(" "),
        );
        snackbar("已复制，但仍建议离线手写");
      } catch (error) {
        snackbar("复制失败，请手动选择文本");
      }
    });
    $("#mnemonic-continue").addEventListener("click", async () => {
      state.pendingMnemonicText = "";
      state.pendingMnemonic = "";
      $("#mnemonic-grid").innerHTML = "";
      closeDialog("dialog-mnemonic");
      await refreshStatus();
      state.feedLoaded = false;
      await loadFeed();
    });
    $("#dialog-mnemonic").addEventListener("cancel", (event) => {
      if (state.pendingMnemonic) event.preventDefault();
    });
  }

  // --------------------------------------------------------------------- views
  function showView(view, updateHash = true) {
    state.view = view;
    $$(".view").forEach((section) => {
      section.hidden = section.id !== `view-${view}`;
    });
    $$("[data-view]").forEach((item) => {
      item.classList.toggle("is-active", item.dataset.view === view);
    });
    const fab = $("#fab-compose");
    if (fab) fab.hidden = view !== "feed";
    if (updateHash) history.replaceState(null, "", `#/${view}`);
    if (view === "pinned") loadPinned();
    if (view === "my") loadMy();
    if (view === "settings") fillSettings();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  // ------------------------------------------------------------------ bindings
  function bindApp() {
    $$("[data-view]").forEach((item) => {
      item.addEventListener("click", () => showView(item.dataset.view));
    });
    $("#btn-pull").addEventListener("click", doPull);
    $("#btn-refresh").addEventListener("click", doRefresh);
    $("#btn-lock").addEventListener("click", async () => {
      try {
        await api("/api/lock", { method: "POST" });
        state.status.locked = true;
        showLockScreen();
        snackbar("已锁定");
      } catch (error) {
        handleError(error);
      }
    });
    $("#identity-chip").addEventListener("click", () => openAccounts());
    $("#account-create").addEventListener("click", addAccount);
    $("#lock-switch").addEventListener("click", () => openAccounts());
    $("#lock-add-account").addEventListener("click", addAccount);
    $("#onboarding-back").addEventListener("click", () => {
      if (state.onboardingBack) switchAccount(state.onboardingBack);
    });
    $("#network-chip").addEventListener("click", openNetwork);
    $("#network-refresh").addEventListener("click", () => loadNetwork(true));
    $("#network-discover").addEventListener("click", discoverRelays);
    $("#fab-compose").addEventListener("click", openCompose);
    $("#compose-form").addEventListener("submit", submitPost);
    $("#reply-form").addEventListener("submit", submitReply);
    $("#detail-reply").addEventListener("click", () => {
      if (!state.detailEvent) return;
      const target = state.detailEvent;
      closeDialog("dialog-detail");
      openReply(target);
    });
    $("#detail-delete").addEventListener("click", async () => {
      if (!state.detailEvent) return;
      const target = state.detailEvent;
      closeDialog("dialog-detail");
      await deleteEvent(target);
    });
    $("#compose-content").addEventListener("input", (event) => {
      $("#compose-count").textContent = `${event.target.value.length} / ${contentLimit()}`;
    });
    $("#compose-title").addEventListener("input", (event) => {
      $("#compose-title-count").textContent = `${event.target.value.length} / 30`;
    });
    $("#reply-content").addEventListener("input", (event) => {
      $("#reply-count").textContent = `${event.target.value.length} / ${contentLimit()}`;
    });
    $("#settings-form").addEventListener("submit", saveSettings);

    $$("[data-close]").forEach((button) => {
      button.addEventListener("click", () => {
        const dialog = button.closest("dialog");
        if (dialog) dialog.close();
      });
    });
    $$(".md-dialog").forEach((dialog) => {
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog && dialog.id !== "dialog-mnemonic" && dialog.id !== "dialog-confirm") {
          dialog.close();
        }
      });
      dialog.addEventListener("close", () => {
        if (dialog.id === "dialog-confirm") settleConfirm(false);
      });
    });
    $("#confirm-ok").addEventListener("click", () => settleConfirm(true));
    $("#confirm-cancel").addEventListener("click", () => settleConfirm(false));

    $("#unlock-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const errorBox = $("#unlock-error");
      errorBox.hidden = true;
      try {
        await api("/api/unlock", { method: "POST", body: { password: $("#unlock-password").value } });
        state.feedLoaded = false;
        await refreshStatus();
        await loadFeed();
      } catch (error) {
        errorBox.textContent = error.message;
        errorBox.hidden = false;
      }
    });

    ["keyword", "blacklist", "follow"].forEach((kind) => {
      const input = $(`#${kind}-input`);
      const button = $(`#${kind}-add`);
      const add = () => {
        addDraftValue(kind === "keyword" ? "keywords" : kind, input.value);
        input.value = "";
        input.focus();
      };
      button.addEventListener("click", add);
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          add();
        }
      });
    });

    $("#keyword-chips").addEventListener("click", (event) => {
      const button = event.target.closest("[data-remove]");
      if (!button) return;
      state.settingsDraft.keywords = state.settingsDraft.keywords.filter((item) => item !== button.dataset.remove);
      renderChipSet($("#keyword-chips"), state.settingsDraft.keywords, "keywords");
    });
    $("#blacklist-chips").addEventListener("click", (event) => {
      const button = event.target.closest("[data-remove]");
      if (!button) return;
      state.settingsDraft.blacklist = state.settingsDraft.blacklist.filter((item) => item !== button.dataset.remove);
      renderChipSet($("#blacklist-chips"), state.settingsDraft.blacklist, "blacklist");
    });
    $("#follow-chips").addEventListener("click", (event) => {
      const button = event.target.closest("[data-remove]");
      if (!button) return;
      state.settingsDraft.follow = state.settingsDraft.follow.filter((item) => item !== button.dataset.remove);
      renderChipSet($("#follow-chips"), state.settingsDraft.follow, "follow");
    });

    $("#btn-import-filter").addEventListener("click", () => {
      $("#filter-json").value = "";
      openDialog("dialog-filter");
    });
    $("#filter-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      let payload;
      try {
        payload = JSON.parse($("#filter-json").value);
      } catch (error) {
        snackbar("不是合法 JSON");
        return;
      }
      try {
        const result = await api("/api/filter-list", { method: "POST", body: payload });
        closeDialog("dialog-filter");
        snackbar(`已导入过滤列表「${result.name}」`);
        await refreshStatus();
        fillSettings();
      } catch (error) {
        handleError(error);
      }
    });

    ["#feed-list", "#pinned-list", "#my-list"].forEach((selector) => {
      $(selector).addEventListener("click", (event) => {
        const article = event.target.closest(".post-card");
        if (!article) return;
        const id = article.dataset.id;
        const model = state.eventCache.get(id);
        if (!model) return;
        const button = event.target.closest("[data-action]");
        if (!button) {
          openDetail(model);
          return;
        }
        if (button.dataset.action === "reply") openReply(model);
        if (button.dataset.action === "pin") togglePin(model);
        if (button.dataset.action === "delete") deleteEvent(model);
        if (button.dataset.action === "keepalive") showKeepalive(model);
        if (button.dataset.action === "feature") toggleFeature(model);
        if (button.dataset.action === "protect") protectEvent(model);
        if (button.dataset.action === "profile") {
          const address = button.dataset.address || model.address;
          openProfile(address);
          return;
        }
        if (button.dataset.action === "more") snackbar(`事件 ID：${id}`);
      });
    });

    $("#btn-my-refresh").addEventListener("click", loadMy);
    $("#my-profile-card").addEventListener("click", (event) => {
      const button = event.target.closest('[data-action="profile"]');
      if (button) openProfile(button.dataset.address || state.status.identity.address);
    });
    $("#protect-server-add").addEventListener("click", addProtectServer);
    $("#profile-follow").addEventListener("click", () => toggleProfileFollow().catch(handleError));
    $("#detail-protect").addEventListener("click", async () => {
      if (!state.detailEvent) return;
      closeDialog("dialog-detail");
      await protectEvent(state.detailEvent);
    });
  }

  // --------------------------------------------------------------------- boot
  async function boot() {
    if (!state.token) {
      showBootError("缺少访问令牌。请用终端启动时打印的带 ?token= 的链接打开。");
      return;
    }
    try {
      const session = await api("/api/session", { method: "POST" });
      state.csrf = session.csrf;
      await refreshStatus();
      if (!state.status?.identity) {
        showOnboarding();
      } else if (!state.status.locked) {
        await loadFeed();
      }
      const hash = (location.hash || "#/feed").replace("#/", "");
      if (["feed", "pinned", "settings"].includes(hash)) showView(hash, false);
      state.pollTimer = window.setInterval(async () => {
        if (document.hidden || !state.status?.identity) return;
        try {
          const status = await api("/api/status");
          state.status = status;
          if (status.locked) showLockScreen();
          else loadNetwork();
        } catch (error) {
          if (error.status === 401) showBootError("令牌失效，请重新从终端链接打开");
        }
      }, 20000);
    } catch (error) {
      showBootError(error.status === 401 ? "访问令牌无效，请使用终端打印的链接" : error.message);
    }
  }

  function bindScroll() {
    const bar = $(".app-bar");
    window.addEventListener("scroll", () => {
      bar.classList.toggle("is-scrolled", window.scrollY > 4);
    }, { passive: true });
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindOnboarding();
    bindMnemonic();
    bindApp();
    bindScroll();
    boot();
  });
})();
