import "./sites.js";
// AI Ticket Bridge - background service worker
// 回执路由：按「回执唯一键 receiptKey（done 文件名）」区分回执，按对话 id 匹配/打开原对话；生效站点由「网页站点」配置决定。

const DEFAULTS = {
  receiverBase: "http://127.0.0.1:47821",
  token: "",
  pollSeconds: 8,
  allowHosts: ["gemini.google.com", "www.gemini.google.com", "chat.deepseek.com"],
};

const MISSING_SOURCE_MSG = "缺少原对话链接，请手动粘贴";

async function getSettings() {
  const stored = await chrome.storage.local.get([
    "receiverBase",
    "token",
    "pollSeconds",
    "allowHosts",
    "receipts",
    "storageVersion",
  ]);
  return {
    ...DEFAULTS,
    ...stored,
    receipts: stored.receipts || {},
  };
}

// ---------- URL / 对话 id 解析（站点表在 sites.js） ----------
const { parseConversation, sameConversation } = globalThis.AITB_SITE_LIB;

// ---------- 回执唯一键 ----------

function basename(p) {
  const parts = String(p || "").split(/[/\\]/);
  return parts[parts.length - 1] || "";
}

function receiptKeyOf(r) {
  if (r.receiptKey) return String(r.receiptKey);
  if (r.path) return basename(r.path);
  return `${r.ticketId || "ticket"}|${r.sourceUrl || ""}|${r.completedAt || 0}`;
}

// ---------- 角标 ----------

async function updateBadge() {
  const { receipts } = await getSettings();
  const pending = Object.values(receipts).filter((r) => r.deliveryState === "pending");
  const missing = pending.filter((r) => !parseConversation(r.sourceUrl).valid).length;
  if (missing > 0) {
    await chrome.action.setBadgeText({ text: "!" });
    await chrome.action.setBadgeBackgroundColor({ color: "#dc2626" });
    await chrome.action.setTitle({
      title: `AI Ticket Bridge：${missing} 条回执${MISSING_SOURCE_MSG}`,
    });
    return;
  }
  await chrome.action.setBadgeText({ text: pending.length ? String(pending.length) : "" });
  await chrome.action.setBadgeBackgroundColor({ color: "#2563eb" });
  await chrome.action.setTitle({ title: "AI Ticket Bridge" });
}

// ---------- Receiver ----------

async function bridgeFetch(path, options = {}) {
  const { receiverBase, token } = await getSettings();
  if (!token) {
    throw new Error("未配置 token：请在扩展侧栏中粘贴与 config.json 相同的 token");
  }
  const headers = {
    Authorization: `Bearer ${token}`,
    ...(options.headers || {}),
  };
  const res = await fetch(`${receiverBase}${path}`, { ...options, headers });
  let json = null;
  try {
    json = await res.json();
  } catch {
    json = null;
  }
  return { res, json };
}

async function pollReceipts() {
  try {
    const { res, json } = await bridgeFetch("/receipts", { method: "GET" });
    if (!res.ok || !json?.ok) return;
    const settings = await getSettings();
    const prev = settings.receipts || {};
    const prevList = Object.entries(prev).map(([k, v]) => ({ _k: k, ...v }));
    const server = json.receipts || [];

    // 统计每个 ticketId 在服务端出现次数，用于旧存储迁移判断
    const tidCount = {};
    for (const r of server) tidCount[r.ticketId] = (tidCount[r.ticketId] || 0) + 1;

    const next = {};
    for (const r of server) {
      const key = receiptKeyOf(r);
      let old = prev[key] || prevList.find((p) => p.receiptKey === key);
      if (!old && r.path) old = prevList.find((p) => p.path && p.path === r.path);
      if (!old) {
        // 旧版按 ticketId 存：只有该 ticketId 在服务端唯一、且 sourceUrl 一致时才继承状态
        const legacy = prevList.find(
          (p) => !p.receiptKey && (p._k === r.ticketId || p.ticketId === r.ticketId)
        );
        if (
          legacy &&
          tidCount[r.ticketId] === 1 &&
          (!legacy.sourceUrl || !r.sourceUrl || sameConversation(legacy.sourceUrl, r.sourceUrl) ||
            legacy.sourceUrl === r.sourceUrl)
        ) {
          old = legacy;
        }
      }
      next[key] = {
        receiptKey: key,
        ticketId: r.ticketId || "",
        project: r.project || "",
        sourceUrl: r.sourceUrl || "",
        sourceTitle: r.sourceTitle || "",
        summary: r.summary || "",
        completedAt: r.completedAt || 0,
        path: r.path || "",
        deliveryState: old?.deliveryState || "pending",
      };
    }
    await chrome.storage.local.set({ receipts: next, storageVersion: 2 });
    await updateBadge();
  } catch (e) {
    console.debug("pollReceipts", e);
  }
}

