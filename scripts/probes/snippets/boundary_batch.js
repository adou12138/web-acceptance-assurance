// P-21/P-22/P-24 边界值批打：对一个控件连续提交一组值，返回每次的响应码与提示。
// 先运行 request_recorder.js 的 install，才能拿到响应码；未安装时 status 为 null。
// 用法：(${snippet})({ selector: "#name", button: "#save", message: "#msg",
//                       values: ["", " ", "A".repeat(21), "A".repeat(20)] })
async (args = {}) => {
  const selector = args.selector || "#name";
  const buttonSelector = args.button || "#save";
  const messageSelector = args.message || "#msg";
  const waitMs = Number(args.waitMs || 160);
  const values = Array.isArray(args.values) ? args.values : [];

  const control = document.querySelector(selector);
  const button = document.querySelector(buttonSelector);
  if (!control) return { error: "control not found", selector };
  if (!button) return { error: "button not found", button: buttonSelector };

  const store = (window.__probeRequests = window.__probeRequests || []);
  const results = [];

  const setValue = (value) => {
    if (control instanceof HTMLInputElement || control instanceof HTMLTextAreaElement) {
      control.focus();
      control.value = value;
      control.dispatchEvent(new Event("input", { bubbles: true }));
      control.dispatchEvent(new Event("change", { bubbles: true }));
    } else if (control instanceof HTMLSelectElement) {
      control.value = value;
      control.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      control.textContent = value;
    }
  };

  for (const value of values) {
    const before = store.length;
    const beforeText = (document.querySelector(messageSelector) || {}).textContent || "";
    let thrown = null;
    try {
      setValue(value);
      button.click();
    } catch (error) {
      thrown = String(error);
    }
    await new Promise((resolve) => setTimeout(resolve, waitMs));
    const requests = store.slice(before).map((item) => ({
      method: item.method, url: item.url, status: item.status,
      body: item.body, ms: item.ms,
    }));
    const afterText = (document.querySelector(messageSelector) || {}).textContent || "";
    results.push({
      value,
      value_len: typeof value === "string" ? value.length : null,
      requests,
      status: requests.length ? requests[requests.length - 1].status : null,
      message_before: beforeText,
      message_after: afterText,
      thrown,
    });
  }

  return { selector, button: buttonSelector, count: results.length, results };
}
