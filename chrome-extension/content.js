(() => {
  if (window.__aiTicketBridgeLoaded) return;
  window.__aiTicketBridgeLoaded = true;

  const MISSING_SOURCE_MSG = "缺少原对话链接，请手动粘贴";

  const bar = document.createElement("div");
  bar.id = "ai-ticket-bridge-bar";

  const title = document.createElement("span");
  title.className = "aitb-title";
  title.textContent = "派单";

  const select = document.createElement("select");
  select.className = "aitb-input aitb-select";
  select.title = "目标 project（来自 Receiver 的项目列表）";
  const LAST_PROJECT_KEY = "lastProject";

  const CONTEXT_INVALID_MSG = "扩展已更新，请刷新本页";
  let contextInvalidated = false;

  function isInvalidatedError(err) {
    let msg = "";
    try {
      msg = String((err && err.message) || err || "");
    } catch {
      msg = "";
    }
    try {
      if (chrome.runtime && chrome.runtime.lastError && chrome.runtime.lastError.message) {
        msg += " " + chrome.runtime.lastError.message;
      }
    } catch {
      msg += " Extension context invalidated";
    }
    return /context invalidated|receiving end does not exist|message port closed/i.test(msg);
  }

  function extensionAlive() {
    try {
      return typeof chrome !== "undefined" && !!chrome.runtime && !!chrome.runtime.id;
    } catch {
      return false;
    }
  }

  function markInvalidated() {
    contextInvalidated = true;
    try {
      status.textContent = CONTEXT_INVALID_MSG;
      status.style.color = "#fca5a5";
    } catch {
      /* ignore */
    }
  }

  /** 统一封装 content.js -> background 的消息；扩展重载后不抛未捕获异常。 */
  async function safeSendMessage(message) {
    if (contextInvalidated || !extensionAlive()) {
      markInvalidated();
      return { ok: false, contextInvalidated: true, error: CONTEXT_INVALID_MSG };
    }
    try {
      const resp = await chrome.runtime.sendMessage(message);
      let lastErr = null;
      try {
        lastErr = chrome.runtime.lastError;
      } catch (e) {
        lastErr = e;
      }
      if (lastErr) {
        if (isInvalidatedError(lastErr)) {
          markInvalidated();
          return { ok: false, contextInvalidated: true, error: CONTEXT_INVALID_MSG };
        }
        return { ok: false, error: String(lastErr.message || lastErr) };
      }
      return resp;
    } catch (e) {
      if (isInvalidatedError(e) || !extensionAlive()) {
        markInvalidated();
        return { ok: false, contextInvalidated: true, error: CONTEXT_INVALID_MSG };
      }
      return { ok: false, error: String((e && e.message) || e) };
    }
  }

  async function safeStorageGet(keys) {
    if (contextInvalidated || !extensionAlive()) {
      markInvalidated();
      return {};
    }
    try {
      return await chrome.storage.local.get(keys);
    } catch (e) {
      if (isInvalidatedError(e)) markInvalidated();
      return {};
    }
  }

  function safeStorageSet(obj) {
    if (contextInvalidated || !extensionAlive()) {
      markInvalidated();
      return;
    }
    try {
      const r = chrome.storage.local.set(obj);
      if (r && typeof r.catch === "function") {
        r.catch((e) => {
          if (isInvalidatedError(e)) markInvalidated();
        });
      }
    } catch (e) {
      if (isInvalidatedError(e)) markInvalidated();
    }
  }

  let projectsLoaded = false;
  let loadingProjects = false;

  function setPlaceholder(text) {
    select.innerHTML = "";
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = text;
    opt.disabled = true;
    opt.selected = true;
    select.appendChild(opt);
    projectsLoaded = false;
  }
  setPlaceholder("加载项目…");

  async function loadProjects() {
    if (loadingProjects) return;
    loadingProjects = true;
    try {
      const resp = await safeSendMessage({ type: "LIST_PROJECTS" });
      if (resp?.contextInvalidated) {
        setPlaceholder(CONTEXT_INVALID_MSG);
        status.textContent = CONTEXT_INVALID_MSG;
        return;
      }
      if (!resp?.ok) {
        if (resp?.status === 401) {
          setPlaceholder("无法加载项目（token 无效）");
        } else {
          setPlaceholder("无法加载项目（Receiver 未启动？）");
        }
        return;
      }
      const projects = Array.isArray(resp.projects) ? resp.projects : [];
      if (!projects.length) {
        setPlaceholder("没有项目：请在 D:\\ai-tickets 建目录");
        return;
      }
      const stored = await safeStorageGet([LAST_PROJECT_KEY]);
      const previous = select.value;
      const preferred = [previous, stored[LAST_PROJECT_KEY]].find((v) => v && projects.includes(v));
      select.innerHTML = "";
      for (const name of projects) {
        const opt = document.createElement("option");
        opt.value = name;
        opt.textContent = name;
        select.appendChild(opt);
      }
      select.value = preferred || projects[0];
      projectsLoaded = true;
    } catch (e) {
      setPlaceholder("无法加载项目（扩展未响应）");
    } finally {
      loadingProjects = false;
    }
  }

  select.addEventListener("mousedown", () => loadProjects());
  select.addEventListener("focus", () => loadProjects());
  select.addEventListener("change", () => {
    if (select.value) safeStorageSet({ [LAST_PROJECT_KEY]: select.value });
  });

  const sendBtn = document.createElement("button");
  sendBtn.className = "aitb-btn";
  sendBtn.textContent = "派发工单";

  const receiptBtn = document.createElement("button");
  receiptBtn.className = "aitb-btn aitb-btn-secondary";
  receiptBtn.textContent = "回执";

  const spinner = document.createElement("span");
  spinner.className = "aitb-spinner";
  spinner.hidden = true;

  const status = document.createElement("span");
  status.className = "aitb-status";

  // 对话 id 解析与输入框查找来自共用的 sites.js（站点适配表）
  const { parseConversation, sameConversation, findChatInput } = globalThis.AITB_SITE_LIB;

  function extractTicketMarkdown() {
    const sel = window.getSelection()?.toString().trim();
    if (sel && (sel.includes("ticket_id:") || sel.includes("# [工单]") || sel.includes("## 1. 核心目标"))) {
      return sel;
    }
    const codeBlocks = Array.from(document.querySelectorAll("pre code, code, pre"));
    const ticketBlock = [...codeBlocks].reverse().find((el) => {
      const t = el.textContent || "";
      return t.includes("ticket_id:") || t.includes("# [工单]") || t.includes("## 1. 核心目标");
    });
    if (ticketBlock) return ticketBlock.textContent.trim();
    const bodyText = document.body?.innerText || "";
    const idx = bodyText.lastIndexOf("ticket_id:");
    if (idx !== -1) {
      const slice = bodyText.slice(Math.max(0, idx - 20), idx + 8000);
      if (slice.includes("---") || slice.includes("# [工单]")) return slice.trim();
    }
    return "";
  }

  function guessProject(content) {
    const m = content.match(/^project:\s*([a-zA-Z0-9_-]+)\s*$/m);
    return m ? m[1] : "";
  }

  sendBtn.addEventListener("click", async () => {
    const content = extractTicketMarkdown();
    if (!content) {
      status.textContent = "未检测到标准工单";
      return;
    }
    if (!projectsLoaded) await loadProjects();
    const project = projectsLoaded ? select.value : "";
    if (!project) {
      const guessed = guessProject(content);
      status.textContent = guessed
        ? `请先在下拉中选择 project（工单里写的是 ${guessed}）`
        : "请先在下拉中选择 project";
      return;
    }
    // 派单时的真实地址栏 URL（含对话 id），由 Receiver 覆盖工单里的 source_url
    const sourceUrl = window.location.href;
    const srcInfo = parseConversation(sourceUrl);
    status.textContent = "派单中...";
    try {
      const resp = await safeSendMessage({
        type: "POST_TICKET",
        payload: {
          project,
          source_url: sourceUrl,
          source_title: document.title,
          content,
        },
      });
      if (resp?.contextInvalidated) {
        status.textContent = CONTEXT_INVALID_MSG;
        return;
      }
      if (!resp?.ok) {
        const err = resp?.json?.error || resp?.error || resp?.status || "失败";
        status.textContent = `失败: ${err}`;
        return;
      }
      safeStorageSet({ [LAST_PROJECT_KEY]: project });
      status.textContent = srcInfo.valid
        ? `已派单 -> ${resp.json.project}（已记录原对话）`
        : `已派单 -> ${resp.json.project}；但当前页没有对话 id，回执将无法自动回到原对话`;
      if (resp.activeKey) {
        // 进入「处理中」显示（会覆盖上面的状态文案）
        beginTracking(resp.activeKey);
      }
    } catch (e) {
      status.textContent = "扩展通信失败";
      console.error(e);
    }
  });

  receiptBtn.addEventListener("click", async () => {
    try {
      const resp = await safeSendMessage({ type: "LIST_RECEIPTS" });
      if (resp?.contextInvalidated) {
        status.textContent = CONTEXT_INVALID_MSG;
        return;
      }
      const pending = (resp?.receipts || [])
        .filter((r) => r.deliveryState === "pending")
        .sort((a, b) => (b.completedAt || 0) - (a.completedAt || 0));
      if (!pending.length) {
        status.textContent = "无待回填回执";
        return;
      }
      const here = window.location.href;
      const mine = pending.filter((r) => sameConversation(r.sourceUrl, here));
      let chosen = null;
      if (mine.length) {
        chosen = mine[0];
      } else if (pending.length === 1) {
        chosen = pending[0];
      } else {
        status.textContent = `有 ${pending.length} 条待回执，请点浏览器工具栏的扩展图标打开侧栏，选择要回填的那条`;
        return;
      }
      if (!parseConversation(chosen.sourceUrl).valid) {
        status.textContent = MISSING_SOURCE_MSG;
        return;
      }
      status.textContent = "正在打开原对话...";
      const fill = await safeSendMessage({
        type: "INJECT_RECEIPT",
        receiptKey: chosen.receiptKey,
      });
      if (fill?.contextInvalidated) {
        status.textContent = CONTEXT_INVALID_MSG;
      } else {
        status.textContent = fill?.ok ? "已在原对话填入回执（未发送）" : `回填失败: ${fill?.error || ""}`;
      }
    } catch (e) {
      status.textContent = "读取回执失败";
    }
  });

  function fillInput(text) {
    const el = findChatInput();
    if (!el) return { ok: false, error: "找不到输入框" };
    el.focus();
    if (el.tagName === "TEXTAREA" || el.tagName === "INPUT") {
      // React 受控组件（DeepSeek 等）需要走原生 setter，否则框架状态不会更新
      const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) setter.call(el, text);
      else el.value = text;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return { ok: true };
    }
    try {
      document.execCommand("selectAll", false);
      document.execCommand("insertText", false, text);
    } catch {
      el.textContent = text;
    }
    el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text }));
    return { ok: true };
  }

  try {
    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === "FILL_INPUT") {
      // 填入前再次确认本页就是派单时的原对话，防止写进新对话
      if (msg.expectedSourceUrl && !sameConversation(window.location.href, msg.expectedSourceUrl)) {
        sendResponse({
          ok: false,
          code: "wrong_conversation",
          error: `当前页不是原对话，未填入。当前: ${window.location.href}`,
        });
        return true;
      }
      sendResponse(fillInput(msg.text || ""));
      return true;
    }
    return false;
  });

  } catch (e) {
    if (isInvalidatedError(e)) markInvalidated();
  }

  bar.append(title, select, sendBtn, receiptBtn, spinner, status);

  // ---------- 派单后「处理中」提示 ----------
  // background 维护 storage.activeTickets（key = "<project>/<文件名>"），这里只负责显示。
  const RUNNING_PHASES = new Set(["queued", "processing"]);
  const RESULT_SHOW_MS = 10 * 60 * 1000; // 完成后结果提示保留多久（刷新页面后）

  const overlay = document.createElement("div");
  overlay.id = "ai-ticket-bridge-overlay";
  overlay.hidden = true;

  const card = document.createElement("div");
  card.id = "ai-ticket-bridge-progress";
  card.hidden = true;

  const cardHead = document.createElement("div");
  cardHead.className = "aitb-prog-head";
  const cardSpin = document.createElement("span");
  cardSpin.className = "aitb-spinner aitb-spinner-lg";
  const cardTitle = document.createElement("span");
  cardTitle.className = "aitb-prog-title";
  cardHead.append(cardSpin, cardTitle);

  const cardDetail = document.createElement("div");
  cardDetail.className = "aitb-prog-detail";

  const cardActions = document.createElement("div");
  cardActions.className = "aitb-prog-actions";
  const cardReceiptBtn = document.createElement("button");
  cardReceiptBtn.className = "aitb-btn";
  cardReceiptBtn.textContent = "填入回执";
  const cardCollapseBtn = document.createElement("button");
  cardCollapseBtn.className = "aitb-btn aitb-btn-secondary";
  cardCollapseBtn.textContent = "收起遮罩";
  const cardCloseBtn = document.createElement("button");
  cardCloseBtn.className = "aitb-btn aitb-btn-secondary";
  cardCloseBtn.textContent = "关闭提示";
  cardActions.append(cardReceiptBtn, cardCollapseBtn, cardCloseBtn);
  card.append(cardHead, cardDetail, cardActions);

  let trackedKey = "";
  let trackedTicket = null;
  const collapsedKeys = new Set(); // 收起遮罩：本页内存，刷新后恢复显示
  const closedKeys = new Set(); // 关闭结果提示

  function urlBelongsHere(sourceUrl) {
    const here = window.location.href;
    if (!sourceUrl) return false;
    if (sameConversation(sourceUrl, here)) return true;
    try {
      const a = new URL(sourceUrl);
      const b = new URL(here);
      const pa = parseConversation(sourceUrl);
      const pb = parseConversation(here);
      // 两边都没有对话 id（如站点首页）时，按同源同路径算本页
      if (!pa.valid && !pb.valid) return a.origin === b.origin && a.pathname === b.pathname;
    } catch {
      /* ignore */
    }
    return false;
  }

  function fmtElapsed(from, to) {
    const sec = Math.max(0, Math.round(((to || Date.now()) - (from || Date.now())) / 1000));
    if (sec < 60) return `${sec} 秒`;
    const min = Math.floor(sec / 60);
    if (min < 60) return `${min} 分 ${sec % 60} 秒`;
    return `${Math.floor(min / 60)} 小时 ${min % 60} 分`;
  }

  function setSendBusy(busy) {
    sendBtn.disabled = busy;
    sendBtn.textContent = busy ? "处理中…" : "派发工单";
    sendBtn.classList.toggle("aitb-btn-busy", busy);
  }

  const PROGRESS_STATUS_TEXTS = new Set([
    "排队中…",
    "工单处理中…",
    "已完成，可点「回执」",
    "工单文件丢失",
    "工单失败",
  ]);

  function hideProgressUi() {
    overlay.hidden = true;
    card.hidden = true;
    spinner.hidden = true;
    bar.classList.remove("aitb-processing", "aitb-done", "aitb-failed");
    setSendBusy(false);
    // 只清掉本功能写的状态文字，别抹掉「未检测到标准工单」等其它提示
    if (PROGRESS_STATUS_TEXTS.has(status.textContent)) {
      status.textContent = "";
      status.style.color = "";
    }
  }

  function renderProgress() {
    const t = trackedTicket;
    if (!t || closedKeys.has(t.key)) {
      hideProgressUi();
      return;
    }
    const running = RUNNING_PHASES.has(t.phase);
    if (!running && t.finishedAt && Date.now() - t.finishedAt > RESULT_SHOW_MS) {
      hideProgressUi();
      return;
    }
    const collapsed = collapsedKeys.has(t.key);
    card.hidden = false;
    overlay.hidden = !running || collapsed;
    spinner.hidden = !running;
    bar.classList.toggle("aitb-processing", running);
    bar.classList.toggle("aitb-done", t.phase === "done");
    bar.classList.toggle("aitb-failed", t.phase === "failed" || t.phase === "missing");
    card.classList.toggle("aitb-prog-running", running);
    card.classList.toggle("aitb-done", t.phase === "done");
    card.classList.toggle("aitb-failed", t.phase === "failed" || t.phase === "missing");
    cardSpin.hidden = !running;
    setSendBusy(running);

    const idText = t.ticketId ? `工单 ${t.ticketId}` : "工单";
    if (running) {
      const queued = t.phase === "queued";
      cardTitle.textContent = queued ? "工单排队中，等待处理…" : "工单正在处理…";
      cardDetail.textContent = `${idText} · ${t.project || ""} · 已等待 ${fmtElapsed(t.startedAt)}。完成后这里会提示，期间可以继续聊天。`;
      status.textContent = queued ? "排队中…" : "工单处理中…";
      status.style.color = "#fcd34d";
      cardReceiptBtn.hidden = true;
      cardCollapseBtn.hidden = collapsed;
      cardCloseBtn.hidden = true;
    } else if (t.phase === "done") {
      cardTitle.textContent = "工单已完成";
      cardDetail.textContent = `${idText} · ${t.project || ""} · 用时 ${fmtElapsed(t.startedAt, t.finishedAt)}。点「填入回执」把执行总结填入原对话输入框（不会自动发送）。`;
      status.textContent = "已完成，可点「回执」";
      status.style.color = "#86efac";
      cardReceiptBtn.hidden = !t.receiptKey;
      cardCollapseBtn.hidden = true;
      cardCloseBtn.hidden = false;
    } else {
      const missing = t.phase === "missing";
      cardTitle.textContent = missing ? "找不到工单文件" : "工单处理失败";
      cardDetail.textContent = `${idText} · ${t.project || ""}${t.reason ? ` · ${t.reason}` : ""}${
        missing ? " · 可能已被手动移走，请在控制台查看" : " · 详见 failed 目录与日志"
      }`;
      status.textContent = missing ? "工单文件丢失" : "工单失败";
      status.style.color = "#fca5a5";
      cardReceiptBtn.hidden = true;
      cardCollapseBtn.hidden = true;
      cardCloseBtn.hidden = false;
    }
  }

  function pickTicketForPage(all) {
    const list = Object.values(all || {}).filter((t) => t && urlBelongsHere(t.sourceUrl));
    if (!list.length) return null;
    if (trackedKey) {
      const cur = list.find((t) => t.key === trackedKey);
      if (cur) return cur;
    }
    const running = list.filter((t) => RUNNING_PHASES.has(t.phase)).sort((a, b) => (b.startedAt || 0) - (a.startedAt || 0));
    if (running.length) return running[0];
    const finished = list
      .filter((t) => t.finishedAt && Date.now() - t.finishedAt <= RESULT_SHOW_MS)
      .sort((a, b) => (b.finishedAt || 0) - (a.finishedAt || 0));
    return finished[0] || null;
  }

  async function syncTrackedFromStorage() {
    const s = await safeStorageGet(["activeTickets"]);
    const t = pickTicketForPage(s.activeTickets);
    trackedTicket = t;
    if (t) trackedKey = t.key;
    renderProgress();
  }

  function beginTracking(key) {
    trackedKey = key;
    collapsedKeys.delete(key);
    closedKeys.delete(key);
    status.style.color = "";
    syncTrackedFromStorage();
  }

  cardCollapseBtn.addEventListener("click", () => {
    if (trackedTicket) collapsedKeys.add(trackedTicket.key);
    renderProgress();
  });
  cardCloseBtn.addEventListener("click", () => {
    if (trackedTicket) closedKeys.add(trackedTicket.key);
    status.style.color = "";
    renderProgress();
  });
  cardReceiptBtn.addEventListener("click", async () => {
    const t = trackedTicket;
    if (!t?.receiptKey) return;
    cardDetail.textContent = "正在打开原对话...";
    const fill = await safeSendMessage({ type: "INJECT_RECEIPT", receiptKey: t.receiptKey });
    cardDetail.textContent = fill?.ok ? "已在原对话填入回执（未发送）" : `回填失败: ${fill?.error || ""}`;
  });

  try {
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && changes.activeTickets) {
        const t = pickTicketForPage(changes.activeTickets.newValue);
        trackedTicket = t;
        if (t) trackedKey = t.key;
        renderProgress();
      }
    });
  } catch (e) {
    if (isInvalidatedError(e)) markInvalidated();
  }

  // 已等待时长每秒刷新；SPA 切换对话时重新判断本页是否有工单
  let lastHref = window.location.href;
  setInterval(() => {
    if (window.location.href !== lastHref) {
      lastHref = window.location.href;
      trackedKey = "";
      trackedTicket = null;
      syncTrackedFromStorage();
      return;
    }
    if (trackedTicket && RUNNING_PHASES.has(trackedTicket.phase)) renderProgress();
  }, 1000);

  // 页面（重新）加载时恢复：向 background 要一次最新状态
  safeSendMessage({ type: "GET_ACTIVE_TICKETS" }).then(() => syncTrackedFromStorage());

  // 只在「网页站点」配置里的域名上显示派单条；配置变化时动态显示/隐藏
  const { isConfiguredSite, DEFAULT_WEB_SITES } = globalThis.AITB_SITE_LIB;
  let barShown = false;
  function applySiteVisibility(webSites) {
    const allowed = isConfiguredSite(window.location.href, webSites || DEFAULT_WEB_SITES);
    if (allowed && !barShown) {
      document.documentElement.appendChild(overlay);
      document.documentElement.appendChild(card);
      document.documentElement.appendChild(bar);
      barShown = true;
      loadProjects();
      syncTrackedFromStorage();
    } else if (!allowed && barShown) {
      bar.remove();
      card.remove();
      overlay.remove();
      barShown = false;
    }
  }
  safeStorageGet(["webSites"]).then((s) => applySiteVisibility(s.webSites));
  try {
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && changes.webSites) applySiteVisibility(changes.webSites.newValue);
    });
  } catch (e) {
    if (isInvalidatedError(e)) markInvalidated();
  }
})();