function findReceipt(receipts, msg) {
  if (msg.receiptKey && receipts[msg.receiptKey]) return receipts[msg.receiptKey];
  const list = Object.values(receipts);
  if (msg.receiptKey) {
    const hit = list.find((r) => r.receiptKey === msg.receiptKey);
    if (hit) return hit;
  }
  if (msg.ticketId) {
    const hits = list.filter((r) => r.ticketId === msg.ticketId);
    if (hits.length === 1) return hits[0];
    if (hits.length > 1) return { ambiguous: true, count: hits.length };
  }
  return null;
}

// ---------- 打开 / 激活原对话并填入 ----------

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function waitForTabComplete(tabId, timeoutMs = 25000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const t = await chrome.tabs.get(tabId);
      if (t.status === "complete") return t;
    } catch {
      return null;
    }
    await sleep(300);
  }
  try {
    return await chrome.tabs.get(tabId);
  } catch {
    return null;
  }
}

async function focusTab(tab) {
  await chrome.tabs.update(tab.id, { active: true });
  if (tab.windowId != null) {
    try {
      await chrome.windows.update(tab.windowId, { focused: true });
    } catch {
      /* ignore */
    }
  }
}

async function injectReceipt(msg) {
  const { receipts } = await getSettings();
  const item = findReceipt(receipts, msg);
  if (!item) return { ok: false, error: "receipt not found" };
  if (item.ambiguous) {
    return { ok: false, error: "同一 ticket_id 有多条回执，请在扩展侧栏里选择具体那条" };
  }
  const source = item.sourceUrl;
  const parsed = parseConversation(source);
  if (!parsed.valid) {
    await updateBadge();
    return {
      ok: false,
      code: "missing_source",
      error: `${MISSING_SOURCE_MSG}（sourceUrl=${source || "空"}）`,
    };
  }

  // 1. 找已经打开原对话的标签页（按对话 id 匹配，忽略 query/hash、/u/<n>/ 前缀差异）
  const tabs = await chrome.tabs.query({});
  let tab = tabs.find((t) => sameConversation(t.url || "", source)) || null;
  let opened = false;
  if (tab) {
    await focusTab(tab);
  } else {
    // 2. 没有则用原链接新开标签页（绝不用站点首页）
    tab = await chrome.tabs.create({ url: source, active: true });
    opened = true;
  }

  const loaded = await waitForTabComplete(tab.id);
  if (!loaded) return { ok: false, error: "标签页已关闭" };

  // 3. 校验落地页确实是原对话；被重定向到新对话/首页则不填
  let landed = loaded.url || "";
  if (!sameConversation(landed, source)) {
    // SPA 可能稍后才稳定 URL，再等几秒
    for (let i = 0; i < 8 && !sameConversation(landed, source); i++) {
      await sleep(700);
      try {
        landed = (await chrome.tabs.get(tab.id)).url || "";
      } catch {
        return { ok: false, error: "标签页已关闭" };
      }
    }
  }
  if (!sameConversation(landed, source)) {
    return {
      ok: false,
      code: "redirected",
      error: `打开后不是原对话，已停止填入。原链接: ${source}；当前: ${landed || "未知"}`,
    };
  }

  // 4. 让 content script 填入（它会再次校验对话 id），不自动发送
  const expected = parsed.conversationId;
  for (let attempt = 0; attempt < 15; attempt++) {
    try {
      const resp = await chrome.tabs.sendMessage(tab.id, {
        type: "FILL_INPUT",
        text: item.summary || "",
        expectedConversationId: expected,
        expectedSourceUrl: source,
      });
      if (resp?.ok) {
        const cur = await getSettings();
        const map = cur.receipts || {};
        if (map[item.receiptKey]) {
          map[item.receiptKey].deliveryState = "injected";
          await chrome.storage.local.set({ receipts: map });
        }
        await updateBadge();
        return { ok: true, opened, tabUrl: landed };
      }
      if (resp?.code === "wrong_conversation") {
        return { ok: false, error: resp.error };
      }
    } catch {
      /* content script not ready */
    }
    await sleep(800);
  }
  return { ok: false, error: "页面未就绪或找不到输入框，可手动复制执行总结" };
}

