// 对话 id 解析来自共用的 sites.js（sidepanel.html 先加载 sites.js）

// ---------- 图标按钮 + 地址缩略显示 ----------
const SVG_NS = "http://www.w3.org/2000/svg";
// 打开原对话并填入：方框 + 向右上箭头（打开/跳转）
const ICON_OPEN_EXTERNAL = [
  ["path", { d: "M15 3h6v6" }],
  ["path", { d: "M10 14 21 3" }],
  ["path", { d: "M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" }],
];
// 标记完成：对勾
const ICON_CHECK = [["path", { d: "M20 6 9 17l-5-5" }]];

/** 方形小图标按钮；按钮文字放原生 title（悬停显示）和 aria-label。 */
function makeIconButton(icon, label, extraClass) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = extraClass ? `icon-btn ${extraClass}` : "icon-btn";
  btn.title = label;
  btn.setAttribute("aria-label", label);
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  for (const [tag, attrs] of icon) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    svg.appendChild(el);
  }
  btn.appendChild(svg);
  return btn;
}

/** 禁用时 disabled 按钮本身不触发悬停，外面包一层 span 承接 title。 */
function wrapForTooltip(btn) {
  if (!btn.disabled) return btn;
  const wrap = document.createElement("span");
  wrap.className = "icon-btn-wrap";
  wrap.title = btn.title;
  wrap.appendChild(btn);
  return wrap;
}

function makeActions(...nodes) {
  const box = document.createElement("div");
  box.className = "icon-actions";
  box.append(...nodes);
  return box;
}

/** 地址缩略：host + …/末段（末段优先取对话 id）；完整地址放 title。 */
function shortUrl(url) {
  if (!url) return "(无 sourceUrl)";
  try {
    const u = new URL(url.trim());
    const info = parseConversation(url);
    const segs = u.pathname.split("/").filter(Boolean);
    let tail = info.valid && info.conversationId ? info.conversationId : segs[segs.length - 1] || "";
    try {
      tail = decodeURIComponent(tail);
    } catch {
      /* 保留原样 */
    }
    if (!tail) return u.host;
    if (segs.length <= 1 && !u.search) return `${u.host}/${tail}`;
    return `${u.host}/…/${tail}`;
  } catch {
    return url;
  }
}

function makeUrlLine(url) {
  const el = document.createElement("div");
  el.className = "url-short";
  el.textContent = shortUrl(url);
  el.title = url || "";
  return el;
}

const { parseConversation } = globalThis.AITB_SITE_LIB;

async function refresh() {
  const settings = await chrome.runtime.sendMessage({ type: "GET_SETTINGS" });
  document.getElementById("receiverBase").value = settings.receiverBase || "";
  document.getElementById("token").value = settings.token || "";
  const list = document.getElementById("list");
  list.innerHTML = "";
  const receipts = Object.values(settings.receipts || {}).sort(
    (a, b) => (b.completedAt || 0) - (a.completedAt || 0)
  );
  const pending = receipts.filter((r) => r.deliveryState === "pending" || r.deliveryState === "injected");
  if (!pending.length) {
    list.textContent = "暂无";
    return;
  }
  for (const r of pending.slice(0, 12)) {
    const hasSrc = parseConversation(r.sourceUrl).valid;
    const div = document.createElement("div");
    div.className = "receipt";
    const head = document.createElement("div");
    head.className = "card-head";
    const title = document.createElement("span");
    title.className = "card-title";
    const b = document.createElement("b");
    b.textContent = r.ticketId || r.receiptKey;
    title.append(b, document.createTextNode(` · ${r.project} · ${r.deliveryState}`));
    head.appendChild(title);
    const key = document.createElement("div");
    key.style.cssText = "color:#999;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap";
    key.textContent = r.receiptKey || "";
    key.title = r.receiptKey || "";
    div.append(head, makeUrlLine(r.sourceUrl), key);
    if (!hasSrc) {
      const warn = document.createElement("div");
      warn.style.cssText = "color:#dc2626;font-size:12px";
      warn.textContent = "缺少原对话链接，请手动粘贴";
      div.append(warn);
    }
    const btn = makeIconButton(
      ICON_OPEN_EXTERNAL,
      hasSrc ? "打开原对话并填入" : "打开原对话并填入（缺少原对话链接）"
    );
    btn.disabled = !hasSrc;
    btn.onclick = async () => {
      document.getElementById("msg").textContent = "正在打开原对话...";
      const resp = await chrome.runtime.sendMessage({ type: "INJECT_RECEIPT", receiptKey: r.receiptKey });
      document.getElementById("msg").textContent = resp?.ok ? "已在原对话填入（未自动发送）" : `失败: ${resp?.error}`;
      refresh();
    };
    const ack = makeIconButton(ICON_CHECK, "标记完成", "icon-done");
    ack.onclick = async () => {
      await chrome.runtime.sendMessage({ type: "MARK_RECEIPT", receiptKey: r.receiptKey, deliveryState: "acked" });
      refresh();
    };
    head.appendChild(makeActions(wrapForTooltip(btn), ack));
    list.appendChild(div);
  }
}

