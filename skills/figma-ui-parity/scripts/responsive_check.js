(() => {
  const vw = document.documentElement.clientWidth;
  const issues = [];

  // 1) 横向溢出：页面出现水平滚动条
  const docEl = document.documentElement;
  if (docEl.scrollWidth > docEl.clientWidth + 1) {
    issues.push({
      type: 'horizontal_overflow',
      severity: 'high',
      detail: `文档横向溢出 ${docEl.scrollWidth} > ${docEl.clientWidth}`,
      element: 'document'
    });
  }

  const all = Array.from(document.querySelectorAll('body *'));

  // 直属文本节点判定：容器被子块撑开时由子块自行上报，父容器不越权认领
  const hasDirectText = (el) => Array.from(el.childNodes).some(
    n => n.nodeType === 3 && String(n.nodeValue || '').trim());

  // 溢出是否被祖先实际裁掉/滚走：LTR 下内容右边界超出最近非 visible 祖先的
  // client 区右界才算被裁。祖先虽有裁剪样式但溢出仍在其可见区内时返回
  // false——豁免只看几何事实，不看样式（样式豁免会漏掉真遮挡）。
  const overflowClippedByAncestor = (el) => {
    const contentRight = el.getBoundingClientRect().left + el.scrollWidth;
    let a = el.parentElement;
    while (a && a !== document.body) {
      if (getComputedStyle(a).overflowX !== 'visible') {
        const ar = a.getBoundingClientRect();
        return contentRight > ar.left + a.clientWidth + 1;
      }
      a = a.parentElement;
    }
    return false;
  };

  for (const el of all) {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    if (cs.position === 'fixed') continue; // 固定定位元素不参与溢出判定
    const rect = el.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) continue;

    // 2) 元素跑出视口右侧 / 左侧
    if (rect.right > vw + 1) {
      issues.push({
        type: 'overflow_right',
        severity: 'high',
        detail: `右边界 ${Math.round(rect.right)} 超出视口 ${vw}`,
        element: el.tagName.toLowerCase() + (el.id ? '#' + el.id : '.' + String(el.className).split(' ')[0])
      });
    }
    if (rect.left < -1) {
      issues.push({
        type: 'overflow_left',
        severity: 'medium',
        detail: `左边界 ${Math.round(rect.left)} 为负`,
        element: el.tagName.toLowerCase() + (el.id ? '#' + el.id : '.' + String(el.className).split(' ')[0])
      });
    }

    // 3) 内容被裁剪（文字截断）：有溢出但容器 hidden/ellipsis
    const clipped = el.scrollWidth > el.clientWidth + 1;
    if (clipped && (cs.overflowX === 'hidden' || cs.textOverflow === 'ellipsis')) {
      const txt = (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 40);
      issues.push({
        type: 'text_clipped',
        severity: 'medium',
        detail: `内容被裁剪 ${el.scrollWidth} > ${el.clientWidth}：${txt}`,
        element: el.tagName.toLowerCase() + (el.id ? '#' + el.id : '.' + String(el.className).split(' ')[0])
      });
    }

    // 3.5) 溢出可见：直属文本宽于盒子且未在本元素裁剪，溢出部分画出盒外，
    // 可能压住相邻内容。medium 待复核：单断点几何无法确认是否真遮挡，产出
    // 只记布局信号，不宣称遮挡；与 text_clipped 互斥（hidden/ellipsis 走 3)）。
    if (clipped && cs.overflowX === 'visible' && hasDirectText(el) && !overflowClippedByAncestor(el)) {
      const txt = (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 40);
      issues.push({
        type: 'text_overflow_visible',
        severity: 'medium',
        detail: `内容宽于盒子且未裁剪 ${el.scrollWidth} > ${el.clientWidth}：${txt}`,
        element: el.tagName.toLowerCase() + (el.id ? '#' + el.id : '.' + String(el.className).split(' ')[0])
      });
    }

    // 4) 触控目标过小（仅窄屏断点，vw <= 480 时检查）
    if (vw <= 480) {
      const interactive = el.matches('button, a, input, select, textarea, [role="button"], [onclick]');
      if (interactive && (rect.height < 44 || rect.width < 44)) {
        issues.push({
          type: 'touch_target_small',
          severity: 'medium',
          detail: `触控目标 ${Math.round(rect.width)}×${Math.round(rect.height)} 小于 44×44`,
          element: el.tagName.toLowerCase() + (el.id ? '#' + el.id : '.' + String(el.className).split(' ')[0])
        });
      }
    }
  }

  // 5) 相邻关键元素重叠（同层、面积相交超过 30%）
  const boxes = all
    .map(el => ({ el, r: el.getBoundingClientRect() }))
    .filter(o => o.r.width > 20 && o.r.height > 20)
    .slice(0, 300); // 控制计算量
  for (let i = 0; i < boxes.length; i++) {
    for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i], b = boxes[j];
      if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const ox = Math.max(0, Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left));
      const oy = Math.max(0, Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top));
      const area = ox * oy;
      const minArea = Math.min(a.r.width * a.r.height, b.r.width * b.r.height);
      if (minArea > 0 && area / minArea > 0.3) {
        issues.push({
          type: 'overlap',
          severity: 'medium',
          detail: `元素重叠 ${Math.round(area / minArea * 100)}%`,
          element: a.el.tagName.toLowerCase() + ' × ' + b.el.tagName.toLowerCase()
        });
      }
    }
  }

  // 输出按严重度排序后再截断：上限截断不得把 high 挤出报告（medium 大量
  // 出现时按 DOM 序截断会丢掉 high）。issueCount 始终为全量计数，truncated
  // 标记保留条数 < 总数，消费方可区分完整计数与展示条数。
  const ORDER = { high: 0, medium: 1, low: 2 };
  const sorted = issues.slice().sort((a, b) =>
    ((ORDER[a.severity] ?? 3) - (ORDER[b.severity] ?? 3)));
  return JSON.stringify({
    viewport: vw,
    issueCount: sorted.length,
    truncated: sorted.length > 50,
    issues: sorted.slice(0, 50)
  });
})()