// ---------- 侧栏（Side Panel） ----------
// 点工具栏图标直接打开侧栏（manifest 已去掉 default_popup）。钉住（pin）只能由用户在侧栏标题栏点击。
async function enableSidePanelOnActionClick() {
  try {
    if (chrome.sidePanel?.setPanelBehavior) {
      await chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
    }
  } catch (e) {
    console.warn("setPanelBehavior failed", e);
  }
}
enableSidePanelOnActionClick();

// ---------- 进行中的工单（activeTickets） ----------
// key = "<project>/<派单时落盘的文件名>"。Receiver 新增 GET /ticket-status 可查该文件在
// inbox / doing / done / failed 哪个目录；旧 Receiver 没有该接口时退化为只等 done 回执。

const ACTIVE_FAST_POLL_MS = 4000;
const ACTIVE_KEEP_FINISHED_MS = 2 * 60 * 60 * 1000;
const ACTIVE_GIVE_UP_MS = 3 * 60 * 60 * 1000;
const TERMINAL_PHASES = new Set(["done", "failed", "missing"]);
let activeFastTimer = null;
let activeCheckRunning = false;

function baseNameOf(pth) {
  const parts = String(pth || "").split(/[/\\]/);
  return parts[parts.length - 1] || "";
}

async function getActiveTickets() {
  const s = await chrome.storage.local.get(["activeTickets"]);
  return s.activeTickets && typeof s.activeTickets === "object" ? s.activeTickets : {};
}

function isRunningTicket(t) {
  return !TERMINAL_PHASES.has(t.phase);
}

async function registerActiveTicket({ project, ticketId, savedTo, sourceUrl }) {
  const fileName = baseNameOf(savedTo);
  if (!project || !fileName) return null;
  const key = `${project}/${fileName}`;
  const all = await getActiveTickets();
  all[key] = {
    key,
    project,
    ticketId: ticketId || "",
    fileName,
    savedTo: savedTo || "",
    sourceUrl: sourceUrl || "",
    startedAt: Date.now(),
    phase: "queued",
    serverState: "inbox",
    receiptKey: "",
    reason: "",
    finishedAt: 0,
    missingCount: 0,
  };
  pruneActiveTickets(all);
  await chrome.storage.local.set({ activeTickets: all });
  scheduleActiveFastPoll();
  return all[key];
}

function pruneActiveTickets(all) {
  const now = Date.now();
  for (const [k, t] of Object.entries(all)) {
    if (t.finishedAt && now - t.finishedAt > ACTIVE_KEEP_FINISHED_MS) delete all[k];
  }
  const keys = Object.keys(all).sort((a, b) => (all[b].startedAt || 0) - (all[a].startedAt || 0));
  for (const k of keys.slice(30)) delete all[k];
}

function receiptForTicket(receipts, t) {
  const list = Object.values(receipts || {});
  const exact = list.find((r) => r.receiptKey === t.key || (r.project === t.project && baseNameOf(r.path) === t.fileName));
  if (exact) return exact;
  // worker 同名冲突改名：<stem>-<ts>.md
  const stem = t.fileName.replace(/\.md$/i, "");
  return (
    list.find(
      (r) => r.project === t.project && baseNameOf(r.path).startsWith(`${stem}-`) && (r.completedAt || 0) * 1000 >= (t.startedAt || 0) - 60000
    ) || null
  );
}