document.getElementById("save").onclick = async () => {
  await chrome.runtime.sendMessage({
    type: "SAVE_SETTINGS",
    patch: {
      receiverBase: document.getElementById("receiverBase").value.trim(),
      token: document.getElementById("token").value.trim(),
    },
  });
  document.getElementById("settingsMsg").textContent = "已保存";
};

document.getElementById("poll").onclick = async () => {
  await chrome.runtime.sendMessage({ type: "POLL_NOW" });
  document.getElementById("msg").textContent = "已请求轮询";
  setTimeout(refresh, 500);
};

refresh();

// ---------- 网页站点 ----------
const siteLib = globalThis.AITB_SITE_LIB;
let siteState = { host_suffixes: [], url_prefixes: [] };
let siteDirty = false;

function renderSites(resp) {
  const box = document.getElementById("sites");
  box.innerHTML = "";
  const ws = siteLib.normalizeWebSites(resp?.webSites || siteState);
  if (!siteDirty) siteState = ws;
  const missing = new Set(resp?.missing || []);
  const rows = [
    ...siteState.host_suffixes.map((h) => ({ kind: "host_suffixes", value: h })),
    ...siteState.url_prefixes.map((h) => ({ kind: "url_prefixes", value: h })),
  ];
  if (!rows.length) {
    box.textContent = "（空：没有站点会显示派单条）";
  }
  for (const r of rows) {
    const div = document.createElement("div");
    div.className = "site";
    const span = document.createElement("span");
    const pats = siteLib.matchPatternsFor({ [r.kind]: [r.value] });
    const needAuth = pats.some((p) => missing.has(p));
    span.textContent = r.value + (needAuth ? "  ⚠ 未授权" : "");
    const del = document.createElement("button");
    del.textContent = "删除";
    del.onclick = () => {
      siteState[r.kind] = siteState[r.kind].filter((v) => v !== r.value);
      siteDirty = true;
      renderSites({ webSites: siteState, missing: [...missing] });
      document.getElementById("siteMsg").textContent = "已修改，点「保存到 config.json」生效";
    };
    div.append(span, del);
    box.appendChild(div);
  }
}

async function loadSites() {
  const resp = await chrome.runtime.sendMessage({ type: "GET_WEB_SITES" });
  renderSites(resp);
}

document.getElementById("addSite").onclick = async () => {
  const raw = document.getElementById("newSite").value.trim();
  if (!raw) return;
  if (/^https?:\/\/[^/]+\/.+/i.test(raw)) {
    if (!siteState.url_prefixes.includes(raw)) siteState.url_prefixes.push(raw);
  } else {
    const host = siteLib.normalizeHostEntry(raw);
    if (!host) {
      document.getElementById("siteMsg").textContent = "域名格式不对";
      return;
    }
    if (!siteState.host_suffixes.includes(host)) siteState.host_suffixes.push(host);
  }
  siteDirty = true;
  document.getElementById("newSite").value = "";
  renderSites({ webSites: siteState });
  document.getElementById("siteMsg").textContent = "已加入列表，点「保存到 config.json」生效";
};

document.getElementById("saveSites").onclick = async () => {
  const resp = await chrome.runtime.sendMessage({ type: "SAVE_WEB_SITES", webSites: siteState });
  siteDirty = false;
  renderSites(resp);
  let msg = resp?.syncedToReceiver ? "已保存到 config.json" : `扩展本地已保存；写 config.json 失败：${resp?.error || ""}`;
  if ((resp?.missing || []).length) msg += "。有站点未授权，点「授权并启用」";
  document.getElementById("siteMsg").textContent = msg;
};

document.getElementById("grantSites").onclick = async () => {
  // chrome.permissions.request 必须在用户点击里直接调用
  const patterns = siteLib.matchPatternsFor(siteState);
  try {
    const ok = await chrome.permissions.request({ origins: patterns });
    await chrome.runtime.sendMessage({ type: "REFRESH_SITE_SCRIPTS" });
    document.getElementById("siteMsg").textContent = ok
      ? "已授权。请刷新对应网页，派单条会出现。"
      : "未授权，这些站点不会注入派单条。";
  } catch (e) {
    document.getElementById("siteMsg").textContent = `授权失败: ${e}`;
  }
  loadSites();
};

loadSites();

// ---------- 进行中的工单（由 background 维护 storage.activeTickets） ----------
const PHASE_TEXT = {
  queued: "排队中",
  processing: "处理中",
  done: "已完成",
  failed: "失败",
  missing: "找不到工单文件",
};

function fmtTime(ms) {
  if (!ms) return "";
  const t = new Date(ms);
  return `${String(t.getHours()).padStart(2, "0")}:${String(t.getMinutes()).padStart(2, "0")}`;
}

