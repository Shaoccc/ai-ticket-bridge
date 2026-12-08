// AI Ticket Bridge - 通用站点工具（content.js / background.js / sidepanel.js 共用）
// 哪些站点生效由「网页站点」配置决定（config.json -> web_sites，扩展同步到 chrome.storage.local.webSites）。
// 这里不再写死站点列表；只保留少量「可选」的对话 URL 规则，用于识别没有对话 id 的新对话首页。
(() => {
  const DEFAULT_WEB_SITES = {
    host_suffixes: ["gemini.google.com", "chat.deepseek.com"],
    url_prefixes: [],
  };

  function normalizeWebSites(raw) {
    const out = { host_suffixes: [], url_prefixes: [] };
    const src = raw && typeof raw === "object" ? raw : {};
    for (const h of Array.isArray(src.host_suffixes) ? src.host_suffixes : []) {
      const v = normalizeHostEntry(String(h || ""));
      if (v && !out.host_suffixes.includes(v)) out.host_suffixes.push(v);
    }
    for (const p of Array.isArray(src.url_prefixes) ? src.url_prefixes : []) {
      const v = String(p || "").trim();
      if (/^https?:\/\//i.test(v) && !out.url_prefixes.includes(v)) out.url_prefixes.push(v);
    }
    return out;
  }

  /** 用户输入可能是 "chat.deepseek.com"、"*.deepseek.com"、"https://chat.deepseek.com/xxx" → 取主机名 */
  function normalizeHostEntry(s) {
    let v = s.trim().toLowerCase();
    if (!v) return "";
    if (/^https?:\/\//.test(v)) {
      try {
        v = new URL(v).hostname;
      } catch {
        return "";
      }
    }
    v = v.replace(/^\*\./, "").replace(/\/.*$/, "").replace(/:\d+$/, "");
    if (!/^[a-z0-9.-]+$/.test(v) || !v.includes(".")) return "";
    return v;
  }

  function hostMatchesSuffix(host, suffix) {
    host = (host || "").toLowerCase();
    suffix = (suffix || "").toLowerCase();
    return host === suffix || host.endsWith("." + suffix);
  }

  /** 当前页面 URL 是否在配置的站点列表内 */
  function isConfiguredSite(url, webSites) {
    const ws = normalizeWebSites(webSites || DEFAULT_WEB_SITES);
    let u;
    try {
      u = new URL(url);
    } catch {
      return false;
    }
    if (!/^https?:$/.test(u.protocol)) return false;
    if (ws.host_suffixes.some((s) => hostMatchesSuffix(u.hostname, s))) return true;
    return ws.url_prefixes.some((p) => u.href.startsWith(p));
  }

  /** 由站点配置生成 Chrome match patterns（用于动态注册 content script / 请求权限） */
  function matchPatternsFor(webSites) {
    const ws = normalizeWebSites(webSites);
    const set = new Set();
    for (const s of ws.host_suffixes) {
      set.add(`https://${s}/*`);
      set.add(`https://*.${s}/*`);
    }
    for (const p of ws.url_prefixes) {
      try {
        const u = new URL(p);
        set.add(`${u.protocol}//${u.hostname}/*`);
      } catch {
        /* ignore */
      }
    }
    return [...set];
  }

  /** 由站点配置生成 CORS Origin 列表 */
  function originsFor(webSites) {
    const ws = normalizeWebSites(webSites);
    const set = new Set();
    for (const s of ws.host_suffixes) set.add(`https://${s}`);
    for (const p of ws.url_prefixes) {
      try {
        set.add(new URL(p).origin);
      } catch {
        /* ignore */
      }
    }
    return [...set];
  }

  // ---------- 对话 id 解析 ----------

  function looksLikeConversationId(seg) {
    if (!seg) return false;
    const s = decodeURIComponent(seg);
    if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(s)) return true; // uuid
    if (/^[0-9a-f]{12,}$/i.test(s)) return true; // 长 hex（Gemini）
    if (/^[A-Za-z0-9_-]{8,}$/.test(s) && /\d/.test(s)) return true;
    return false;
  }

  const QUERY_ID_KEYS = ["conversation_id", "conversationId", "chat_id", "chatId", "session_id", "sessionId", "cid"];

  /**
   * 解析对话 URL。返回 { valid, host, conversationId, pathKey, reason }
   * 通用规则：
   *   1. 路径中形如 /s/<id>、/c/<id>、/chat/<id>、/app/<id>、/conversation/<id> 且 <id> 像 id
   *   2. query 中的 conversation_id / chat_id 等
   *   3. 路径最后一段像 id
   * 都没有 → valid=false（视为新对话首页，不自动回填，避免写进新对话）
   */
  function parseConversation(url) {
    if (!url || typeof url !== "string") return { valid: false, reason: "empty" };
    let u;
    try {
      u = new URL(url.trim());
    } catch {
      return { valid: false, reason: "invalid url" };
    }
    if (!/^https?:$/.test(u.protocol)) return { valid: false, reason: "not http" };
    const host = u.hostname.toLowerCase().replace(/^www\./, "");
    const segs = u.pathname.split("/").filter(Boolean);
    const pathKey = segs.join("/");

    const markers = ["s", "c", "chat", "app", "conversation", "thread", "session"];
    for (let i = 0; i < segs.length - 1; i++) {
      if (markers.includes(segs[i].toLowerCase()) && looksLikeConversationId(segs[i + 1])) {
        return { valid: true, host, conversationId: decodeURIComponent(segs[i + 1]), pathKey };
      }
    }
    for (const k of QUERY_ID_KEYS) {
      const v = u.searchParams.get(k);
      if (v && looksLikeConversationId(v)) return { valid: true, host, conversationId: v, pathKey };
    }
    if (segs.length && looksLikeConversationId(segs[segs.length - 1])) {
      return { valid: true, host, conversationId: decodeURIComponent(segs[segs.length - 1]), pathKey };
    }
    return { valid: false, host, pathKey, reason: segs.length ? "no conversation id" : "root path" };
  }

  /** 同主机且同对话 id 才算同一对话 */
  function sameConversation(a, b) {
    const pa = parseConversation(a);
    const pb = parseConversation(b);
    if (!pa.valid || !pb.valid) return false;
    if (pa.host !== pb.host) return false;
    return pa.conversationId === pb.conversationId;
  }

  // ---------- 输入框（通用启发式） ----------

  const GENERIC_INPUT_SELECTORS = [
    "textarea#chat-input",
    'div[contenteditable="true"][aria-label]',
    "textarea",
    'div[contenteditable="true"]',
    '[role="textbox"]',
  ];

  function isVisible(n) {
    const r = n.getBoundingClientRect();
    if (!(r.width > 40 && r.height > 16 && r.bottom > 0 && r.top < window.innerHeight && r.right > 0)) return false;
    const st = window.getComputedStyle(n);
    return st.visibility !== "hidden" && st.display !== "none";
  }

  /** 依次尝试通用选择器；同一选择器内取最靠下的可见元素（聊天输入框通常在底部）。 */
  function findChatInput(doc) {
    doc = doc || document;
    for (const sel of GENERIC_INPUT_SELECTORS) {
      let nodes = [];
      try {
        nodes = Array.from(doc.querySelectorAll(sel));
      } catch {
        continue;
      }
      const visible = nodes.filter((n) => isVisible(n) && !n.closest("#ai-ticket-bridge-bar"));
      if (visible.length) {
        visible.sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top);
        return visible[0];
      }
    }
    return null;
  }

  globalThis.AITB_SITE_LIB = {
    DEFAULT_WEB_SITES,
    normalizeWebSites,
    normalizeHostEntry,
    isConfiguredSite,
    matchPatternsFor,
    originsFor,
    parseConversation,
    sameConversation,
    findChatInput,
  };
})();