async function fetchTicketStatus(t) {
  const q = new URLSearchParams({ project: t.project, file: t.fileName });
  try {
    const { res, json } = await bridgeFetch(`/ticket-status?${q}`, { method: "GET" });
    if (res.status === 404) return { unsupported: true };
    if (!res.ok || !json?.ok) return { error: json?.error || `HTTP ${res.status}` };
    return json;
  } catch (e) {
    return { error: String(e?.message || e) };
  }
}

async function checkActiveTickets() {
  if (activeCheckRunning) return;
  activeCheckRunning = true;
  try {
    const all = await getActiveTickets();
    const running = Object.values(all).filter(isRunningTicket);
    if (!running.length) return;
    const { receipts } = await getSettings();
    let changed = false;
    for (const t of running) {
      const before = JSON.stringify(t);
      const st = await fetchTicketStatus(t);
      const rc = receiptForTicket(receipts, t);
      if (st.state) {
        t.serverState = st.state;
        t.statusApi = "ok";
        if (st.state === "inbox") {
          t.phase = "queued";
          t.missingCount = 0;
        } else if (st.state === "doing") {
          t.phase = "processing";
          t.missingCount = 0;
        } else if (st.state === "done") {
          t.phase = "done";
          t.receiptKey = st.receiptKey || rc?.receiptKey || t.key;
          t.finishedAt = Date.now();
        } else if (st.state === "failed") {
          t.phase = "failed";
          t.reason = st.reason || "";
          t.finishedAt = Date.now();
        } else if (st.state === "missing") {
          t.missingCount = (t.missingCount || 0) + 1;
          // 文件在目录间移动的瞬间可能查不到，连续多次才判定
          if (rc) {
            t.phase = "done";
            t.receiptKey = rc.receiptKey;
            t.finishedAt = Date.now();
          } else if (t.missingCount >= 3) {
            t.phase = "missing";
            t.finishedAt = Date.now();
          }
        }
      } else {
        // 旧 Receiver（无 /ticket-status）或 Receiver 暂时不可达：只靠 done 回执判断完成
        t.statusApi = st.unsupported ? "unsupported" : "error";
        if (rc) {
          t.phase = "done";
          t.receiptKey = rc.receiptKey;
          t.finishedAt = Date.now();
        } else if (t.phase === "queued") {
          t.phase = "processing";
        }
      }
      if (!TERMINAL_PHASES.has(t.phase) && Date.now() - (t.startedAt || 0) > ACTIVE_GIVE_UP_MS) {
        t.phase = "missing";
        t.reason = "超过 3 小时仍无结果，已停止跟踪";
        t.finishedAt = Date.now();
      }
      if (JSON.stringify(t) !== before) changed = true;
    }
    if (changed) {
      pruneActiveTickets(all);
      await chrome.storage.local.set({ activeTickets: all });
    }
  } finally {
    activeCheckRunning = false;
  }
  scheduleActiveFastPoll();
}

// Service worker 存活期间用 4 秒定时器加快刷新；休眠后由 9 秒左右的 alarm 兜底
async function scheduleActiveFastPoll() {
  const all = await getActiveTickets();
  const anyRunning = Object.values(all).some(isRunningTicket);
  if (anyRunning && !activeFastTimer) {
    activeFastTimer = setInterval(() => {
      pollReceipts().then(checkActiveTickets);
    }, ACTIVE_FAST_POLL_MS);
  } else if (!anyRunning && activeFastTimer) {
    clearInterval(activeFastTimer);
    activeFastTimer = null;
  }
}

// ---------- 网页站点（可配置域名）与动态 content script ----------

const SITE_LIB = globalThis.AITB_SITE_LIB;
const DYNAMIC_SCRIPT_ID = "aitb-dynamic-sites";
// manifest 里静态声明的 content script 覆盖这些；动态注册时排除，避免重复注入
const STATIC_MATCHES = [
  "https://gemini.google.com/*",
  "https://www.gemini.google.com/*",
  "https://chat.deepseek.com/*",
];