function fmtElapsed(from, to) {
  const sec = Math.max(0, Math.round(((to || Date.now()) - from) / 1000));
  if (sec < 60) return `${sec} 秒`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min} 分 ${sec % 60} 秒`;
  return `${Math.floor(min / 60)} 小时 ${min % 60} 分`;
}

async function renderActive() {
  const box = document.getElementById("active");
  const { activeTickets } = await chrome.storage.local.get(["activeTickets"]);
  const list = Object.values(activeTickets || {}).sort((a, b) => (b.startedAt || 0) - (a.startedAt || 0));
  const recent = list.filter((t) => !t.finishedAt || Date.now() - t.finishedAt < 30 * 60 * 1000).slice(0, 8);
  box.innerHTML = "";
  if (!recent.length) {
    box.textContent = "暂无";
    return;
  }
  for (const t of recent) {
    const div = document.createElement("div");
    div.className = `active ${t.phase || ""}`;
    const st = document.createElement("div");
    st.className = "st";
    const running = t.phase === "queued" || t.phase === "processing";
    if (running) {
      const sp = document.createElement("span");
      sp.className = "spin";
      st.appendChild(sp);
    }
    let label = PHASE_TEXT[t.phase] || t.phase || "";
    if (t.phase === "processing" && t.serverState === "doing") label = "处理中（Worker 已接单）";
    if (t.phase === "queued") label = "排队中（等待 Worker 接单）";
    const stText = document.createElement("span");
    stText.className = "st-text";
    stText.textContent = `${t.ticketId || t.fileName} · ${label}`;
    st.append(stText);
    const meta = document.createElement("div");
    meta.className = "meta";
    const elapsed = running ? `已等待 ${fmtElapsed(t.startedAt)}` : `用时 ${fmtElapsed(t.startedAt, t.finishedAt)}`;
    meta.textContent = `${t.project || ""} · ${fmtTime(t.startedAt)} 派单 · ${elapsed}`;
    meta.title = t.sourceUrl || "";
    div.append(st, meta);
    if (t.sourceUrl) div.append(makeUrlLine(t.sourceUrl));
    if (t.phase === "failed" && t.reason) {
      const r = document.createElement("div");
      r.className = "meta";
      r.style.color = "#b91c1c";
      r.textContent = `原因：${t.reason}`;
      div.append(r);
    }
    if (t.phase === "done" && t.receiptKey) {
      const btn = makeIconButton(ICON_OPEN_EXTERNAL, "打开原对话并填入回执");
      btn.onclick = async () => {
        document.getElementById("msg").textContent = "正在打开原对话...";
        const resp = await chrome.runtime.sendMessage({ type: "INJECT_RECEIPT", receiptKey: t.receiptKey });
        document.getElementById("msg").textContent = resp?.ok ? "已在原对话填入（未自动发送）" : `失败: ${resp?.error}`;
        refresh();
      };
      st.appendChild(makeActions(btn));
    }
    box.appendChild(div);
  }
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && (changes.activeTickets || changes.receipts)) {
    renderActive();
    if (changes.receipts) refresh();
  }
});
renderActive();
setInterval(renderActive, 5000);
// 打开侧栏时主动向 Receiver 查一次进度
chrome.runtime.sendMessage({ type: "GET_ACTIVE_TICKETS" }).then(renderActive).catch(() => {});

// ---------- 顶部页签：工单 / 设置（记住上次选中的页签，默认「工单」） ----------
// 两个面板都一直在 DOM 里，切换只是隐藏/显示，所以输入内容、站点列表的未保存修改不会丢。
const SIDEPANEL_TAB_KEY = "sidepanelTab";
const SIDEPANEL_TABS = ["tickets", "settings"];

function showSidepanelTab(name) {
  const tab = SIDEPANEL_TABS.includes(name) ? name : "tickets";
  for (const id of SIDEPANEL_TABS) {
    const btn = document.getElementById(`tab-${id}`);
    const panel = document.getElementById(`panel-${id}`);
    const on = id === tab;
    btn.setAttribute("aria-selected", on ? "true" : "false");
    btn.tabIndex = on ? 0 : -1;
    panel.hidden = !on;
  }
}

async function initSidepanelTabs() {
  let saved;
  try {
    saved = (await chrome.storage.local.get([SIDEPANEL_TAB_KEY]))[SIDEPANEL_TAB_KEY];
  } catch {
    saved = undefined;
  }
  showSidepanelTab(saved);
  SIDEPANEL_TABS.forEach((id, i) => {
    const btn = document.getElementById(`tab-${id}`);
    btn.addEventListener("click", () => {
      showSidepanelTab(id);
      chrome.storage.local.set({ [SIDEPANEL_TAB_KEY]: id }).catch(() => {});
    });
    btn.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const next = SIDEPANEL_TABS[(i + 1) % SIDEPANEL_TABS.length];
      document.getElementById(`tab-${next}`).focus();
      document.getElementById(`tab-${next}`).click();
    });
  });
}

initSidepanelTabs();