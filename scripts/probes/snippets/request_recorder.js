// P-01 请求记录器：在页面内挂 fetch/XHR 钩子，记录 URL/方法/请求体/响应码。
// 用法（Playwright / DevTools evaluate_script）：
//   (${snippet})({ action: "install" })
//   ... 执行交互 ...
//   (${snippet})({ action: "dump", limit: 50 })
// 注意：只记录，不改写请求；安装后同一页面内持续累积。
async (args = {}) => {
  const store = (window.__probeRequests = window.__probeRequests || []);
  const action = args.action || "install";

  if (action === "dump") {
    const limit = Number(args.limit || 50);
    return {
      installed: Boolean(window.__probeRequestsInstalled),
      total: store.length,
      records: store.slice(-limit),
    };
  }

  if (action === "clear") {
    store.length = 0;
    return { cleared: true };
  }

  if (window.__probeRequestsInstalled) {
    return { installed: true, already: true, total: store.length };
  }

  const snapshot = (entry) =>
    store.push(Object.assign({ ts: Date.now(), seq: store.length + 1 }, entry));

  if (window.fetch) {
    const originalFetch = window.fetch.bind(window);
    window.fetch = async function (input, init = {}) {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      const method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
      let body = init && init.body;
      // fetch(new Request(url, {method, body})) 的请求体在 input 里，init.body
      // 是 undefined——不读 Request 克隆就会把真实提交体记成 null，
      // 后续变形器也生成不出针对原字段的变体。
      let requestClone = null;
      if ((body === undefined || body === null) &&
          typeof Request === "function" && input instanceof Request && input.body) {
        try { requestClone = input.clone(); } catch (_) { requestClone = null; }
      }
      if (requestClone) {
        try { body = (await requestClone.text()) || null; }
        catch (_) { body = "[unreadable]"; }
      }
      try {
        if (body && typeof body !== "string" && !(body instanceof FormData)) {
          body = JSON.stringify(body);
        } else if (body instanceof FormData) {
          body = "[FormData]";
        }
      } catch (_) {
        body = String(body);
      }
      const started = Date.now();
      try {
        const response = await originalFetch(input, init);
        snapshot({ transport: "fetch", method, url, body: body ?? null,
                   status: response.status, ms: Date.now() - started, ok: response.ok });
        return response;
      } catch (error) {
        snapshot({ transport: "fetch", method, url, body: body ?? null,
                   status: null, error: String(error), ms: Date.now() - started });
        throw error;
      }
    };
  }

  if (window.XMLHttpRequest) {
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
      this.__probeMeta = { method: String(method || "GET").toUpperCase(), url: String(url || "") };
      return originalOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function (body) {
      const meta = this.__probeMeta || { method: "GET", url: "" };
      const started = Date.now();
      this.addEventListener("loadend", () => {
        snapshot({ transport: "xhr", method: meta.method, url: meta.url,
                   body: typeof body === "string" ? body : body ? "[binary]" : null,
                   status: this.status || null, ms: Date.now() - started,
                   ok: this.status >= 200 && this.status < 300 });
      });
      return originalSend.apply(this, arguments);
    };
  }

  window.__probeRequestsInstalled = true;
  return { installed: true, already: false, total: store.length };
}
