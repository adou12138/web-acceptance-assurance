// P-02 控件遍历：枚举页面可交互元素，输出 role/name/disabled/tabindex/几何。
// 用途：清点死按钮、禁用态可点、无可访问名称、正 tabindex 打乱顺序。
// 用法：(${snippet})({ root: "body", includeHidden: false })
async (args = {}) => {
  const root = document.querySelector(args.root || "body") || document.body;
  const selector = [
    "a[href]", "button", "input", "select", "textarea", "summary",
    "[role=button]", "[role=link]", "[role=tab]", "[role=checkbox]",
    "[role=switch]", "[role=menuitem]", "[tabindex]",
  ].join(",");

  const explicitRole = (el) => {
    const attr = el.getAttribute("role");
    if (attr) return attr;
    const tag = el.tagName.toLowerCase();
    if (tag === "a") return "link";
    if (tag === "button") return "button";
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "input") {
      const type = (el.getAttribute("type") || "text").toLowerCase();
      if (["button", "submit", "reset"].includes(type)) return "button";
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      return "textbox";
    }
    return "generic";
  };

  const accessibleName = (el) => {
    const aria = el.getAttribute("aria-label");
    if (aria && aria.trim()) return aria.trim();
    const labelledby = el.getAttribute("aria-labelledby");
    if (labelledby) {
      const text = labelledby.split(/\s+/).map((id) => {
        const node = document.getElementById(id);
        return node ? node.textContent.trim() : "";
      }).filter(Boolean).join(" ");
      if (text) return text;
    }
    if (el.labels && el.labels.length) {
      const text = Array.from(el.labels).map((l) => l.textContent.trim()).filter(Boolean).join(" ");
      if (text) return text;
    }
    const text = (el.innerText || el.textContent || "").trim().replace(/\s+/g, " ");
    if (text) return text;
    const title = el.getAttribute("title");
    if (title && title.trim()) return title.trim();
    const alt = el.getAttribute("alt");
    if (alt && alt.trim()) return alt.trim();
    return "";
  };

  const nodes = Array.from(root.querySelectorAll(selector));
  const items = nodes.map((el, index) => {
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    const hidden = style.display === "none" || style.visibility === "hidden" ||
      rect.width === 0 || rect.height === 0;
    return {
      index,
      tag: el.tagName.toLowerCase(),
      id: el.id || null,
      role: explicitRole(el),
      name: accessibleName(el),
      name_empty: !accessibleName(el),
      text: (el.innerText || el.textContent || "").trim().slice(0, 80),
      disabled: Boolean(el.disabled) || el.getAttribute("aria-disabled") === "true",
      tabindex: el.getAttribute("tabindex"),
      href: el.getAttribute("href") || null,
      type: el.getAttribute("type") || null,
      hidden,
      rect: { x: Math.round(rect.x), y: Math.round(rect.y),
              w: Math.round(rect.width), h: Math.round(rect.height) },
      cursor: style.cursor,
    };
  }).filter((item) => args.includeHidden || !item.hidden);

  const positiveTabindex = items
    .filter((item) => item.tabindex !== null && Number(item.tabindex) > 0)
    .map((item) => ({ index: item.index, tabindex: Number(item.tabindex),
                      name: item.name, text: item.text }));
  const unnamed = items.filter((item) => item.name_empty &&
    ["button", "link", "checkbox", "radio"].includes(item.role));

  return {
    root: args.root || "body",
    total: items.length,
    items,
    summary: {
      unnamed_controls: unnamed.length,
      positive_tabindex: positiveTabindex,
      disabled: items.filter((item) => item.disabled).length,
    },
  };
}
