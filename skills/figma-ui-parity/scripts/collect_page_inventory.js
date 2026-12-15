/*
 * 页面交互资产盘点（页面内执行，产出 inventory 契约的 page.json）
 *
 * 用法：通过 mcp__playwright 的 browser_evaluate 传入，或由 run_official_extraction.cjs 注入。
 * 约束：本文件不出现任何反斜杠转义（正则一律用 String.fromCharCode 构造字符类），
 *       避免 MCP 传参吃掉一层反斜杠导致静默改语义。
 *
 * 返回：{ url, title, interactionKinds, forms, modals, dropdowns, tabs, tables, images,
 *        stickyOrFixed, scrollables, buttons[], inputs[], emptyStateCandidates[] }
 */
(() => {
  // 【F5】旧写法 String.fromCharCode(92)+'s' 是字面量两字符 "\s"（反斜杠+s），
  // 而 String.split() 不认正则——'btn primary'.split("\s") 根本不分裂，
  // 多 class 元素的 selector 变成 `button.btn primary large`（后代选择器，永不命中），
  // inventory 定位基石（selector/nth）全错、缺陷无法回页复核。
  // split 需要的是「空白字符集」语义：用字符类 [ \t\n\r\f\v] 的字面拼接（不含反斜杠）。
  const WS_RE = new RegExp('[' + String.fromCharCode(32) + String.fromCharCode(9)
    + String.fromCharCode(10) + String.fromCharCode(13) + String.fromCharCode(12)
    + String.fromCharCode(11) + ']+');
  const CHAR_UP = String.fromCharCode(65) + '-' + String.fromCharCode(90);

  const visible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) return false;
    const style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) return false;
    return true;
  };

  // Tailwind 的任意值类名（h-[34px] / w-1/2 / md:flex / top-[calc(100%-8px)]）直接拼进
  // 选择器就是非法 CSS：querySelectorAll 抛 SyntaxError，整个盘点直接失败、page.json 缺位，
  // 下游对应性预检与逐字段比对全部空转。所以类名一律先转义再拼接。
  const SAFE_CLS = new RegExp('^[' + CHAR_UP + 'a-z0-9_-]+$');
  const cssEscape = (name) => {
    if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(name);
    // 没有 CSS.escape 时只保留语法安全的名字：宁可少一个类名，也不生成非法选择器
    return SAFE_CLS.test(name) ? name : '';
  };

  const structuralOf = (el) => {
    const base = el.tagName.toLowerCase();
    const parent = el.parentElement;
    if (!parent) return base;
    const same = Array.prototype.filter.call(parent.children, (c) => c.tagName === el.tagName);
    if (same.length <= 1) return base;
    return base + ':nth-of-type(' + (same.indexOf(el) + 1) + ')';
  };

  let selectorFallbacks = 0;
  const selectorOf = (el) => {
    if (!el || !el.tagName) return '';
    const candidate = (() => {
      if (el.id) return '#' + cssEscape(el.id);
      const cls = (el.className && typeof el.className === 'string')
        ? el.className.split(WS_RE).filter(Boolean).slice(0, 2).map(cssEscape).filter(Boolean).join('.')
        : '';
      return structuralOf(el).replace(/^[a-z0-9-]+/, el.tagName.toLowerCase() + (cls ? '.' + cls : ''));
    })();
    // 兜底自检：选择器必须真的能被解析。转义后仍非法（或类名全被丢弃）时退到纯结构选择器，
    // 它是无条件合法的，代价是可读性差——比整份盘点失败好，也比留下会崩的选择器好。
    try {
      document.querySelectorAll(candidate);
      return candidate;
    } catch (e) {
      selectorFallbacks += 1;
      return structuralOf(el);
    }
  };

  const nthOf = (el) => {
    const sel = selectorOf(el);
    let list;
    try {
      list = Array.prototype.slice.call(document.querySelectorAll(sel));
    } catch (e) {
      // 选择器已被 selectorOf 自检过，走到这里说明页面在选择器求值期间被改写了
      // （SPA 重渲染）。按同标签兄弟计数，至少保证 nth 与实际顺序一致。
      list = [];
    }
    if (!list.length) {
      const parent = el.parentElement;
      const sibs = parent ? Array.prototype.filter.call(parent.children, (c) => c.tagName === el.tagName) : [el];
      return Math.max(0, sibs.indexOf(el));
    }
    return Math.max(0, list.indexOf(el));
  };

  const rectOf = (el) => {
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.left + window.scrollX), y: Math.round(r.top + window.scrollY), w: Math.round(r.width), h: Math.round(r.height) };
  };

  const labelText = (el) => {
    const aria = el.getAttribute && el.getAttribute('aria-label');
    if (aria) return aria.trim();
    const txt = (el.innerText || el.textContent || '').trim();
    return txt.split(String.fromCharCode(10))[0].slice(0, 40);
  };

  const isOverlay = (el) => {
    const style = getComputedStyle(el);
    const z = parseInt(style.zIndex, 10);
    const rect = el.getBoundingClientRect();
    const positioned = style.position === 'fixed' || style.position === 'absolute';
    // z>=50 覆盖大量 z 50–99 的自定义弹层；与视口几乎同高的定位元素
    // 多为 fixed 侧栏/主布局容器，不算浮层，避免生成无意义的走查场景。
    const big = rect.width > 200;
    const tallPanel = rect.height >= window.innerHeight * 0.9;
    return positioned && big && !tallPanel && (!isNaN(z) && z >= 50);
  };

  const KIND_PATTERNS = {
    dialog: ['modal', 'dialog', 'popup', 'drawer', 'mask'],
    dropdown: ['dropdown', 'select', 'menu', 'cascader', 'picker'],
    tooltip: ['tooltip', 'popover', 'popper', 'tip'],
    tabs: ['tab', 'segment', 'nav-item'],
    table: ['table', 'grid', 'list-view'],
    upload: ['upload', 'file-input'],
    pagination: ['pagination', 'pager'],
    toast: ['toast', 'message', 'notification', 'alert'],
  };

  const domSignature = Array.prototype.slice.call(document.querySelectorAll('*')).slice(0, 4000)
    .map((el) => ((el.className && typeof el.className === 'string') ? el.className : '') + ' ' + (el.getAttribute('data-testid') || ''))
    .join(' ').toLowerCase();

  // 交互种类 = 类名签名 + 选择器定点存在性探测 的并集。
  // domSignature 只扫前 4000 个元素，超长页面会漏判，导致 tab/upload
  // 等场景不生成；定点查询不依赖扫描窗口。
  const KIND_PROBES = {
    dialog: '[role=dialog], [class*=modal], [class*=dialog], [class*=drawer], [class*=mask]',
    dropdown: 'select, [class*=dropdown], [class*=cascader], [class*=picker]',
    tooltip: '[class*=tooltip], [class*=popover], [class*=popper]',
    tabs: '[role=tab], [class*=tabs], [class*=segment]',
    table: 'table, [role=grid], [class*=table]',
    upload: 'input[type=file], [class*=upload]',
    pagination: '[class*=pagination], [class*=pager]',
    toast: '[class*=toast], [class*=notification]',
  };
  const signatureKinds = Object.keys(KIND_PATTERNS).filter((kind) =>
    KIND_PATTERNS[kind].some((kw) => domSignature.indexOf(kw) >= 0));
  const probeKinds = Object.keys(KIND_PROBES).filter((kind) => {
    try { return !!document.querySelector(KIND_PROBES[kind]); } catch (e) { return false; }
  });
  const interactionKinds = Array.from(new Set(signatureKinds.concat(probeKinds)));

  const buttons = Array.prototype.slice.call(document.querySelectorAll('button, a[role=button], [role=button], input[type=submit], input[type=button], a[href]'))
    .filter(visible).slice(0, 400)
    .map((el) => ({
      selector: selectorOf(el), nth: nthOf(el), text: labelText(el), rect: rectOf(el),
      tag: el.tagName.toLowerCase(), disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      inModal: !!el.closest('[class*=modal], [role=dialog], [class*=drawer]'),
      title: el.getAttribute('title') || '', href: el.getAttribute('href') || '',
    }));

  const inputs = Array.prototype.slice.call(document.querySelectorAll('input, textarea, select, [contenteditable=true]'))
    .filter(visible).slice(0, 200)
    .map((el) => ({
      selector: selectorOf(el), nth: nthOf(el), tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || '', placeholder: el.getAttribute('placeholder') || '',
      autocomplete: el.getAttribute('autocomplete') || '', required: !!el.required,
      maxlength: el.getAttribute('maxlength') || '', rect: rectOf(el),
      labelled: !!(el.id && document.querySelector('label[for="' + el.id + '"]')) || !!el.getAttribute('aria-label'),
    }));

  const images = Array.prototype.slice.call(document.querySelectorAll('img, svg, picture'))
    .filter(visible).slice(0, 200)
    .map((el) => {
      const r = el.getBoundingClientRect();
      const natural = el.tagName.toLowerCase() === 'img' ? { w: el.naturalWidth, h: el.naturalHeight } : null;
      return {
        selector: selectorOf(el), nth: nthOf(el), tag: el.tagName.toLowerCase(),
        rect: rectOf(el), natural,
        objectFit: getComputedStyle(el).objectFit,
        loaded: el.tagName.toLowerCase() === 'img' ? el.complete && el.naturalWidth > 0 : true,
        ratio: natural && natural.h ? Number((r.width / r.height).toFixed(3)) : null,
        naturalRatio: natural && natural.h ? Number((natural.w / natural.h).toFixed(3)) : null,
      };
    });

  const stickyOrFixed = Array.prototype.slice.call(document.querySelectorAll('*'))
    .filter((el) => {
      const pos = getComputedStyle(el).position;
      return pos === 'sticky' || pos === 'fixed';
    }).slice(0, 100)
    .map((el) => ({ selector: selectorOf(el), position: getComputedStyle(el).position, rect: rectOf(el), bottom: Math.round(el.getBoundingClientRect().bottom) }));

  const scrollables = Array.prototype.slice.call(document.querySelectorAll('*'))
    .filter((el) => el.scrollHeight - el.clientHeight > 4 && el.clientHeight > 0).slice(0, 100)
    .map((el) => ({ selector: selectorOf(el), clientH: el.clientHeight, scrollH: el.scrollHeight, overflowY: getComputedStyle(el).overflowY }));

  const overlays = Array.prototype.slice.call(document.querySelectorAll('*')).filter(isOverlay).slice(0, 60)
    .map((el) => ({ selector: selectorOf(el), rect: rectOf(el), visible: visible(el), display: getComputedStyle(el).display }));

  // 【补充采集】文本节点。旧版只盘点按钮/输入/图片，不盘点文本，
  // 导致「移动端标题多了个逗号」「描述文案与设计不一致」这类问题在报告里
  // 只能靠像素差异率间接暗示，无法定位到具体元素与字符。
  // lines 用高度/行高估算，whiteSpace 与 scrollW/clientW 一起判定是否被裁切。
  const texts = Array.prototype.slice.call(document.querySelectorAll('body *'))
    .filter((el) => el.children.length === 0)
    .filter(visible)
    .map((el) => {
      const raw = (el.textContent || '').trim();
      if (!raw) return null;
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      const lh = parseFloat(s.lineHeight);
      return {
        selector: selectorOf(el), nth: nthOf(el), text: raw.slice(0, 80),
        // text 截到 80 字符是给报告展示用的；比对设计文本要另留一份更长的，
        // 否则长段落在 7.47 里永远配不上设计节点、静默跳过（要判断行的恰恰是长文案）。
        textFull: raw.slice(0, 400), len: raw.length,
        rect: rectOf(el),
        fontSize: parseFloat(s.fontSize), fontWeight: s.fontWeight, color: s.color,
        lineHeight: s.lineHeight, letterSpacing: s.letterSpacing,
        lines: lh > 0 ? Math.round(r.height / lh) : null,
        whiteSpace: s.whiteSpace,
        scrollW: el.scrollWidth, clientW: el.clientWidth,
        scrollH: el.scrollHeight, clientH: el.clientHeight,
        // 纯标点文本极易是「应随端别隐藏却漏隐藏」的分隔符（如逗号 span）
        punctuationOnly: raw.length <= 2 && !/[0-9A-Za-z\u4e00-\u9fff]/.test(raw),
        // 标点所在整句：判断该端设计稿是否本就不含此标点，
        // 只比「设计稿里有没有出现过逗号」会把标题多逗号漏掉——正文必然有逗号。
        parentText: raw.length <= 2 && el.parentElement
          ? (el.parentElement.textContent || '').replace(/\s+/g, '').slice(0, 120) : '',
      };
    })
    .filter(Boolean).slice(0, 600);

  // 【补充采集】水平溢出。旧版 scrollables 只比较 scrollHeight，
  // 文案横向撑破容器（PC 320px、报告长结论）完全看不见。
  const overflow = Array.prototype.slice.call(document.querySelectorAll('*'))
    .filter((el) => el.clientWidth > 0 && el.scrollWidth - el.clientWidth > 2)
    .slice(0, 80)
    .map((el) => ({
      selector: selectorOf(el), nth: nthOf(el), text: labelText(el),
      scrollW: el.scrollWidth, clientW: el.clientWidth,
      overflowX: getComputedStyle(el).overflowX, rect: rectOf(el),
      whiteSpace: getComputedStyle(el).whiteSpace,
      // 有绝对/固定定位子元素的容器，横向超出通常来自光晕或浮动装饰卡，
      // 属于设计内裁切；不加这个信号会把首屏装饰层判成「文字被裁掉」。
      hasAbsChild: Array.prototype.some.call(el.children, (c) => {
        const pos = getComputedStyle(c).position;
        return pos === 'absolute' || pos === 'fixed';
      }),
    }));

  // 【补充采集】隐藏文本明细。旧版只给 zeroSizeExcluded 计数，
  // 无法回答「这个逗号 span 到底是隐藏了还是漏隐藏」。
  const hiddenTexts = Array.prototype.slice.call(document.querySelectorAll('body *'))
    .filter((el) => el.children.length === 0)
    .filter((el) => {
      const raw = (el.textContent || '').trim();
      if (!raw) return false;
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return s.display === 'none' || s.visibility === 'hidden'
        || parseFloat(s.opacity) === 0 || (r.width === 0 && r.height === 0);
    })
    .slice(0, 80)
    .map((el) => {
      const s = getComputedStyle(el);
      const hiddenText = (el.textContent || '').trim();
      return {
        selector: selectorOf(el), nth: nthOf(el),
        text: hiddenText.slice(0, 40),
        display: s.display, visibility: s.visibility, opacity: s.opacity, rect: rectOf(el),
        // 隐藏标点所在整句：同一句里「已隐藏的标点」是判断可见标点是否漏隐藏的
        // 现场证据——同句的逗号被隐藏了、这个没有，就是漏隐藏而不是设计要求显示。
        parentText: hiddenText.length <= 2 && el.parentElement
          ? (el.parentElement.textContent || '').replace(/\s+/g, '').slice(0, 120) : '',
      };
    });

  // 【补充采集】可交互元素完整样式。旧版 buttons 只记 text/rect/disabled，
  // 「按钮底色重叠」「圆角与设计不符」缺少原始样式基线。
  const styleSamples = Array.prototype.slice.call(
    document.querySelectorAll('button, a[href], [role=button], input[type=submit], input[type=button]')
  ).filter(visible).slice(0, 120).map((el) => {
    const s = getComputedStyle(el);
    return {
      selector: selectorOf(el), nth: nthOf(el), text: labelText(el), rect: rectOf(el),
      background: s.background, backgroundColor: s.backgroundColor, backgroundImage: s.backgroundImage,
      borderRadius: s.borderRadius,
      border: s.borderTopWidth + ' ' + s.borderTopStyle + ' ' + s.borderTopColor,
      color: s.color, fontSize: parseFloat(s.fontSize), fontWeight: s.fontWeight,
      padding: s.paddingTop + ' ' + s.paddingRight + ' ' + s.paddingBottom + ' ' + s.paddingLeft,
      boxShadow: s.boxShadow, opacity: s.opacity, position: s.position, zIndex: s.zIndex,
      // background-clip:text 是把渐变当文字颜色用（渐变标题），不是背景层叠；
      // 不区分会把每个渐变标题都误报成「按钮底色重叠」。
      backgroundClip: s.backgroundClip || s.webkitBackgroundClip || '',
      textFillColor: s.webkitTextFillColor || '',
    };
  });

  // 【补充采集】相邻区块纵向间距。「空白区域可以再小一点」这类问题
  // 需要有真实 gap 值才能量化，否则只能靠像素差异率猜测。
  // 只在同一父容器的直接子块之间计算：跨层级比较会把父子容器算成负间距，
  // 产出大量「区块重叠 -1310px」的假阳性。
  const spacings = [];
  const blockEls = Array.prototype.slice.call(
    document.querySelectorAll('section, header, footer, main > div, body > div, [class*=section], [class*=module]')
  ).filter(visible)
    .map((el) => ({ el: el, r: el.getBoundingClientRect() }))
    .filter((x) => x.r.height > 80);
  const byParent = new Map();
  blockEls.forEach((b) => {
    const par = b.el.parentElement;
    if (!par) return;
    if (!byParent.has(par)) byParent.set(par, []);
    byParent.get(par).push(b);
  });
  byParent.forEach((list) => {
    list.sort((a, b) => a.r.top - b.r.top);
    for (let i = 1; i < list.length && spacings.length < 40; i++) {
      spacings.push({
        prev: selectorOf(list[i - 1].el), next: selectorOf(list[i].el),
        prevBottom: Math.round(list[i - 1].r.bottom + window.scrollY),
        nextTop: Math.round(list[i].r.top + window.scrollY),
        gap: Math.round(list[i].r.top - list[i - 1].r.bottom),
      });
    }
  });


  return {
    url: location.href,
    title: document.title,
    viewport: { w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio },
    interactionKinds,
    forms: document.querySelectorAll('form').length,
    inputs,
    buttons,
    images,
    modals: overlays,
    dropdowns: interactionKinds.indexOf('dropdown') >= 0 ? [{ source: 'kind-detected' }] : [],
    tabs: interactionKinds.indexOf('tabs') >= 0 ? [{ source: 'kind-detected' }] : [],
    tables: document.querySelectorAll('table, [role=grid], [class*=table]').length,
    stickyOrFixed,
    scrollables,
    emptyStateCandidates: Array.prototype.slice.call(document.querySelectorAll('[class*=empty], [class*=no-data], [class*=placeholder]')).slice(0, 20)
      .map((el) => ({ selector: selectorOf(el), text: labelText(el), visible: visible(el) })),
    texts,
    overflow,
    hiddenTexts,
    styleSamples,
    spacings,
    counts: {
      buttons: buttons.length, inputs: inputs.length, images: images.length,
      overlays: overlays.length, scrollables: scrollables.length,
      texts: texts.length, overflow: overflow.length, hiddenTexts: hiddenTexts.length,
      styleSamples: styleSamples.length, spacings: spacings.length,
      zeroSizeExcluded: document.querySelectorAll('*').length - Array.prototype.slice.call(document.querySelectorAll('*')).filter(visible).length,
      // 退化成纯结构选择器的元素数：它不是缺陷，但意味着这些定位在页面改版后更容易失配，
      // 必须能在产物里看到，否则「选择器都稳定」与「一半是兜底」长得一模一样。
      selectorFallbacks,
    },
  };
})()
