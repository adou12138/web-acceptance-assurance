// P-31 并发双发：同一请求同时发两次，记录两次响应与耗时。
// 只生成并发送调用方给定的请求；是否产生写入由调用方在拿到写授权后决定。
// 用法：(${snippet})({ url: "/api/names", method: "POST",
//                       body: { name: "同名" }, headers: { "Content-Type": "application/json" } })
async (args = {}) => {
  const url = args.url;
  if (!url) return { error: "url required" };
  const method = String(args.method || "POST").toUpperCase();
  const headers = Object.assign({ "Content-Type": "application/json" }, args.headers || {});
  const body = args.body === undefined ? undefined
    : (typeof args.body === "string" ? args.body : JSON.stringify(args.body));

  const send = async (tag) => {
    const started = performance.now();
    try {
      const response = await fetch(url, { method, headers, body, credentials: "same-origin" });
      let text = "";
      try { text = await response.text(); } catch (_) { text = ""; }
      return { tag, status: response.status, ok: response.ok,
               ms: Math.round(performance.now() - started), body: text.slice(0, 500) };
    } catch (error) {
      return { tag, status: null, ok: false,
               ms: Math.round(performance.now() - started), error: String(error) };
    }
  };

  const results = await Promise.all([send("first"), send("second")]);
  const statuses = results.map((item) => item.status);
  return {
    url, method,
    both_succeeded: statuses.every((status) => status && status >= 200 && status < 300),
    statuses,
    results,
  };
}