async function getWebSites() {
  const s = await chrome.storage.local.get(["webSites"]);
  return SITE_LIB.normalizeWebSites(s.webSites || SITE_LIB.DEFAULT_WEB_SITES);
}

async function syncWebSitesFromReceiver() {
  try {
    const { res, json } = await bridgeFetch("/web-sites", { method: "GET" });
    if (res.ok && json?.ok && json.web_sites) {
      const next = SITE_LIB.normalizeWebSites(json.web_sites);
      const cur = await getWebSites();
      if (JSON.stringify(next) !== JSON.stringify(cur)) {
        await chrome.storage.local.set({ webSites: next });
      }
    }
  } catch {
    /* receiver not running or no token: keep local copy */
  }
  await refreshDynamicScripts();
}

async function permissionState(webSites) {
  const patterns = SITE_LIB.matchPatternsFor(webSites);
  const granted = [];
  const missing = [];
  for (const p of patterns) {
    let ok = false;
    try {
      ok = await chrome.permissions.contains({ origins: [p] });
    } catch {
      ok = false;
    }
    (ok ? granted : missing).push(p);
  }
  return { granted, missing };
}

async function refreshDynamicScripts() {
  const ws = await getWebSites();
  const { granted } = await permissionState(ws);
  const matches = granted.filter((m) => !STATIC_MATCHES.includes(m));
  let existing = [];
  try {
    existing = await chrome.scripting.getRegisteredContentScripts({ ids: [DYNAMIC_SCRIPT_ID] });
  } catch {
    existing = [];
  }
  const prev = existing[0]?.matches || [];
  if (JSON.stringify([...prev].sort()) === JSON.stringify([...matches].sort())) return;
  try {
    if (existing.length) await chrome.scripting.unregisterContentScripts({ ids: [DYNAMIC_SCRIPT_ID] });
  } catch {
    /* ignore */
  }
  if (!matches.length) return;
  try {
    await chrome.scripting.registerContentScripts([
      {
        id: DYNAMIC_SCRIPT_ID,
        matches,
        js: ["sites.js", "content.js"],
        css: ["content.css"],
        runAt: "document_idle",
        persistAcrossSessions: true,
      },
    ]);
  } catch (e) {
    console.warn("registerContentScripts failed", e);
  }
}

async function saveWebSites(webSites) {
  const next = SITE_LIB.normalizeWebSites(webSites);
  let synced = false;
  let error = "";
  try {
    const { res, json } = await bridgeFetch("/web-sites", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ web_sites: next }),
    });
    synced = !!(res.ok && json?.ok);
    if (!synced) error = json?.error || `HTTP ${res.status}`;
  } catch (e) {
    error = String(e?.message || e);
  }
  // 本地始终保存，content script 据此决定是否显示派单条
  await chrome.storage.local.set({ webSites: next });
  await refreshDynamicScripts();
  const perm = await permissionState(next);
  return { ok: true, webSites: next, syncedToReceiver: synced, error, ...perm };
}

chrome.runtime.onInstalled.addListener(async () => {
  const cur = await chrome.storage.local.get(["receiverBase", "pollSeconds", "allowHosts", "receipts"]);
  const patch = {};
  if (!cur.receiverBase) patch.receiverBase = DEFAULTS.receiverBase;
  if (!cur.pollSeconds) patch.pollSeconds = DEFAULTS.pollSeconds;
  if (!cur.allowHosts) patch.allowHosts = DEFAULTS.allowHosts;
  if (!cur.receipts) patch.receipts = {};
  if (Object.keys(patch).length) await chrome.storage.local.set(patch);
  chrome.alarms.create("poll-receipts", { periodInMinutes: 0.15 });
  enableSidePanelOnActionClick();
  await pollReceipts();
  await syncWebSitesFromReceiver();
});

