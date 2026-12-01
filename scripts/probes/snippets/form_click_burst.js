// P-32 表单连点：连点提交按钮 N 次，记录每次响应码与本次新增记录数。
// 用法：(${snippet})({ button: "#save", times: 5, intervalMs: 30,
//                       countUrl: "/api/names", countPath: "items" })
// countUrl 为只读 GET；没有就不统计数量，只返回响应序列。
async (args = {}) => {
  const button = document.querySelector(args.button || "#save");
  if (!button) return { error: "button not found", button: args.button || "#save" };
  const times = Math.max(1, Number(args.times || 5));
  const intervalMs = Number(args.intervalMs || 30);
  const store = (window.__probeRequests = window.__probeRequests || []);

  const readCount = async () => {
    const response = await fetch(args.countUrl, { credentials: "same-origin" });
    const data = await response.json();
    const path = args.countPath || "items";
    const value = path.split(".").reduce((node, key) => (node == null ? node : node[key]), data);
    if (Array.isArray(value)) return value.length;
    if (typeof value === "number") return value;
    return null;
  };

  // created_records 必须是本轮新增数：先取基线再取终值，差值才是本批创建量。
  // 直接把终值总量当创建数，会把存量记录误算成"防重失败"。
  // 注意：countUrl 须返回稳定全量计数；分页接口若把新记录挤出当前页会低估，
  // 必要时让 countPath 指向总数或用本轮唯一标识筛选。
  let baseline = null;
  let baseline_error = null;
  if (args.countUrl) {
    try { baseline = await readCount(); }
    catch (error) { baseline_error = "count_failed: " + String(error); }
  }

  const before = store.length;
  for (let i = 0; i < times; i += 1) {
    button.click();
    if (i < times - 1 && intervalMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, intervalMs));
    }
  }
  await new Promise((resolve) => setTimeout(resolve, Number(args.waitMs || 500)));

  const requests = store.slice(before).map((item) => ({
    seq: item.seq, method: item.method, url: item.url,
    status: item.status, body: item.body, ms: item.ms,
  }));
  const statuses = requests.map((item) => item.status);
  const success = statuses.filter((status) => status && status >= 200 && status < 300).length;

  let created = baseline_error || null;
  let total_records = null;
  if (args.countUrl && !baseline_error) {
    try {
      total_records = await readCount();
      if (typeof baseline === "number" && typeof total_records === "number") {
        created = total_records - baseline;
      } else {
        created = "count_unavailable";
      }
    } catch (error) {
      created = "count_failed: " + String(error);
    }
  }

  return {
    clicks: times,
    request_count: requests.length,
    success_count: success,
    distinct_statuses: Array.from(new Set(statuses)),
    created_records: created,
    total_records,
    baseline_records: baseline,
    requests,
  };
}
