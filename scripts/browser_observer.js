(function () {
  'use strict';

  const isRecord = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const nonnegative = value => finite(value) && value >= 0;
  const booleanFields = ['visible', 'interactive', 'hasAccessibleName', 'complete', 'hasImageSource',
    'textClipped', 'textClippedViaDescendant', 'ellipsis', 'intentionallyHidden', 'disabled', 'readOnly',
    'required', 'invalid', 'inViewport', 'occluded'];
  const FIXTURE_STRONG = ['受控', '夹具', '预埋', '非生产', '非用户生产', 'sandbox', 'fixture', 'not production', 'non-production'];
  const FIXTURE_WEAK = ['样例', '示例', '演示', '测试站', '自测', 'demo', 'sample', 'test page'];

  const ATTACK_SURFACE_VERSION = '1.0';
  const ATTACK_SURFACE_LIMITS = { constraints: 600, ids: 300, controls: 1000, list_params: 200, status_words: 100, edges: 800, apis: 200 };
  const STATUS_WORDS = ['草稿', '待审核', '待审', '审核中', '已驳回', '已发布', '已下线', '已归档', '已删除',
    '处理中', '进行中', '已暂停', '已完成', '失败', '待支付', '已支付', '已退款'];
  const LIST_PARAM_KINDS = ['filter', 'sort', 'page', 'pageSize', 'search'];
  const RESOURCE_ATTRS = ['data-id', 'data-key', 'data-uid'];

  function safeAttr(element, name) {
    try { return element && typeof element.getAttribute === 'function' ? element.getAttribute(name) : null; } catch (_) { return null; }
  }

  function hasAttr(element, name) {
    try { return Boolean(element && typeof element.hasAttribute === 'function' && element.hasAttribute(name)); } catch (_) { return false; }
  }

  let captureLimits = null;

  function newCapture() {
    return { text: {}, list: {}, slices: {}, pending: [], dropped: 0 };
  }

  function noteKept(kind, kept, total) {
    if (!captureLimits || !Number.isFinite(total) || total <= kept) return;
    const key = kind + ':' + kept;
    captureLimits.slices[key] = (captureLimits.slices[key] || 0) + (total - kept);
  }

  function cleanText(value, limit) {
    if (value === null || value === undefined) return '';
    const text = String(value).replace(/\s+/g, ' ').trim();
    if (text.length <= limit) return text;
    if (captureLimits) captureLimits.text[limit] = (captureLimits.text[limit] || 0) + 1;
    return text.slice(0, limit);
  }

  function recordList(value, limit) {
    if (!Array.isArray(value)) return [];
    if (value.length > limit && captureLimits) {
      captureLimits.list[limit] = (captureLimits.list[limit] || 0) + 1;
      captureLimits.dropped += value.length - limit;
    }
    return value.slice(0, limit).filter(isRecord);
  }

  function captureSummary(scan) {
    const cap = captureLimits || newCapture();
    const items = [];
    const add = (kind, limit, occurrences, extra) => {
      if (occurrences > 0) items.push({ kind, limit, occurrences, ...(extra || {}) });
    };
    for (const limit of Object.keys(cap.text)) add('text', Number(limit), cap.text[limit], { reason: 'text_limit' });
    for (const limit of Object.keys(cap.list)) add('list', Number(limit), cap.list[limit], { reason: 'list_limit' });
    for (const key of Object.keys(cap.slices).sort()) {
      const [kind, kept] = key.split(':');
      add(kind, Number(kept), 1, { dropped_items: cap.slices[key], reason: 'quantity_limit' });
    }
    const pendingRegions = Array.from(new Set(cap.pending || []));
    if (pendingRegions.length) {
      items.push({ kind: 'pending_region', limit: null, occurrences: pendingRegions.length,
        regions: pendingRegions, reason: 'loading_in_progress' });
    }
    const coverage = scan
      ? { totalNodes: scan.totalNodes, scannedNodes: scan.scannedNodes, truncated: scan.truncated }
      : { totalNodes: null, scannedNodes: null, truncated: false };
    const truncated = coverage.truncated === true || items.length > 0;
    const reasons = [];
    if (coverage.truncated === true) reasons.push('节点扫描超出上限');
    if (items.some(item => item.kind !== 'pending_region')) reasons.push('文本/列表/选项被数量上限截断');
    if (pendingRegions.length) reasons.push('存在加载中区域（' + pendingRegions.join('、') + '），未加载不等于不存在');
    return {
      truncated,
      requires_expansion: truncated,
      coverage,
      observed_scope: coverage.truncated ? ('扫描节点 ' + coverage.scannedNodes + '/' + coverage.totalNodes) : null,
      unobserved_scope: coverage.truncated
        ? ('未扫描节点 ' + (coverage.totalNodes - coverage.scannedNodes)
           + (items.length ? '；另有文本/列表/选项被上限截断' : ''))
        : (pendingRegions.length ? ('加载中区域：' + pendingRegions.join('、'))
          : (items.length ? '部分文本/列表被上限截断' : null)),
      reason: truncated ? ('页面源头采集未完整：' + reasons.join('；') + '；未观察与未完整观察部分不得当作不存在') : null,
      items,
      source_ref: 'browser_observer.js 采集结果；原始页面需重新 collect 或从原始证据回查'
    };
  }

  function classifyParam(name) {
    const lower = String(name).toLowerCase();
    if (/^(page|page_no|pageno|p|offset|start)$/.test(lower)) return 'page';
    if (/^(page_size|pagesize|size|limit|per_page|perpage|pagecount)$/.test(lower)) return 'pageSize';
    if (/^(sort|sort_by|sortby|order|order_by|orderby|direction)$/.test(lower)) return 'sort';
    if (/^(q|kw|keyword|keywords|search|query|term)$/.test(lower)) return 'search';
    return 'filter';
  }

  function resourceIdFrom(pathname) {
    const segments = String(pathname || '').split('/');
    for (let index = 0; index < segments.length; index += 1) {
      const value = segments[index];
      if (!value) continue;
      if (/^\d{2,}$/.test(value) || /^[0-9a-f]{8,}$/i.test(value) || /^[A-Za-z]{1,6}[-_]?\d{2,}$/.test(value)) {
        const template = segments.slice();
        template[index] = '{id}';
        return { idParam: 'path[' + index + ']', idValue: value, template: template.join('/') || '/' };
      }
    }
    return null;
  }

  function emptyAttackSurface(note) {
    return {
      schemaVersion: ATTACK_SURFACE_VERSION,
      status: 'not-collected',
      constraints: [],
      ids: [],
      controls: [],
      list_params: [],
      status_words: [],
      links: { edges: [], shared_apis: [] },
      storage: { local: [], session: [] },
      note: note || '未采集攻击面：需要在浏览器内运行 collect()，或向 evaluateFacts 传入 attackSurface'
    };
  }

  function normalizeAttackSurface(raw) {
    if (raw === undefined || raw === null) return emptyAttackSurface();
    if (!isRecord(raw)) throw new TypeError('attackSurface必须是对象');
    const result = emptyAttackSurface('');
    result.note = '';
    result.status = raw.status === 'incomplete' ? 'incomplete' : 'collected';
    result.constraints = recordList(raw.constraints, ATTACK_SURFACE_LIMITS.constraints).map(item => ({
      selector: cleanText(item.selector, 200),
      tag: cleanText(item.tag, 20),
      type: cleanText(item.type, 30),
      required: item.required === true,
      min: cleanText(item.min, 40) || null,
      max: cleanText(item.max, 40) || null,
      minlength: cleanText(item.minlength, 10) || null,
      maxlength: cleanText(item.maxlength, 10) || null,
      pattern: cleanText(item.pattern, 200) || null,
      step: cleanText(item.step, 20) || null,
      accept: cleanText(item.accept, 120) || null,
      multiple: item.multiple === true
    }));
    result.ids = recordList(raw.ids, ATTACK_SURFACE_LIMITS.ids).map(item => ({
      kind: ['link', 'request', 'attribute'].includes(item.kind) ? item.kind : 'link',
      selector: cleanText(item.selector, 200),
      template: cleanText(item.template, 300),
      idParam: cleanText(item.idParam, 80) || null,
      idValue: cleanText(item.idValue, 80) || null
    })).filter(item => item.template || item.idValue);
    result.controls = recordList(raw.controls, ATTACK_SURFACE_LIMITS.controls).map(item => ({
      selector: cleanText(item.selector, 200),
      tag: cleanText(item.tag, 20),
      role: cleanText(item.role, 40) || null,
      name: item.hasAccessibleName === false ? '' : cleanText(item.name, 120),
      kind: cleanText(item.kind, 40) || null,
      disabled: item.disabled === true,
      tabindex: Number.isInteger(item.tabindex) ? item.tabindex : null
    })).filter(item => item.selector);
    result.list_params = recordList(raw.list_params, ATTACK_SURFACE_LIMITS.list_params).map(item => ({
      name: cleanText(item.name, 80),
      kind: LIST_PARAM_KINDS.includes(item.kind) ? item.kind : 'filter',
      value: item.value === null || item.value === undefined ? null : cleanText(item.value, 120),
      // select 的值域是页面自己声明的组合轴：归一化时保留，不得静默丢弃。
      options: Array.isArray(item.options)
        ? (() => {
            const unique = Array.from(new Set(item.options.map(v => cleanText(v, 120)).filter(Boolean)));
            noteKept('list_options', 24, unique.length);
            return unique.slice(0, 24);
          })()
        : [],
      selector: cleanText(item.selector, 200) || null
    })).filter(item => item.name);
    // 存储签名（v1.62 增量5）：只采集 key 名与值长度，不存原值、不点击、不写。
    // 页面状态指纹需要这部分区分"两个 URL 相同的状态"；不可读（跨域/隐私模式）时留空。
    const storage = isRecord(raw.storage) ? raw.storage : {};
    const normalizeStorage = (list) => recordList(list, ATTACK_SURFACE_LIMITS.controls)
      .map(item => ({key: cleanText(item.key, 120),
                     length: Number.isInteger(item.length) ? item.length : 0}))
      .filter(item => item.key);
    result.storage = {local: normalizeStorage(storage.local),
                      session: normalizeStorage(storage.session)};
    const seenWords = new Set();
    result.status_words = recordList(raw.status_words, ATTACK_SURFACE_LIMITS.status_words).map(item => ({
      word: cleanText(item.word, 60),
      selector: cleanText(item.selector, 200) || null
    })).filter(item => item.word && !seenWords.has(item.word) && seenWords.add(item.word));
    const links = isRecord(raw.links) ? raw.links : {};
    result.links = {
      edges: recordList(links.edges, ATTACK_SURFACE_LIMITS.edges).map(item => ({
        from: cleanText(item.from, 300),
        to: cleanText(item.to, 300),
        kind: cleanText(item.kind, 40) || 'nav'
      })).filter(item => item.from || item.to),
      shared_apis: recordList(links.shared_apis, ATTACK_SURFACE_LIMITS.apis).map(item => {
        const allPages = (Array.isArray(item.pages) ? item.pages : []).map(page => cleanText(page, 300)).filter(Boolean);
        noteKept('list_pages', 50, allPages.length);
        return { path: cleanText(item.path, 300), pages: allPages.slice(0, 50) };
      }).filter(item => item.path)
    };
    return result;
  }


  function validateOptions(options) {
    if (!isRecord(options)) throw new TypeError('options必须是对象');
    if (options.collectPerformance !== undefined && typeof options.collectPerformance !== 'boolean') {
      throw new TypeError('collectPerformance必须是布尔值');
    }
    if (options.maxElements !== undefined && (!Number.isInteger(options.maxElements) || options.maxElements < 1 || options.maxElements > 20000)) {
      throw new TypeError('maxElements必须为1到20000之间的整数');
    }
    if (options.expectedOrigin !== undefined) {
      if (typeof options.expectedOrigin !== 'string') throw new TypeError('expectedOrigin必须是完整origin');
      let parsed;
      try { parsed = new URL(options.expectedOrigin); } catch (_) { throw new TypeError('expectedOrigin必须是完整origin'); }
      if (!['http:', 'https:'].includes(parsed.protocol) || parsed.origin !== options.expectedOrigin) {
        throw new TypeError('expectedOrigin必须是无路径、查询、凭据的HTTP(S) origin');
      }
    }
    return options;
  }

  function parsePageUrl(value) {
    if (typeof value !== 'string') throw new TypeError('url必须是绝对URL字符串');
    let url;
    try { url = new URL(value); } catch (_) { throw new TypeError('url必须是绝对URL字符串'); }
    const origin = url.origin;
    url.username = '';
    url.password = '';
    url.search = '';
    url.hash = '';
    return { url: ['http:', 'https:', 'file:', 'about:'].includes(url.protocol) ? url.href : url.protocol, origin };
  }

  function keywordHits(text, keywords, hits) {
    if (typeof text !== 'string' || !text) return;
    const lower = text.toLowerCase();
    for (const keyword of keywords) {
      const key = keyword.toLowerCase();
      if (lower.includes(key) && !hits.includes(keyword)) hits.push(keyword);
    }
  }

  function fixtureVisibleText(doc, limit) {
    if (!doc || !doc.body) return '';
    try {
      if (typeof doc.createTreeWalker === 'function') {
        const walker = doc.createTreeWalker(doc.body, 4, null);
        let text = '';
        let visited = 0;
        let node = walker.nextNode();
        while (node !== null && text.length < limit && visited < 2000) {
          visited += 1;
          const parent = node.parentNode;
          const tag = parent && typeof parent.localName === 'string' ? parent.localName : '';
          if (!['script', 'style', 'noscript', 'template'].includes(tag)) text += node.nodeValue || '';
          node = walker.nextNode();
        }
        return text.slice(0, limit);
      }
    } catch (_) {
      // 遍历受限时退化到整体文本，仍只截取前缀且不输出原文
    }
    return String(doc.body.textContent || '').slice(0, limit);
  }

  function fixtureDeclaration(doc, title) {
    const declaredBy = [];
    const keywords = [];
    try {
      const root = doc.documentElement;
      if (root && typeof root.getAttribute === 'function' &&
          String(root.getAttribute('data-acceptance-fixture') || '').trim().toLowerCase() === 'true') declaredBy.push('attribute');
      const metas = typeof doc.getElementsByTagName === 'function' ? doc.getElementsByTagName('meta') : [];
      for (let index = 0; index < (metas ? metas.length : 0); index += 1) {
        const node = metas[index];
        if (!node || node.localName !== 'meta') continue;
        if (String(node.getAttribute('name') || '').trim().toLowerCase() !== 'acceptance-fixture') continue;
        if (String(node.getAttribute('content') || '').trim().toLowerCase() !== 'true') continue;
        if (!declaredBy.includes('meta')) declaredBy.push('meta');
        break;
      }
    } catch (_) {
      // 属性或meta读取受阻时按未声明处理，不额外访问网络或跨源内容
    }
    const bodyText = fixtureVisibleText(doc, 3000);
    const titleStrong = [];
    const bodyStrong = [];
    keywordHits(typeof title === 'string' ? title : '', FIXTURE_STRONG, titleStrong);
    keywordHits(bodyText, FIXTURE_STRONG, bodyStrong);
    if (titleStrong.length && !declaredBy.includes('title')) declaredBy.push('title');
    if (bodyStrong.length && !declaredBy.includes('body')) declaredBy.push('body');
    for (const keyword of titleStrong.concat(bodyStrong)) if (!keywords.includes(keyword)) keywords.push(keyword);
    const weak = [];
    keywordHits(typeof title === 'string' ? title : '', FIXTURE_WEAK, weak);
    keywordHits(bodyText, FIXTURE_WEAK, weak);
    for (const keyword of weak) if (!keywords.includes(keyword)) keywords.push(keyword);
    return { declared: declaredBy.length > 0, declaredBy, keywords };
  }

  function elementMetadata(element, index) {
    if (!isRecord(element) || typeof element.tag !== 'string' || !/^[a-z][a-z0-9-]*$/.test(element.tag)) {
      throw new TypeError('elements中的节点必须提供小写tag');
    }
    const result = { index, tag: element.tag };
    for (const key of booleanFields) {
      if (element[key] !== undefined) {
        if (typeof element[key] !== 'boolean') throw new TypeError(key + '必须是布尔值');
        result[key] = element[key];
      }
    }
    if (element.naturalWidth !== undefined) {
      if (!nonnegative(element.naturalWidth)) throw new TypeError('naturalWidth必须是非负数');
      result.naturalWidth = element.naturalWidth;
    }
    if (element.hrefKind !== undefined) {
      if (!['missing', 'placeholder', 'javascript', 'fragment', 'navigation', 'other'].includes(element.hrefKind)) {
        throw new TypeError('hrefKind无效');
      }
      result.hrefKind = element.hrefKind;
    }
    if (element.occluderTag !== undefined) {
      if (typeof element.occluderTag !== 'string' || !/^[a-z][a-z0-9-]*$/.test(element.occluderTag)) {
        throw new TypeError('occluderTag必须为小写tag');
      }
      result.occluderTag = element.occluderTag;
    }
    if (element.aspectDeviation !== undefined) {
      if (!nonnegative(element.aspectDeviation)) throw new TypeError('aspectDeviation必须是非负数');
      result.aspectDeviation = element.aspectDeviation;
    }
    if (typeof element.type === 'string' && /^[a-z-]{1,30}$/.test(element.type)) result.type = element.type;
    if (isRecord(element.rect)) {
      const rect = {};
      for (const key of ['left', 'top', 'right', 'bottom', 'width', 'height']) {
        if (finite(element.rect[key])) rect[key] = element.rect[key];
      }
      result.rect = rect;
    }
    return result;
  }

  function performanceSummary(raw, requested) {
    const result = {
      status: requested ? 'unavailable' : 'not-requested',
      source: requested && isRecord(raw) && raw.source === 'Performance API' ? 'Performance API' : null,
      navigation: null,
      resources: null,
      paint: null,
      contentful: null,
      coverage: {
        navigation: requested ? 'missing' : 'not-requested',
        resources: requested ? 'missing' : 'not-requested',
        loading: requested ? 'missing' : 'not-requested',
        contentful: requested ? 'missing' : 'not-requested',
        interaction: 'not-collected',
        layout: 'not-collected'
      },
      notCollected: ['cls', 'inp', 'longtask'],
      inp: { status: 'not-collected', value: null, reason: '未采集真实交互及Event Timing样本，不能判定INP' },
      missing: [],
      limitations: ['仅当前文档已有的Performance API缓冲记录；不是完整性能验收',
        '交互(INP)、布局(CLS)与长任务不在只读采集范围，未采即为未知而不是0或达标',
        '资源缓存、跨源Timing-Allow-Origin与缓冲区限制会使耗时或transferSize缺失；0字节不能推断免费或快速',
        'LCP/FCP取自采集时已有的缓冲快照，后续内容变化可能改变结论']
    };
    if (!requested) return result;
    if (isRecord(raw) && isRecord(raw.navigation)) {
      result.navigation = {};
      for (const key of ['duration', 'domContentLoadedEventEnd', 'loadEventEnd', 'responseStart']) {
        const value = raw.navigation[key];
        result.navigation[key] = finite(value) && value > 0 ? value : null;
        if (result.navigation[key] === null) result.missing.push('navigation.' + key);
      }
      result.coverage.navigation = result.missing.some(key => key.startsWith('navigation.')) ? 'partial' : 'available';
    } else result.missing.push('navigation');
    if (isRecord(raw) && isRecord(raw.resources) && Number.isInteger(raw.resources.count) && raw.resources.count >= 0) {
      result.resources = { count: raw.resources.count };
      for (const key of ['durationTotal', 'transferSizeTotal', 'transferSizeKnownCount']) {
        const value = raw.resources[key];
        result.resources[key] = nonnegative(value) ? value : null;
        if (result.resources[key] === null) result.missing.push('resources.' + key);
      }
      result.coverage.resources = result.missing.some(key => key.startsWith('resources.')) ? 'partial' : 'available';
    } else result.missing.push('resources');
    const fcp = isRecord(raw) && isRecord(raw.paint) ? raw.paint.fcp : undefined;
    if (finite(fcp) && fcp > 0) {
      result.paint = { fcp };
      result.coverage.loading = 'available';
    } else result.missing.push('paint');
    const lcp = isRecord(raw) && isRecord(raw.contentful) ? raw.contentful.lcp : undefined;
    if (finite(lcp) && lcp > 0) {
      result.contentful = { lcp };
      if (nonnegative(raw.contentful.size)) result.contentful.size = raw.contentful.size;
      result.coverage.contentful = 'available';
    } else result.missing.push('contentful');
    const families = Object.values(result.coverage);
    const measured = families.some(value => value === 'available' || value === 'partial');
    result.status = measured ? 'partial' : 'unavailable';
    return result;
  }

  function evaluateFacts(facts, options = {}) {
    validateOptions(options);
    if (!isRecord(facts)) throw new TypeError('facts必须是对象');
    const parsed = parsePageUrl(facts.url);
    if (typeof facts.title !== 'string' || typeof facts.hasBody !== 'boolean' || typeof facts.hasBodyContent !== 'boolean') {
      throw new TypeError('title必须是字符串，hasBody和hasBodyContent必须是布尔值');
    }
    if (!isRecord(facts.viewport) || !nonnegative(facts.viewport.width) || !nonnegative(facts.viewport.height) ||
        !Number.isInteger(facts.renderedNodeCount) || facts.renderedNodeCount < 0 || !Array.isArray(facts.elements)) {
      throw new TypeError('viewport、renderedNodeCount或elements无效');
    }
    if (facts.documentWidth !== undefined && !nonnegative(facts.documentWidth)) throw new TypeError('documentWidth必须为非负数');
    if (facts.viewportMeta !== undefined && (!isRecord(facts.viewportMeta) ||
        typeof facts.viewportMeta.present !== 'boolean' || typeof facts.viewportMeta.deviceWidth !== 'boolean')) {
      throw new TypeError('viewportMeta必须包含布尔present与deviceWidth');
    }
    if (facts.extents !== undefined && (!isRecord(facts.extents) || !finite(facts.extents.left) || !finite(facts.extents.right))) {
      throw new TypeError('extents必须包含有限的left和right');
    }
    if (facts.fixture !== undefined) {
      if (!isRecord(facts.fixture) || typeof facts.fixture.declared !== 'boolean' ||
          !Array.isArray(facts.fixture.declaredBy) || !Array.isArray(facts.fixture.keywords) ||
          !facts.fixture.declaredBy.every(item => typeof item === 'string') ||
          !facts.fixture.keywords.every(item => typeof item === 'string')) {
        throw new TypeError('fixture必须包含布尔declared与字符串数组declaredBy、keywords');
      }
    }
    const ownCapture = captureLimits === null;
    if (ownCapture) captureLimits = newCapture();
    try {
      return evaluateFactsCore(facts, options, parsed);
    } finally {
      if (ownCapture) captureLimits = null;
    }
  }

  function evaluateFactsCore(facts, options, parsed) {
    const elements = facts.elements.map(elementMetadata);
    const attackSurface = normalizeAttackSurface(facts.attackSurface);
    const scan = facts.scan;
    if (scan !== undefined && (!isRecord(scan) || !Number.isInteger(scan.totalNodes) || scan.totalNodes < 0 ||
        !Number.isInteger(scan.scannedNodes) || scan.scannedNodes < 0 || scan.scannedNodes > scan.totalNodes || typeof scan.truncated !== 'boolean')) {
      throw new TypeError('scan必须提供有效的节点计数与布尔truncated');
    }
    const result = {
      schemaVersion: '1.0',
      status: scan && scan.truncated ? 'incomplete' : 'observed',
      target: { expectedOrigin: options.expectedOrigin || null, observedOrigin: parsed.origin,
        matches: options.expectedOrigin === undefined ? null : parsed.origin === options.expectedOrigin },
      page: { url: parsed.url, title: facts.title, viewport: { width: facts.viewport.width, height: facts.viewport.height },
        hasBody: facts.hasBody, hasBodyContent: facts.hasBodyContent, renderedNodeCount: facts.renderedNodeCount,
        viewportMeta: facts.viewportMeta ? { present: facts.viewportMeta.present, deviceWidth: facts.viewportMeta.deviceWidth } : null,
        fixture: facts.fixture ? { declared: facts.fixture.declared, declaredBy: [...facts.fixture.declaredBy],
          keywords: [...facts.fixture.keywords] } : { declared: false, declaredBy: [], keywords: [] } },
      coverage: scan ? { totalNodes: scan.totalNodes, scannedNodes: scan.scannedNodes, truncated: scan.truncated } :
        { totalNodes: null, scannedNodes: null, truncated: false },
      observation_limits: null,
      attackSurface,
      candidates: elements.filter(element => element.interactive === true || ['a', 'button', 'form', 'input', 'select', 'textarea'].includes(element.tag)),
      focusedInput: facts.focusedInput ? elementMetadata(facts.focusedInput, -1) : null,
      findings: [],
      confirmedBugs: [],
      performance: performanceSummary(facts.performance, options.collectPerformance === true),
      limitations: ['DOM启发式候选均需人工复核，不能据此宣称完整UX或WCAG合规或验收通过',
        '故意隐藏、正常文本省略、布局与滚动容器可能产生误报；遮挡只抽样控件中心点，图片比例只覆盖object-fit为fill的可见图片',
        '未读取完整无障碍树、跨源iframe、Shadow DOM，也不测量布局位移、动画过程与富媒体遮挡',
        'viewport元信息只按文档声明判断，不代表真机缩放后的实际观感；桌面视口下影响需移动模拟复核',
        '不读取表单value；正文、名称与href仅在页面内判断布尔或分类，不输出原文；页面title与去除凭据/query/hash后的URL路径仍可能含敏感信息',
        '攻击面清单来自当前文档的DOM/URL/Performance记录，跨源iframe、Shadow DOM与未发起的请求不可见；资源ID只用于"换ID越权"候选，不代表已经越权',
        'renderedNodeCount为本次扫描内具有可见布局框的元素数；可见不保证未被其他元素遮挡']
    };
    result.observation_limits = captureSummary(scan);
    if (result.page.fixture.declared) {
      result.limitations.push('页面自述为受控样例、夹具或非生产环境（命中位置：' + result.page.fixture.declaredBy.join('、') +
        '），页面内异常可能是预埋项，不得直接作为产品缺陷上报或计入缺陷率，需先确认该页用途');
    }
    if (result.target.matches === false) {
      result.status = 'blocked';
      result.findings.push({ code: 'wrong-target', classification: 'blocked', needsReview: true,
        evidence: { expectedOrigin: options.expectedOrigin, observedOrigin: parsed.origin } });
      result.candidates = [];
      result.focusedInput = null;
      result.performance = performanceSummary(null, false);
      result.attackSurface = emptyAttackSurface('目标 origin 不匹配，未采信页面攻击面');
      return result;
    }
    const candidate = (code, evidence, reason) => {
      const finding = { code, classification: 'candidate', needsReview: true, evidence };
      if (reason) finding.needsReviewReason = reason;
      result.findings.push(finding);
    };
    if (!facts.hasBody) candidate('missing-body', { hasBody: false });
    else if (!facts.hasBodyContent) candidate('blank-content', { hasBodyContent: false });
    if (facts.viewportMeta && facts.viewportMeta.present !== true) {
      candidate('missing-viewport-meta', { present: false },
        '移动端会按默认布局视口渲染再整体缩放，需在真实移动设备或设备模拟下确认字号与点击区域');
    } else if (facts.viewportMeta && facts.viewportMeta.deviceWidth !== true) {
      candidate('missing-viewport-meta', { present: true, deviceWidth: false },
        'viewport声明未包含width=device-width，移动端可能按固定宽度布局后缩放');
    }
    const leftOverflow = Math.max(0, -(facts.extents ? facts.extents.left : 0));
    const rightOverflow = Math.max(0, Math.max(facts.documentWidth || 0, facts.extents ? facts.extents.right : 0) - facts.viewport.width);
    if (leftOverflow > 1 || rightOverflow > 1) candidate('horizontal-overflow', { leftOverflow, rightOverflow });
    for (const element of elements) {
      if (element.visible !== true || element.intentionallyHidden === true) continue;
      const evidence = { index: element.index, tag: element.tag };
      if (element.tag === 'img' && element.complete === true && element.naturalWidth === 0 && element.hasImageSource === true) {
        candidate('broken-image', { ...evidence, complete: true, naturalWidth: 0 });
      }
      if (element.interactive === true && element.hasAccessibleName === false) candidate('unnamed-control', evidence);
      if (element.textClipped === true) {
        candidate('text-clipping', { ...evidence, ellipsis: element.ellipsis === true,
          viaDescendant: element.textClippedViaDescendant === true },
        element.ellipsis === true ? '可能为合法省略（ellipsis），需确认是否影响信息获取' : null);
      }
      if (element.occluded === true) {
        candidate('occluded-control', { ...evidence, occluderTag: element.occluderTag || null },
          '仅抽样控件中心点，动画或透明浮层可能产生误报');
      }
      if (element.tag === 'img' && element.aspectDeviation !== undefined && element.aspectDeviation > 0.05) {
        candidate('image-aspect-distortion', { ...evidence, deviation: element.aspectDeviation },
          'object-fit为fill时按自然比例对照；裁切或占位图可能属预期');
      }
      if (element.tag === 'a' && ['placeholder', 'javascript'].includes(element.hrefKind)) {
        candidate('placeholder-link', { ...evidence, hrefKind: element.hrefKind });
      }
    }
    return result;
  }

  function collect(options = {}) {
    validateOptions(options);
    const ownCapture = captureLimits === null;
    if (ownCapture) captureLimits = newCapture();
    try {
      return collectCore(options);
    } finally {
      if (ownCapture) captureLimits = null;
    }
  }

  function collectCore(options = {}) {
    if (typeof document === 'undefined' || typeof window === 'undefined') throw new Error('collect需要浏览器document和window');
    const doc = document;
    const win = window;
    const root = doc.documentElement;
    const viewport = { width: root ? root.clientWidth : win.innerWidth, height: win.innerHeight };
    const facts = { url: win.location.href, title: doc.title, viewport,
      hasBody: Boolean(doc.body), hasBodyContent: false, renderedNodeCount: 0, documentWidth: 0,
      extents: { left: 0, right: viewport.width }, elements: [] };
    facts.fixture = fixtureDeclaration(doc, doc.title);
    const viewportContents = [];
    const metaNodes = typeof doc.getElementsByTagName === 'function' ? doc.getElementsByTagName('meta') : [];
    for (let index = 0; index < (metaNodes ? metaNodes.length : 0); index += 1) {
      const node = metaNodes[index];
      if (!node || node.localName !== 'meta') continue;
      if (String(node.getAttribute('name') || '').trim().toLowerCase() !== 'viewport') continue;
      viewportContents.push(String(node.getAttribute('content') || '').slice(0, 120));
    }
    facts.viewportMeta = {
      present: viewportContents.length > 0,
      deviceWidth: viewportContents.some(content => /width\s*=\s*device-width/i.test(content))
    };
    if (options.expectedOrigin !== undefined && new URL(facts.url).origin !== options.expectedOrigin) {
      return evaluateFacts(facts, options);
    }
    const max = options.maxElements === undefined ? 5000 : options.maxElements;
    const nodes = doc.getElementsByTagName('*');
    const totalNodes = nodes.length;
    const scannedNodes = Math.min(totalNodes, max);
    facts.scan = { totalNodes, scannedNodes, truncated: totalNodes > scannedNodes };
    facts.documentWidth = Math.max(root ? root.scrollWidth : 0, doc.body ? doc.body.scrollWidth : 0);
    const hiddenCache = new WeakMap();
    function hidden(element) {
      if (!element) return false;
      if (hiddenCache.has(element)) return hiddenCache.get(element);
      const style = win.getComputedStyle(element);
      const value = element.hidden === true || style.display === 'none' || style.visibility === 'hidden' ||
        style.visibility === 'collapse' || Number(style.opacity) === 0 || hidden(element.parentElement);
      hiddenCache.set(element, value);
      return value;
    }
    function hasName(element) {
      const label = element.getAttribute('aria-label');
      if (label && label.trim()) return true;
      const labelledBy = element.getAttribute('aria-labelledby');
      if (labelledBy && labelledBy.trim().split(/\s+/).some(id => {
        const ref = doc.getElementById(id);
        return ref && Boolean(ref.textContent.trim());
      })) return true;
      if (element.labels && Array.from(element.labels).some(item => item.textContent.trim())) return true;
      if (element.getAttribute('title') && element.getAttribute('title').trim()) return true;
      if (element.localName === 'img' || element.type === 'image') return Boolean((element.getAttribute('alt') || '').trim());
      if (element.localName === 'input' && ['submit', 'reset'].includes(element.type)) return true;
      if (['input', 'select', 'textarea'].includes(element.localName)) return false;
      if (element.textContent.trim()) return true;
      return Array.from(element.querySelectorAll('img[alt]')).some(image => image.getAttribute('alt').trim());
    }
    function metadata(element, index) {
      const tag = element.localName;
      const rect = element.getBoundingClientRect();
      const visible = !hidden(element) && rect.width > 0 && rect.height > 0;
      const role = element.getAttribute('role');
      const interactive = ['button', 'input', 'select', 'textarea', 'summary'].includes(tag) ||
        (tag === 'a' && element.hasAttribute('href')) || ['button', 'link', 'checkbox', 'radio', 'textbox', 'combobox', 'switch', 'tab', 'menuitem', 'slider'].includes(role) ||
        (element.hasAttribute('tabindex') && element.tabIndex >= 0) || element.isContentEditable;
      const item = { tag, visible, inViewport: visible && rect.bottom > 0 && rect.right > 0 && rect.top < viewport.height && rect.left < viewport.width,
        interactive: Boolean(interactive), rect: { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom, width: rect.width, height: rect.height } };
      if (interactive) item.hasAccessibleName = hasName(element);
      if (['input', 'select', 'textarea', 'button'].includes(tag)) {
        item.type = element.type;
        item.disabled = Boolean(element.disabled);
        item.readOnly = Boolean(element.readOnly);
        item.required = Boolean(element.required);
        item.invalid = element.getAttribute('aria-invalid') === 'true' || Boolean(element.validity && !element.validity.valid);
      }
      if (tag === 'a') {
        const href = element.getAttribute('href');
        item.hrefKind = href === null ? 'missing' : !href.trim() || href.trim() === '#' ? 'placeholder' :
          /^\s*javascript:/i.test(href) ? 'javascript' : href.trim().startsWith('#') ? 'fragment' : 'navigation';
      }
      if (tag === 'img') {
        item.complete = element.complete;
        item.naturalWidth = element.naturalWidth;
        item.hasImageSource = Boolean(element.currentSrc || element.getAttribute('src') || element.getAttribute('srcset'));
      }
      if (visible) {
        const style = win.getComputedStyle(element);
        const directText = Array.from(element.childNodes).some(node => node.nodeType === 3 && node.textContent.trim());
        const subtreeText = directText || Boolean(element.textContent && element.textContent.trim());
        const clipX = ['hidden', 'clip'].includes(style.overflowX);
        const clipY = ['hidden', 'clip'].includes(style.overflowY);
        item.textClipped = subtreeText && ((clipX && element.scrollWidth > element.clientWidth + 1) ||
          (clipY && element.scrollHeight > element.clientHeight + 1));
        if (item.textClipped && !directText) item.textClippedViaDescendant = true;
        item.ellipsis = style.textOverflow === 'ellipsis' || (style.webkitLineClamp && style.webkitLineClamp !== 'none');
        item.ellipsis = Boolean(item.ellipsis);
        if (tag === 'img' && element.complete === true && element.naturalWidth > 0 && element.naturalHeight > 0 &&
            rect.width > 1 && rect.height > 1 && (style.objectFit || 'fill') === 'fill') {
          const naturalRatio = element.naturalWidth / element.naturalHeight;
          const renderedRatio = rect.width / rect.height;
          const deviation = Math.abs(renderedRatio - naturalRatio) / naturalRatio;
          if (deviation > 0.05) item.aspectDeviation = Math.round(deviation * 1000) / 1000;
        }
        if (interactive && typeof doc.elementFromPoint === 'function') {
          const pointX = rect.left + rect.width / 2;
          const pointY = rect.top + rect.height / 2;
          if (pointX >= 0 && pointY >= 0 && pointX < viewport.width && pointY < viewport.height) {
            let hit = null;
            try { hit = doc.elementFromPoint(pointX, pointY); } catch (_) { hit = null; }
            if (hit && hit !== element && !element.contains(hit) && hit !== doc.documentElement && hit !== doc.body) {
              item.occluded = true;
              if (typeof hit.localName === 'string') item.occluderTag = hit.localName;
            }
          }
        }
        if (doc.body && doc.body.contains(element) && !['script', 'style', 'noscript', 'template'].includes(tag) &&
            (directText || interactive || ['img', 'canvas', 'video', 'svg', 'iframe', 'audio'].includes(tag))) facts.hasBodyContent = true;
        facts.renderedNodeCount += 1;
        facts.extents.left = Math.min(facts.extents.left, rect.left + win.scrollX);
        facts.extents.right = Math.max(facts.extents.right, rect.right + win.scrollX);
      }
      if (interactive || ['a', 'form', 'img'].includes(tag) || item.textClipped) facts.elements.push(item);
      if (element === doc.activeElement && ['input', 'select', 'textarea'].includes(tag) && visible) facts.focusedInput = item;
    }
    const selectorCache = new WeakMap();
    // 同一元素可能被多条特征命中（如 button + role=button + tabindex），
    // 按元素身份去重，避免重复登记同一个控件。
    const seenControls = new WeakSet();
    function nthOfType(element) {
      // nth-of-type 的语义是"同类型兄弟中的序号"：只数同标签前置兄弟。
      // 之前把全部前置兄弟都数进去，<span/><button/> 的按钮会得到
      // button:nth-of-type(2)，该选择器根本命中不了它。
      const tag = element.localName || '*';
      let index = 1;
      let sibling = element.previousElementSibling;
      while (sibling) {
        if ((sibling.localName || '') === tag) index += 1;
        sibling = sibling.previousElementSibling;
      }
      return tag + ':nth-of-type(' + index + ')';
    }
    function selectorOf(element) {
      if (!element) return '';
      if (selectorCache.has(element)) return selectorCache.get(element);
      let selector = '';
      try {
        if (element.id) selector = '#' + String(element.id).replace(/[^\w-]/g, '');
        if (!selector) {
          const name = cleanText(safeAttr(element, 'name'), 80);
          if (name) selector = (element.localName || '*') + '[name="' + name.replace(/["\\]/g, '') + '"]';
        }
        if (!selector) {
          // 回退选择器必须唯一可回定位：只拼两级祖先且不锚根时，两个表格里的
          // 首个按钮都会得到 tr:nth-of-type(1) > td:nth-of-type(1) >
          // button:nth-of-type(1)，下游按 selector 去重仍会合并成一个。
          // 因此一直走到最近的 id 祖先或 documentElement 才停，保证路径从根锚定。
          const parts = [nthOfType(element)];
          let node = element.parentElement;
          while (node) {
            if (node.id) {
              parts.unshift('#' + String(node.id).replace(/[^\w-]/g, ''));
              break;
            }
            parts.unshift(nthOfType(node));
            if (node === doc.documentElement || parts.length >= 9) break;
            node = node.parentElement;
          }
          selector = parts.join(' > ');
        }
      } catch (_) {
        selector = element.localName || '*';
      }
      selectorCache.set(element, selector);
      return selector;
    }
    function collectAttackSurface() {
      const surface = { status: facts.scan && facts.scan.truncated ? 'incomplete' : 'collected',
        constraints: [], ids: [], controls: [], list_params: [], status_words: [],
        links: { edges: [], shared_apis: [] }, storage: { local: [], session: [] } };
      // 只读存储签名：key 名 + 值长度；读不到时留空，绝不写入或用点击触发。
      for (const [areaName, bucket] of [['localStorage', 'local'], ['sessionStorage', 'session']]) {
        try {
          const store = window[areaName];
          if (!store) continue;
          for (let index = 0; index < store.length; index += 1) {
            const key = store.key(index);
            if (key === null) continue;
            surface.storage[bucket].push({
              key: cleanText(key, 120),
              length: (store.getItem(key) || '').length
            });
          }
        } catch (_) { /* 跨域/隐私模式不可读：留空，不猜 */ }
      }
      let pageUrl;
      try { pageUrl = new URL(facts.url); } catch (_) { pageUrl = null; }
      const baseOrigin = pageUrl ? pageUrl.origin : '';
      const currentPath = pageUrl ? pageUrl.pathname : '';
      if (pageUrl) {
        try {
          for (const [name, value] of pageUrl.searchParams) {
            surface.list_params.push({ name: cleanText(name, 80), kind: classifyParam(name),
              value: cleanText(value, 120), selector: 'location' });
          }
        } catch (_) { /* 查询串不可解析时留空，不猜 */ }
      }
      const nodes = doc.getElementsByTagName('*') || [];
      const limit = Math.min(nodes.length, scannedNodes);
      for (let index = 0; index < limit; index += 1) {
        const element = nodes[index];
        if (!element || typeof element.localName !== 'string') continue;
        const tag = element.localName;
        const selector = selectorOf(element);
        const role = cleanText(safeAttr(element, 'role'), 40);
        const type = cleanText(element.type || safeAttr(element, 'type') || (tag === 'select' || tag === 'textarea' ? tag : 'text'), 30);
        if (['input', 'select', 'textarea'].includes(tag)) {
          surface.constraints.push({ selector, tag, type,
            required: element.required === true || hasAttr(element, 'required'),
            min: cleanText(safeAttr(element, 'min'), 40),
            max: cleanText(safeAttr(element, 'max'), 40),
            minlength: cleanText(safeAttr(element, 'minlength'), 10),
            maxlength: cleanText(safeAttr(element, 'maxlength'), 10),
            pattern: cleanText(safeAttr(element, 'pattern'), 200),
            step: cleanText(safeAttr(element, 'step'), 20),
            accept: cleanText(safeAttr(element, 'accept'), 120),
            multiple: hasAttr(element, 'multiple') || element.multiple === true });
        }
        const interactive = ['button', 'input', 'select', 'textarea', 'summary'].includes(tag) ||
          (tag === 'a' && hasAttr(element, 'href')) ||
          ['button', 'link', 'checkbox', 'radio', 'textbox', 'combobox', 'switch', 'tab', 'menuitem', 'slider'].includes(role) ||
          (hasAttr(element, 'tabindex') && Number(element.tabIndex) >= 0) || element.isContentEditable === true;
        if (interactive && !seenControls.has(element)) {
          seenControls.add(element);
          const named = hasName(element);
          surface.controls.push({ selector, tag, role: role || null, kind: role || type || tag,
            hasAccessibleName: named, name: named ? cleanText(element.textContent || safeAttr(element, 'aria-label') || safeAttr(element, 'title'), 120) : '',
            disabled: element.disabled === true || hasAttr(element, 'disabled'),
            tabindex: Number.isInteger(element.tabIndex) ? element.tabIndex : null });
        }
        if (tag === 'a') {
          const href = safeAttr(element, 'href');
          if (href && href.trim() && !/^\s*(javascript:|#)/i.test(href) && baseOrigin) {
            try {
              const target = new URL(href, facts.url);
              if (target.origin === baseOrigin) {
                surface.links.edges.push({ from: currentPath, to: target.pathname, kind: 'nav' });
                const resource = resourceIdFrom(target.pathname);
                if (resource) surface.ids.push({ kind: 'link', selector, ...resource });
              }
            } catch (_) { /* 非法href不产生链接边 */ }
          }
        }
        for (const attribute of RESOURCE_ATTRS) {
          const value = cleanText(safeAttr(element, attribute), 80);
          if (value && /\d{2,}/.test(value)) {
            surface.ids.push({ kind: 'attribute', selector, idParam: attribute,
              idValue: value, template: attribute + '={' + attribute + '}' });
          }
        }
        if (tag === 'select') {
          // 参数名：name 优先，其次 id，最后回退选择器——无 name 的 select
          // （如本靶场的状态/排序控件）此前完全不进组合轴。
          const label = cleanText(safeAttr(element, 'name'), 80)
            || cleanText(safeAttr(element, 'id'), 80) || selector;
          // 枚举页面声明的值域：只采当前值时，单次盘点凑不齐组合工具
          // 要求的"每参数至少两个取值"，options 是页面自己给的候选轴。
          const options = [];
          try {
            for (const option of element.options || []) {
              const value = cleanText(option.value, 120);
              if (value && !options.includes(value)) options.push(value);
            }
          } catch (_) { /* options 不可枚举时留空，不猜 */ }
          noteKept('list_options', 24, options.length);
          surface.list_params.push({ name: label, kind: classifyParam(label),
            value: cleanText(element.value, 120) || null,
            options: options.slice(0, 24), selector });
        }
      }
      let bodyText = '';
      try { bodyText = String((doc.body && doc.body.textContent) || ''); } catch (_) { bodyText = ''; }
      if (bodyText) {
        const matched = STATUS_WORDS.filter(word => bodyText.includes(word));
        // "待审核" 命中时不再重复登记子串 "待审"：否则会凭空多出一个状态，污染迁移矩阵。
        const distinct = matched.filter(word => !matched.some(other => other !== word && other.includes(word)));
        for (const word of distinct) surface.status_words.push({ word, selector: 'body' });
      }
      try {
        if (win.performance && typeof win.performance.getEntriesByType === 'function') {
          const apis = new Map();
          for (const entry of win.performance.getEntriesByType('resource') || []) {
            if (!entry || typeof entry.name !== 'string') continue;
            let parsed;
            try { parsed = new URL(entry.name); } catch (_) { continue; }
            if (!baseOrigin || parsed.origin !== baseOrigin) continue;
            if (/\.(?:js|mjs|css|png|jpe?g|gif|svg|ico|woff2?|ttf|map)$/i.test(parsed.pathname)) continue;
            const resource = resourceIdFrom(parsed.pathname);
            const template = resource ? resource.template : parsed.pathname;
            if (resource) surface.ids.push({ kind: 'request', selector: 'performance', ...resource });
            if (!apis.has(template)) apis.set(template, { path: template, pages: [] });
            const bucket = apis.get(template);
            if (currentPath && !bucket.pages.includes(currentPath)) bucket.pages.push(currentPath);
          }
          surface.links.shared_apis = Array.from(apis.values());
        }
      } catch (_) { /* Performance 不可用时不伪造共用接口 */ }
      const dedupe = (rows, keyOf) => {
        const seen = new Set();
        return rows.filter(item => {
          const key = keyOf(item);
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        });
      };
      surface.ids = dedupe(surface.ids, item => [item.kind, item.template, item.idValue].join('|'));
      noteKept('attack_surface_ids', ATTACK_SURFACE_LIMITS.ids, surface.ids.length);
      surface.ids = surface.ids.slice(0, ATTACK_SURFACE_LIMITS.ids);
      surface.controls = dedupe(surface.controls, item => [item.selector, item.tag, item.kind].join('|'));
      noteKept('attack_surface_controls', ATTACK_SURFACE_LIMITS.controls, surface.controls.length);
      surface.controls = surface.controls.slice(0, ATTACK_SURFACE_LIMITS.controls);
      surface.list_params = dedupe(surface.list_params, item => [item.name, item.value, item.selector].join('|'));
      noteKept('attack_surface_list_params', ATTACK_SURFACE_LIMITS.list_params, surface.list_params.length);
      surface.list_params = surface.list_params.slice(0, ATTACK_SURFACE_LIMITS.list_params);
      noteKept('attack_surface_constraints', ATTACK_SURFACE_LIMITS.constraints, surface.constraints.length);
      surface.constraints = surface.constraints.slice(0, ATTACK_SURFACE_LIMITS.constraints);
      surface.links.edges = dedupe(surface.links.edges, item => [item.from, item.to].join('|'));
      noteKept('attack_surface_edges', ATTACK_SURFACE_LIMITS.edges, surface.links.edges.length);
      surface.links.edges = surface.links.edges.slice(0, ATTACK_SURFACE_LIMITS.edges);
      return surface;
    }
    for (let index = 0; index < scannedNodes; index += 1) metadata(nodes[index], index);
    const clippedElements = facts.elements.filter(item => item.textClipped === true);
    if (clippedElements.length > 1) {
      const dropped = new Set();
      for (const outer of clippedElements) {
        for (const inner of clippedElements) {
          if (outer === inner) continue;
          const outerNode = nodes[outer.index];
          const innerNode = nodes[inner.index];
          if (outerNode && innerNode && outerNode !== innerNode && typeof outerNode.contains === 'function' && outerNode.contains(innerNode)) {
            dropped.add(outer);
            break;
          }
        }
      }
      if (dropped.size) facts.elements = facts.elements.filter(item => !dropped.has(item));
    }
    if (options.collectPerformance === true && win.performance && typeof win.performance.getEntriesByType === 'function') {
      const perf = { source: 'Performance API' };
      try {
        const navigation = win.performance.getEntriesByType('navigation')[0];
        if (navigation) perf.navigation = { duration: navigation.duration, domContentLoadedEventEnd: navigation.domContentLoadedEventEnd,
          loadEventEnd: navigation.loadEventEnd, responseStart: navigation.responseStart };
        const resources = win.performance.getEntriesByType('resource');
        perf.resources = { count: resources.length, durationTotal: 0, transferSizeTotal: 0, transferSizeKnownCount: 0 };
        for (const resource of resources) {
          if (nonnegative(resource.duration)) perf.resources.durationTotal += resource.duration;
          if (finite(resource.transferSize) && resource.transferSize > 0) {
            perf.resources.transferSizeTotal += resource.transferSize;
            perf.resources.transferSizeKnownCount += 1;
          }
        }
        const paints = win.performance.getEntriesByType('paint');
        const fcp = Array.isArray(paints) ? paints.find(entry => entry && entry.name === 'first-contentful-paint') : null;
        if (fcp && finite(fcp.startTime) && fcp.startTime > 0) perf.paint = { fcp: fcp.startTime };
        const contentful = win.performance.getEntriesByType('largest-contentful-paint');
        if (Array.isArray(contentful) && contentful.length) {
          const lcp = contentful[contentful.length - 1];
          if (lcp && finite(lcp.startTime) && lcp.startTime > 0) {
            perf.contentful = { lcp: lcp.startTime };
            if (nonnegative(lcp.size)) perf.contentful.size = lcp.size;
          }
        }
      } catch (_) {
        // 平台不提供记录时保留缺失标记，不触发网络、观察器或额外采样。
      }
      facts.performance = perf;
    }
    // 加载中/异步区域：采集时明确记录为未观察，不能把尚未加载误判为不存在。
    try {
      const pendingNodes = doc.querySelectorAll('[aria-busy="true"], [data-loading="true"], [data-live-pending="true"]');
      if (pendingNodes && pendingNodes.length && captureLimits) {
        for (let index = 0; index < pendingNodes.length; index += 1) {
          const node = pendingNodes[index];
          const ident = safeAttr(node, 'data-live-async') || safeAttr(node, 'id') || node.tagName;
          captureLimits.pending.push(cleanText(ident, 60) || 'async');
        }
      }
    } catch (_) { /* 查询失败不阻塞采集；仅缺失该提示 */ }
    facts.attackSurface = collectAttackSurface();
    return evaluateFacts(facts, options);
  }

  // ---- 可选局部现场观察接口（S3b）：只读显式局部范围，不点击、不注入事件/业务逻辑 ----
  const LOCAL_SNAPSHOT_SCHEMA = 'local-field-snapshot/1';
  const LOCAL_FIELD_SCHEMA = 'local-field-observations/1';
  const LOCAL_SELECTION_CONTROL_LIMIT = 5000;
  const LOCAL_READBACK_ROW_LIMIT = 200;

  function localText(value, limit) {
    if (value === null || value === undefined) return '';
    return String(value).replace(/\s+/g, ' ').trim().slice(0, limit);
  }

  function localSelector(value, name) {
    if (typeof value !== 'string' || !value.trim()) {
      throw new TypeError(name + '必须是非空的明确局部CSS选择器');
    }
    const selector = value.trim();
    if (selector.length > 500) throw new TypeError(name + '过长');
    if (/^(html|body|:root|\*)$/i.test(selector) || /^html\s+body$/i.test(selector)) {
      throw new TypeError(name + '必须是明确的局部范围，不能是整页或通配选择器');
    }
    return selector;
  }

  function localScope(options) {
    if (!isRecord(options.scope)) throw new TypeError('scope必须是包含明确selector的对象');
    return { selector: localSelector(options.scope.selector, 'scope.selector') };
  }

  function localObjectId(options, rawScope) {
    const value = options.objectId !== undefined ? options.objectId
      : (rawScope && rawScope.objectId !== undefined ? rawScope.objectId : null);
    if (typeof value !== 'string' || !value.trim()) {
      throw new TypeError('objectId必须是非空字符串（显式声明观察对象）');
    }
    return value.trim().slice(0, 120);
  }

  function localObjectAttribute(options) {
    const rawScope = isRecord(options.scope) ? options.scope : {};
    const raw = rawScope.objectAttribute !== undefined ? rawScope.objectAttribute
      : (options.objectAttribute !== undefined ? options.objectAttribute : 'data-object-id');
    if (raw === null || raw === false) return null;
    if (typeof raw !== 'string' || !/^data-[a-z0-9-]{1,60}$/i.test(raw)) {
      throw new TypeError('objectAttribute必须是data-*属性名或null');
    }
    return raw;
  }

  function localDuration(value, fallback, min, max, name) {
    if (value === undefined) return fallback;
    if (typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max) {
      throw new TypeError(name + '必须是' + min + '到' + max + '之间的数字');
    }
    return value;
  }

  function localNow() {
    try {
      if (typeof performance !== 'undefined' && performance && typeof performance.now === 'function') {
        return performance.now();
      }
    } catch (_) { /* 回退到时间戳 */ }
    return Date.now();
  }

  function localWait(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
  }

  function localRequireBrowser() {
    if (typeof document === 'undefined' || typeof window === 'undefined') {
      throw new Error('局部字段观察需要浏览器document和window');
    }
  }

  function localPageUrl() {
    try {
      return parsePageUrl(window.location.href).url;
    } catch (_) {
      return null;
    }
  }

  function localQuerySingle(selector, label) {
    let list;
    try {
      list = document.querySelectorAll(selector);
    } catch (_) {
      throw new TypeError(label + '不是合法CSS选择器');
    }
    if (!list || list.length === 0) return { element: null, reason: 'not_found', matches: 0 };
    if (list.length > 1) return { element: null, reason: 'ambiguous', matches: list.length };
    const element = list[0];
    if (!element || element === document.body || element === document.documentElement) {
      return { element: null, reason: 'not_local', matches: 1 };
    }
    return { element, reason: null, matches: 1 };
  }

  function localAttrValue(element, attribute) {
    if (!attribute || !element || typeof element.getAttribute !== 'function') return null;
    const value = element.getAttribute(attribute);
    return typeof value === 'string' && value.trim() ? value.trim().slice(0, 120) : null;
  }

  function localClosestAttr(element, attribute) {
    if (!attribute || !element) return null;
    try {
      if (typeof element.closest === 'function') {
        const marked = element.closest('[' + attribute + ']');
        if (marked) return localAttrValue(marked, attribute);
      }
      return localAttrValue(element, attribute);
    } catch (_) {
      return null;
    }
  }

  function localVisibleText(element, limit) {
    if (!element) return '';
    const tag = typeof element.localName === 'string' ? element.localName.toLowerCase() : '';
    // 永不读取表单控件的输入值/选项原文，也不读取脚本样式原文
    if (['script', 'style', 'noscript', 'template', 'input', 'textarea', 'select'].includes(tag)) return '';
    let text = '';
    try {
      text = typeof element.innerText === 'string' ? element.innerText : String(element.textContent || '');
    } catch (_) {
      text = '';
    }
    return localText(text, limit);
  }

  function localSelectionRead(scope, objectId, objectAttribute) {
    const lookup = localQuerySingle(scope.selector, 'scope.selector');
    if (!lookup.element) {
      return {
        schema: LOCAL_SNAPSHOT_SCHEMA, kind: 'selection', page_url: localPageUrl(),
        object_id: objectId, effective_object_id: null, object_attribute: objectAttribute,
        object_attribute_value: null, object_identity: 'unknown', scope: { selector: scope.selector },
        found: false, reason: lookup.reason, matches: lookup.matches,
        selection: null, pending: false, pending_regions: 0, captured_at_ms: Math.round(localNow()),
        stable: false, stability: 'scope_unavailable', samples: 1
      };
    }
    const root = lookup.element;
    const attributeValue = localClosestAttr(root, objectAttribute);
    let identity = 'explicit_only';
    let effectiveId = objectId;
    if (attributeValue !== null) {
      if (attributeValue === objectId) {
        identity = 'verified';
      } else {
        identity = 'mismatch';
        effectiveId = attributeValue;
      }
    }
    const inputs = Array.from(root.querySelectorAll('input[type="checkbox"], input[type="radio"]'));
    const selects = Array.from(root.querySelectorAll('select[multiple]'));
    let total = 0;
    let selected = 0;
    let counted = 0;
    for (const input of inputs) {
      counted += 1;
      if (counted > LOCAL_SELECTION_CONTROL_LIMIT) {
        return {
          schema: LOCAL_SNAPSHOT_SCHEMA, kind: 'selection', page_url: localPageUrl(),
          object_id: objectId, effective_object_id: effectiveId, object_attribute: objectAttribute,
          object_attribute_value: attributeValue, object_identity: identity,
          scope: { selector: scope.selector }, found: true, reason: 'scope_truncated',
          selection: null, pending: false, pending_regions: 0, captured_at_ms: Math.round(localNow()),
          stable: false, stability: 'unmeasurable', samples: 1
        };
      }
      total += 1;
      if (input.checked === true) selected += 1;
    }
    for (const select of selects) {
      const options = Array.from(select.options || []);
      counted += options.length;
      if (counted > LOCAL_SELECTION_CONTROL_LIMIT) {
        return {
          schema: LOCAL_SNAPSHOT_SCHEMA, kind: 'selection', page_url: localPageUrl(),
          object_id: objectId, effective_object_id: effectiveId, object_attribute: objectAttribute,
          object_attribute_value: attributeValue, object_identity: identity,
          scope: { selector: scope.selector }, found: true, reason: 'scope_truncated',
          selection: null, pending: false, pending_regions: 0, captured_at_ms: Math.round(localNow()),
          stable: false, stability: 'unmeasurable', samples: 1
        };
      }
      total += options.length;
      for (const option of options) if (option.selected === true) selected += 1;
    }
    let pendingRegions = 0;
    try {
      const rootPending = typeof root.getAttribute === 'function' &&
        (root.getAttribute('aria-busy') === 'true' || root.getAttribute('data-loading') === 'true' ||
          root.getAttribute('data-live-pending') === 'true');
      const marks = root.querySelectorAll('[aria-busy="true"], [data-loading="true"], [data-live-pending="true"]');
      pendingRegions = marks.length + (rootPending ? 1 : 0);
    } catch (_) { pendingRegions = 0; }
    return {
      schema: LOCAL_SNAPSHOT_SCHEMA, kind: 'selection', page_url: localPageUrl(),
      object_id: objectId, effective_object_id: effectiveId, object_attribute: objectAttribute,
      object_attribute_value: attributeValue, object_identity: identity,
      scope: { selector: scope.selector }, found: true,
      reason: total === 0 ? 'no_selectable_controls' : null,
      selection: total === 0 ? null : { total, selected },
      pending: pendingRegions > 0, pending_regions: pendingRegions,
      captured_at_ms: Math.round(localNow()), stable: null, stability: 'not_checked', samples: 1
    };
  }

  async function snapshotSelectionField(options) {
    localRequireBrowser();
    const scope = localScope(options);
    const objectId = localObjectId(options, options.scope);
    const objectAttribute = localObjectAttribute(options);
    const waitForStable = options.waitForStable !== false;
    const quietMs = localDuration(options.quietMs, 200, 0, 5000, 'quietMs');
    const timeoutMs = localDuration(options.timeoutMs, Math.max(1200, quietMs + 600), 50, 15000, 'timeoutMs');
    const first = localSelectionRead(scope, objectId, objectAttribute);
    if (!first.found || first.reason) return first;
    if (!waitForStable) return Object.assign(first, { stable: null, stability: 'not_checked', samples: 1 });
    const start = localNow();
    let lastSig = JSON.stringify([first.selection, first.object_identity, first.object_attribute_value, first.pending]);
    let lastChange = start;
    let samples = 1;
    while (true) {
      await localWait(16);
      const read = localSelectionRead(scope, objectId, objectAttribute);
      samples += 1;
      if (!read.found || read.reason) {
        return Object.assign(read, { stable: false, stability: read.found ? 'unmeasurable' : 'scope_unavailable', samples });
      }
      const now = localNow();
      const sig = JSON.stringify([read.selection, read.object_identity, read.object_attribute_value, read.pending]);
      if (sig !== lastSig) {
        lastSig = sig;
        lastChange = now;
      }
      if (!read.pending && now - lastChange >= quietMs) {
        return Object.assign(read, {
          stable: true, stability: 'stable', samples, stable_for_ms: Math.round(now - lastChange)
        });
      }
      if (now - start >= timeoutMs) {
        return Object.assign(read, { stable: false, stability: 'timeout', samples });
      }
    }
  }

  function snapshotRuleHintField(options) {
    localRequireBrowser();
    const objectId = localObjectId(options, options.scope);
    const objectAttribute = localObjectAttribute(options);
    const hintCfg = isRecord(options.hint) ? options.hint : {};
    const readbackCfg = isRecord(options.readback) ? options.readback : {};
    const hintSelector = localSelector(hintCfg.selector !== undefined ? hintCfg.selector : options.hintSelector,
      'hint.selector');
    const readbackSelector = localSelector(readbackCfg.selector, 'readback.selector');
    const rowSelector = localSelector(readbackCfg.fieldRowSelector || 'tr', 'readback.fieldRowSelector');
    const labelSelector = localSelector(readbackCfg.fieldLabelSelector || 'th', 'readback.fieldLabelSelector');
    const valueSelector = localSelector(readbackCfg.fieldValueSelector || 'td', 'readback.fieldValueSelector');
    const uncertainty = [];
    let hintText = null;
    const hintSource = localText(hintCfg.source || options.hintSource || '页面规则提示（同页只读）', 120);
    const hintLookup = localQuerySingle(hintSelector, 'hint.selector');
    if (!hintLookup.element) {
      uncertainty.push('hint_scope_' + hintLookup.reason);
    } else {
      const attr = localClosestAttr(hintLookup.element, objectAttribute);
      if (attr !== null && attr !== objectId) uncertainty.push('hint_object_mismatch');
      hintText = localVisibleText(hintLookup.element, 300);
      if (!hintText) {
        hintText = null;
        uncertainty.push('hint_text_unavailable');
      }
    }
    let fields = null;
    const rbLookup = localQuerySingle(readbackSelector, 'readback.selector');
    if (!rbLookup.element) {
      uncertainty.push('readback_scope_' + rbLookup.reason);
    } else {
      const attr = localClosestAttr(rbLookup.element, objectAttribute);
      if (attr !== null && attr !== objectId) {
        uncertainty.push('readback_object_mismatch');
      } else {
        let rows;
        try {
          rows = Array.from(rbLookup.element.querySelectorAll(rowSelector));
        } catch (_) {
          throw new TypeError('readback.fieldRowSelector不是合法CSS选择器');
        }
        if (rows.length === 0) {
          uncertainty.push('readback_rows_unavailable');
        } else if (rows.length > LOCAL_READBACK_ROW_LIMIT) {
          uncertainty.push('readback_rows_truncated');
        } else {
          fields = {};
          for (const row of rows) {
            let labelEl = null;
            let valueEl = null;
            try {
              labelEl = row.querySelector(labelSelector);
              valueEl = row.querySelector(valueSelector);
            } catch (_) {
              throw new TypeError('readback字段选择器不是合法CSS选择器');
            }
            if (!labelEl) continue;
            const label = localVisibleText(labelEl, 80);
            if (!label) continue;
            if (Object.prototype.hasOwnProperty.call(fields, label)) {
              fields[label] = null;
              uncertainty.push('readback_duplicate_field');
              continue;
            }
            const valueTag = valueEl && typeof valueEl.localName === 'string' ? valueEl.localName.toLowerCase() : '';
            if (!valueEl || ['input', 'textarea', 'select'].includes(valueTag)) {
              fields[label] = null;
              uncertainty.push(valueEl ? 'readback_value_is_input' : 'readback_value_unavailable');
            } else {
              const value = localVisibleText(valueEl, 80);
              fields[label] = value || null;
            }
          }
          if (Object.keys(fields).length === 0) uncertainty.push('readback_fields_unavailable');
        }
      }
    }
    let expectedFields = [];
    if (options.expectedFields !== undefined && !Array.isArray(options.expectedFields)) {
      throw new TypeError('expectedFields必须是字符串数组（来自规则/需求的显式字段清单）');
    }
    for (const raw of options.expectedFields || []) {
      if (typeof raw !== 'string') throw new TypeError('expectedFields每项必须是字符串');
      const name = localText(raw, 80);
      if (name && !expectedFields.includes(name)) expectedFields.push(name);
    }
    if (expectedFields.length === 0) uncertainty.push('expected_fields_not_declared');
    const readback = {
      source: localText(readbackCfg.source || '同页DOM只读（非独立通道）', 120),
      independent: false,
      scope: { object_id: objectId },
      fields
    };
    if (readbackCfg.evidence !== undefined) {
      const evidence = typeof readbackCfg.evidence === 'string' ? [readbackCfg.evidence] : readbackCfg.evidence;
      if (!Array.isArray(evidence) || evidence.some(item => typeof item !== 'string')) {
        throw new TypeError('readback.evidence必须是字符串或字符串数组');
      }
      const cleaned = evidence.map(item => localText(item, 300)).filter(Boolean);
      if (cleaned.length) readback.evidence = cleaned;
    }
    return {
      schema: LOCAL_SNAPSHOT_SCHEMA, kind: 'rule_hint', page_url: localPageUrl(),
      object_id: objectId, object_attribute_value: localClosestAttr(hintLookup.element, objectAttribute),
      hint: { selector: hintSelector, source: hintSource, found: Boolean(hintLookup.element), text: hintText },
      readback: {
        selector: readbackSelector, fields, source: readback.source,
        independent: false, evidence: readback.evidence || null
      },
      expected_fields: expectedFields, uncertainty: Array.from(new Set(uncertainty)), captured_at_ms: Math.round(localNow())
    };
  }

  async function snapshotLocalField(options = {}) {
    if (!isRecord(options)) throw new TypeError('options必须是对象');
    if (options.kind === 'selection') return snapshotSelectionField(options);
    if (options.kind === 'rule_hint') return snapshotRuleHintField(options);
    throw new TypeError('kind必须是 selection 或 rule_hint');
  }

  function localNormalizeRerun(raw) {
    if (raw === undefined || raw === null) return { payload: { observed: false }, unverifiable: false };
    if (!isRecord(raw)) return { payload: { observed: false }, unverifiable: true };
    const observedFlag = raw.observed === true || raw.performed === true || raw.measured === true;
    const keys = ['extra_clicks', 'extra_operations', 'extra_steps', 'extra_actions',
      'clicks', 'operations', 'steps', 'actions'];
    let count = null;
    for (const key of keys) {
      if (Number.isInteger(raw[key]) && raw[key] >= 0) { count = raw[key]; break; }
    }
    if (observedFlag && count !== null) return { payload: { observed: true, extra_clicks: count }, unverifiable: false };
    if (raw.observed === false && count === null) return { payload: { observed: false }, unverifiable: false };
    return { payload: { observed: false }, unverifiable: true };
  }

  function localDigest(snapshot) {
    if (!snapshot || !snapshot.found || !snapshot.selection) return null;
    return {
      object_id: snapshot.effective_object_id || snapshot.object_id,
      selected: snapshot.selection.selected,
      total: snapshot.selection.total
    };
  }

  function localSnapshotProblem(snapshot, label, objectId, requireStable, requireIdentityAttribute) {
    const codes = [];
    if (!isRecord(snapshot) || snapshot.schema !== LOCAL_SNAPSHOT_SCHEMA || snapshot.kind !== 'selection') {
      return [label + '_snapshot_invalid'];
    }
    if (snapshot.object_id !== objectId) codes.push(label + '_object_id_mismatch');
    if (!snapshot.found) {
      codes.push(label + '_' + (snapshot.reason || 'unavailable'));
      return codes;
    }
    if (snapshot.object_identity === 'mismatch') codes.push(label + '_object_mismatch');
    if (requireIdentityAttribute && snapshot.object_identity === 'explicit_only') {
      codes.push(label + '_object_identity_missing');
    }
    if (!snapshot.selection) codes.push(label + '_' + (snapshot.reason || 'unmeasurable'));
    if (requireStable && snapshot.stable !== true) codes.push(label + '_not_stable');
    return codes;
  }

  async function observeSelectionField(options) {
    const scope = localScope(options);
    const objectId = localObjectId(options, options.scope);
    const objectAttribute = localObjectAttribute(options);
    let after = options.after;
    let settledAfter = options.settledAfter;
    if (after === undefined) {
      after = await snapshotSelectionField({ kind: 'selection', scope: options.scope, objectId, objectAttribute });
      if (settledAfter === undefined) settledAfter = after;
    }
    const before = options.before;
    const uncertainty = [];
    uncertainty.push(...localSnapshotProblem(before, 'before', objectId, true, false));
    const beforeAttrPresent = Boolean(before && before.found && before.object_attribute_value !== null);
    const settledProvided = settledAfter !== undefined;
    uncertainty.push(...localSnapshotProblem(after, 'after', objectId, !settledProvided, beforeAttrPresent));
    if (settledProvided) {
      uncertainty.push(...localSnapshotProblem(settledAfter, 'settled', objectId, true, beforeAttrPresent));
    }
    for (const snapshot of [before, after, settledAfter]) {
      if (isRecord(snapshot) && snapshot.scope && snapshot.scope.selector !== scope.selector) {
        uncertainty.push('snapshot_scope_selector_mismatch');
      }
      if (isRecord(snapshot) && snapshot.page_url && before && before.page_url &&
          snapshot.page_url !== before.page_url) {
        uncertainty.push('snapshot_page_url_mismatch');
      }
    }
    const rerun = localNormalizeRerun(options.rerun);
    if (rerun.unverifiable) uncertainty.push('rerun_measurement_unverifiable');
    const block = {
      kind: 'selection',
      observer: 'browser_observer.js',
      observer_schema: LOCAL_FIELD_SCHEMA,
      object_id: objectId,
      operation: localText(options.operation, 120),
      page_url: (before && before.page_url) || localPageUrl(),
      before: localDigest(before),
      after: localDigest(after),
      rerun: rerun.payload
    };
    if (settledProvided) block.settled_after = localDigest(settledAfter);
    if (typeof options.clearTrigger === 'string' && options.clearTrigger.trim()) {
      block.clear_trigger = localText(options.clearTrigger, 40);
    }
    if (typeof options.expectedClear === 'boolean') block.expected_clear = options.expectedClear;
    if (options.expectedSelectionAfter !== undefined) {
      if (!Number.isInteger(options.expectedSelectionAfter) || options.expectedSelectionAfter < 0) {
        throw new TypeError('expectedSelectionAfter必须是非负整数（显式声明的预期选择数）');
      }
      block.expected_selection_after = options.expectedSelectionAfter;
    }
    const unique = Array.from(new Set(uncertainty));
    if (unique.length) block.uncertainty = unique;
    return {
      schema: LOCAL_FIELD_SCHEMA,
      kind: 'selection',
      fieldObservations: [block],
      limitations: [
        '仅只读显式局部范围内的选择控件布尔/计数快照；不点击、不注入事件或业务逻辑、不修改页面/存储/网络',
        '不读取输入值、密码、选项/标签原文；缺失作用域、非稳定快照、对象标识不一致或复跑计数不完整一律保留 uncertainty，不按0、合法清空或已证实处理',
        '清空语义/预期字段/复跑计数只采信宿主显式声明或实测输入，不从页面文案或按钮标识猜测意图'
      ]
    };
  }

  async function observeRuleHintField(options) {
    const snapshot = options.snapshot !== undefined ? options.snapshot : snapshotRuleHintField(options);
    if (!isRecord(snapshot) || snapshot.schema !== LOCAL_SNAPSHOT_SCHEMA || snapshot.kind !== 'rule_hint') {
      throw new TypeError('snapshot必须是本观察器 rule_hint 快照结果');
    }
    const objectId = localObjectId(options, options.scope);
    const uncertainty = Array.isArray(snapshot.uncertainty) ? snapshot.uncertainty.slice() : [];
    if (snapshot.object_id !== objectId) uncertainty.push('snapshot_object_id_mismatch');
    if (options.expectedFields !== undefined) {
      if (!Array.isArray(options.expectedFields)) {
        throw new TypeError('expectedFields必须是字符串数组（来自规则/需求的显式字段清单）');
      }
      const names = [];
      for (const raw of options.expectedFields) {
        if (typeof raw !== 'string') throw new TypeError('expectedFields每项必须是字符串');
        const name = localText(raw, 80);
        if (name && !names.includes(name)) names.push(name);
      }
      snapshot.expected_fields = names;
      const stale = uncertainty.indexOf('expected_fields_not_declared');
      if (stale >= 0) uncertainty.splice(stale, 1);
      if (names.length === 0) uncertainty.push('expected_fields_not_declared');
    }
    const rb = snapshot.readback || {};
    const readback = {
      source: localText(rb.source || '同页DOM只读（非独立通道）', 120),
      independent: false,
      scope: { object_id: objectId },
      fields: rb.fields === undefined ? null : rb.fields
    };
    if (Array.isArray(rb.evidence) && rb.evidence.length) readback.evidence = rb.evidence.slice();
    const hint = snapshot.hint || {};
    const block = {
      kind: 'rule_hint',
      observer: 'browser_observer.js',
      observer_schema: LOCAL_FIELD_SCHEMA,
      object_id: objectId,
      operation: localText(options.operation, 120),
      page_url: snapshot.page_url || localPageUrl(),
      hint_text: hint.text || '',
      hint_source: hint.source || localText(options.hintSource || '页面规则提示（同页只读）', 120),
      expected_fields: Array.isArray(snapshot.expected_fields) ? snapshot.expected_fields.slice() : [],
      readback
    };
    const unique = Array.from(new Set(uncertainty.filter(Boolean)));
    if (unique.length) block.uncertainty = unique;
    return {
      schema: LOCAL_FIELD_SCHEMA,
      kind: 'rule_hint',
      fieldObservations: [block],
      limitations: [
        '仅只读显式局部范围的可见规则提示文本与读回字段（表格式行/标签/显示值）；不读取表单输入值/密码/源码，不点击、不注入业务逻辑',
        '同页DOM读回固定 independent=false，不能当独立通道；缺失作用域/字段、重复字段或输入控件值一律保留 uncertainty 或空值，不猜测意图、不自动判缺陷'
      ]
    };
  }

  async function observeLocalField(options = {}) {
    if (!isRecord(options)) throw new TypeError('options必须是对象');
    if (options.kind === 'selection') return observeSelectionField(options);
    if (options.kind === 'rule_hint') return observeRuleHintField(options);
    throw new TypeError('kind必须是 selection 或 rule_hint');
  }

  const api = { collect, evaluateFacts, emptyAttackSurface, normalizeAttackSurface,
    snapshotLocalField, observeLocalField };
  const isNodeMain = typeof module === 'object' && module !== null && typeof module.exports === 'object' &&
    typeof require === 'function' && require.main === module;
  if (isNodeMain) {
    const argv = typeof process === 'object' && process ? process.argv.slice(2) : [];
    if (argv.includes('--schema-only')) {
      process.stdout.write(JSON.stringify(emptyAttackSurface('schema-only：空样例，只声明六段结构与字段类型'), null, 2) + '\n');
      process.exit(0);
    }
    process.stderr.write('用法: node scripts/browser_observer.js --schema-only\n');
    process.exit(2);
  }
  if (typeof module === 'object' && module !== null && module.exports) module.exports = api;
  return api;
})()