chrome.runtime.onStartup?.addListener(() => {
  pollReceipts();
  syncWebSitesFromReceiver();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "poll-receipts") {
    pollReceipts().then(checkActiveTickets);
    syncWebSitesFromReceiver();
  }
});
chrome.permissions.onAdded?.addListener(() => refreshDynamicScripts());
chrome.permissions.onRemoved?.addListener(() => refreshDynamicScripts());

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg?.type === "LIST_PROJECTS") {
      try {
        const { res, json } = await bridgeFetch("/projects", { method: "GET" });
        sendResponse({
          ok: !!(res.ok && json?.ok),
          status: res.status,
          projects: Array.isArray(json?.projects) ? json.projects : [],
          error: json?.error || "",
        });
      } catch (e) {
        sendResponse({ ok: false, status: 0, projects: [], error: String(e?.message || e) });
      }
      return;
    }
    if (msg?.type === "POST_TICKET") {
      const { res, json } = await bridgeFetch("/tickets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(msg.payload),
      });
      const ok = !!(res.ok && json?.ok);
      let active = null;
      if (ok) {
        active = await registerActiveTicket({
          project: json.project || msg.payload?.project || "",
          ticketId: json.ticket_id || "",
          savedTo: json.saved_to || "",
          sourceUrl: msg.payload?.source_url || "",
        });
      }
      sendResponse({ ok, status: res.status, json, activeKey: active?.key || "" });
      return;
    }
    if (msg?.type === "GET_ACTIVE_TICKETS") {
      await pollReceipts();
      await checkActiveTickets();
      sendResponse({ ok: true, activeTickets: await getActiveTickets() });
      return;
    }
    if (msg?.type === "DISMISS_ACTIVE_TICKET") {
      const all = await getActiveTickets();
      if (msg.key && all[msg.key]) {
        delete all[msg.key];
        await chrome.storage.local.set({ activeTickets: all });
        scheduleActiveFastPoll();
      }
      sendResponse({ ok: true });
      return;
    }
    if (msg?.type === "GET_WEB_SITES") {
      await syncWebSitesFromReceiver();
      const ws = await getWebSites();
      const perm = await permissionState(ws);
      sendResponse({ ok: true, webSites: ws, ...perm });
      return;
    }
    if (msg?.type === "SAVE_WEB_SITES") {
      sendResponse(await saveWebSites(msg.webSites));
      return;
    }
    if (msg?.type === "REFRESH_SITE_SCRIPTS") {
      await refreshDynamicScripts();
      const ws = await getWebSites();
      sendResponse({ ok: true, webSites: ws, ...(await permissionState(ws)) });
      return;
    }
    if (msg?.type === "GET_SETTINGS") {
      sendResponse(await getSettings());
      return;
    }
    if (msg?.type === "SAVE_SETTINGS") {
      await chrome.storage.local.set(msg.patch || {});
      sendResponse({ ok: true });
      return;
    }
    if (msg?.type === "LIST_RECEIPTS") {
      await pollReceipts();
      const { receipts } = await getSettings();
      sendResponse({ receipts: Object.values(receipts || {}) });
      return;
    }
    if (msg?.type === "MARK_RECEIPT") {
      const { receipts } = await getSettings();
      const item = findReceipt(receipts, msg);
      if (item && !item.ambiguous && receipts[item.receiptKey]) {
        receipts[item.receiptKey].deliveryState = msg.deliveryState;
        await chrome.storage.local.set({ receipts });
        await updateBadge();
      }
      sendResponse({ ok: true });
      return;
    }
    if (msg?.type === "INJECT_RECEIPT") {
      sendResponse(await injectReceipt(msg));
      return;
    }
    if (msg?.type === "POLL_NOW") {
      await pollReceipts();
      sendResponse({ ok: true });
      return;
    }
    if (msg?.type === "PARSE_URL") {
      sendResponse(parseConversation(msg.url));
      return;
    }
    sendResponse({ ok: false, error: "unknown message" });
  })().catch((e) => sendResponse({ ok: false, error: String(e) }));
  return true;
});

pollReceipts();
syncWebSitesFromReceiver();
scheduleActiveFastPoll();
