/*
 * run_journeys.cjs 纯函数冒烟：链接候选判定 / 有界规划 / 步骤判定。
 * 这些函数决定"走哪些链接"与"记什么缺陷"，必须在无浏览器环境下锁死。
 * 退出码 0 = 全过。
 */
const driver = require('../node/run_journeys.cjs');

let pass = 0;
let fail = 0;
function check(name, ok, detail) {
  if (ok) { pass += 1; console.log('[PASS] ' + name); }
  else { fail += 1; console.log('[FAIL] ' + name + (detail ? ' — ' + detail : '')); }
}

const { isCandidateLink, planVisits, stepFinding, looksLikeLogin, resolveUrl } = driver;
const BASE = 'https://example.test/list?tab=all';

/* ---- isCandidateLink ---- */
let r = isCandidateLink('/detail/1', BASE, {});
check('同源相对链接通过', r.ok === true && r.url === 'https://example.test/detail/1', JSON.stringify(r));

r = isCandidateLink('https://other.test/x', BASE, {});
check('跨源链接默认跳过', r.ok === false && r.reason.indexOf('跨源') !== -1, JSON.stringify(r));

r = isCandidateLink('https://other.test/x', BASE, { allowCrossOrigin: true });
check('allowCrossOrigin 时跨源放行', r.ok === true, JSON.stringify(r));

r = isCandidateLink('javascript:void(0)', BASE, {});
check('javascript: 协议跳过', r.ok === false, JSON.stringify(r));

r = isCandidateLink('mailto:a@b.c', BASE, {});
check('mailto: 跳过', r.ok === false, JSON.stringify(r));

r = isCandidateLink('/user/delete?id=1', BASE, {});
check('危险词链接跳过（delete）', r.ok === false && r.reason.indexOf('危险词') !== -1, JSON.stringify(r));

r = isCandidateLink('/account/logout', BASE, {});
check('危险词链接跳过（logout）', r.ok === false, JSON.stringify(r));

r = isCandidateLink('/files/report.pdf', BASE, {});
check('下载类资源跳过（.pdf）', r.ok === false && r.reason.indexOf('下载') !== -1, JSON.stringify(r));

r = isCandidateLink('/files/report.pdf?token=1', BASE, {});
check('带 query 的下载资源也跳过', r.ok === false, JSON.stringify(r));

r = isCandidateLink('#section-2', BASE, {});
check('同页锚点跳过', r.ok === false && r.reason.indexOf('锚点') !== -1, JSON.stringify(r));

r = isCandidateLink('/list?tab=done', BASE, {});
check('同页不同 query 算跨页（放行）', r.ok === true, JSON.stringify(r));

r = isCandidateLink('', BASE, {});
check('空 href 跳过', r.ok === false, JSON.stringify(r));

/* ---- planVisits ---- */
const links = [
  { ok: true, url: 'https://example.test/a' },
  { ok: true, url: 'https://example.test/a' },   // 重复
  { ok: false, url: 'https://example.test/b' },  // 不合格
  { ok: true, url: 'https://example.test/c' },
  { ok: true, url: 'https://example.test/d' },
];
let plan = planVisits(links, 10);
check('planVisits 去重+滤掉不合格',
  plan.length === 3 && plan[0].url.endsWith('/a') && plan[1].url.endsWith('/c') && plan[2].url.endsWith('/d'),
  JSON.stringify(plan.map(x => x.url)));
plan = planVisits(links, 1);
check('planVisits 受 maxLinks 约束', plan.length === 1);
plan = planVisits(null, 5);
check('planVisits 空输入不炸', plan.length === 0);

// 回归（v4.15.0 e2e 抓到）：extractLinks 产出的链接没有 ok 字段，只有 url——
// planVisits 曾因要求 l.ok 把真实链接全滤掉（生产/消费字段契约错配，旅程 steps 全空）。
const extractShaped = [
  { url: 'https://example.test/x', href: 'x.html', visible: true, text: 'X', target: '' },
  { url: 'https://example.test/y', href: 'y.html', visible: true, text: 'Y', target: '' },
];
plan = planVisits(extractShaped, 10);
check('planVisits 吃 extractLinks 形状（无 ok 字段）', plan.length === 2, JSON.stringify(plan.map(x => x.url)));

plan = planVisits([{ ok: false, url: 'https://example.test/z' }], 10);
check('planVisits 显式 ok=false 仍跳过', plan.length === 0);

/* ---- stepFinding ---- */
let f = stepFinding({ docStatus: 500, landedChars: 300, url: 'https://example.test/x' });
check('落地 5xx → confirmed P1', f.length === 1 && f[0].status === 'confirmed' && f[0].severityHint === 'P1' && f[0].dimension === '7.39', JSON.stringify(f).slice(0, 160));

f = stepFinding({ docStatus: 404, landedChars: 300, url: 'https://example.test/x' });
check('落地 404 → confirmed P1', f.length === 1 && f[0].property === 'journey-doc-error', JSON.stringify(f).slice(0, 160));

f = stepFinding({ docStatus: 200, landedChars: 8, url: 'https://example.test/x' });
check('落地近空白 → confirmed P1', f.length === 1 && f[0].property === 'journey-landing-blank', JSON.stringify(f).slice(0, 160));

f = stepFinding({ noop: true, fromUrl: 'https://example.test/list', href: '/detail/9' });
check('链接点击无反应 → pending', f.length === 1 && f[0].status === 'pending' && f[0].property === 'journey-link-noop', JSON.stringify(f).slice(0, 160));

f = stepFinding({ loginRedirect: true, fromUrl: 'https://example.test/list', url: 'https://example.test/login?next=/list' });
check('中途弹登录 → pending', f.length === 1 && f[0].status === 'pending' && f[0].property === 'journey-login-redirect', JSON.stringify(f).slice(0, 160));

f = stepFinding({ backBroken: true, backUrl: 'https://example.test/list', backChars: 5 });
check('返回后空白 → confirmed P1', f.length === 1 && f[0].property === 'journey-back-broken', JSON.stringify(f).slice(0, 160));

f = stepFinding({ docStatus: 200, landedChars: 680, url: 'https://example.test/ok' });
check('健康步骤不误报', f.length === 0, JSON.stringify(f).slice(0, 160));

f = stepFinding({});
check('空步骤不炸不误报', f.length === 0);

/* ---- looksLikeLogin ---- */
check('login URL 识别', looksLikeLogin('https://example.test/login?next=/x') === true);
check('passport URL 识别', looksLikeLogin('https://passport.example.test/') === true);
check('正常 URL 不误判', looksLikeLogin('https://example.test/list') === false);

// 回归（v4.17.0 审查抓到）：原先按子串找 '/auth'，把 /author/list、/authors 这类
// 正常业务页判成登录页 → 用户在自己的作者管理页被报"登录态丢失"（假阳性）。
check('/author/list 不判登录页（回归）', looksLikeLogin('https://example.test/author/list') === false);
check('/authors 不判登录页（回归）', looksLikeLogin('https://example.test/authors') === false);
check('/authorize 段仍判登录（OAuth 授权页）', looksLikeLogin('https://example.test/authorize') === true);
check('OAuth 回调不判登录页', looksLikeLogin('https://example.test/oauth/callback') === false);
check('sso 子域判登录', looksLikeLogin('https://sso.example.test/x') === true);
check('相对地址 login 也识别', looksLikeLogin('/user/login') === true);

/* ---- resolveUrl ---- */
check('resolveUrl 解析相对路径', resolveUrl('/a/b', BASE) === 'https://example.test/a/b');
check('resolveUrl 拒绝 javascript:', resolveUrl('javascript:void(0)', BASE) === null);

/* ---- 【F12】运行期缺陷去重键：同维度不同缺陷不得折叠，同缺陷多路径应折叠 ---- */
{
  const { dedupeKey } = driver;
  const f = (dim, prop, raw) => ({ dimension: dim, property: prop, raw });
  const differ = (a, b) => dedupeKey(a) !== dedupeKey(b);

  check('7.35 两个不同 JS 错误不得折叠',
    differ(f('7.35', 'js-error', { kind: 'js-error', text: 'TypeError: x' }),
           f('7.35', 'js-error', { kind: 'js-error', text: 'ReferenceError: y' })));
  check('7.36 同页不同失败码不得折叠',
    differ(f('7.36', 'net', { method: 'POST', url: '/s', status: 404 }),
           f('7.36', 'net', { method: 'POST', url: '/s', status: 500 })));
  check('7.37 不同签名不得折叠',
    differ(f('7.37', 'dup', { signature: 'POST /a' }), f('7.37', 'dup', { signature: 'POST /b' })));
  check('7.38 不同遮挡目标不得折叠',
    differ(f('7.38', 'overlay', { target: '.a' }), f('7.38', 'overlay', { target: '.b' })));
  check('同一缺陷经多路径到达应折叠（occurrences 累加）',
    !differ(f('7.35', 'js-error', { kind: 'js-error', text: 'E' }),
            f('7.35', 'js-error', { kind: 'js-error', text: 'E' })));
  check('不同维度永不折叠',
    differ(f('7.35', 'js-error', { kind: 'js-error', text: 'E' }),
           f('7.36', 'js-error', { kind: 'js-error', text: 'E' })));
}

/* ---- 动作窗口：collectRuntime 透传 + runtimeWindowSummary 计数口径 ----
 * 首败（92adbbd，实跑见 .eval-runs/window-fix-92adbbd/firstfail/）：collectRuntime
 * 漏传采集器 windowFindings 列表，runtimeWindow.windowFindings 恒 0——窗口内
 * 1 条标记错误被记成空窗，且与采集不可用不可区分。 */
{
  const { collectRuntime, runtimeWindowSummary, runtimeValid } = driver;
  const fakePage = (evaluateImpl) => ({ evaluate: evaluateImpl });

  (async () => {
    // 有效采集：windowFindings 列表原样透传
    const withWin = await collectRuntime(fakePage(() => JSON.stringify({
      findings: [{ dimension: '7.35' }],
      windowFindings: [{ dimension: '7.35', raw: { text: 'liheng-window-audit-marked-error-001' } }],
      hooksInstalled: true, interactionsObserved: 1,
      sinceLastRead: { errors: 1, requests: 1 },
      cursor: { errors: 1, requests: 1 },
      newEvents: { errors: [{ kind: 'js-error' }], requests: [] },
    })));
    check('collectRuntime 透传 windowFindings 列表',
      Array.isArray(withWin.windowFindings) && withWin.windowFindings.length === 1,
      JSON.stringify(withWin.windowFindings));
    check('runtimeWindowSummary 有效窗口计数=实际列表长度',
      runtimeWindowSummary(withWin).windowFindings === 1
        && runtimeWindowSummary(withWin).newEvents.errors === 1
        && runtimeWindowSummary(withWin).newEvents.requests === 0,
      JSON.stringify(runtimeWindowSummary(withWin)));

    // 有效空窗：列表为空 → 0（不是 null）
    const emptyWin = await collectRuntime(fakePage(() => JSON.stringify({
      findings: [], windowFindings: [], hooksInstalled: true, interactionsObserved: 1,
      cursor: { errors: 0, requests: 2 }, newEvents: { errors: [], requests: [] },
    })));
    check('有效空窗 windowFindings=0',
      runtimeWindowSummary(emptyWin).windowFindings === 0,
      JSON.stringify(runtimeWindowSummary(emptyWin)));

    // 钩子未装：采集器不带 windowFindings 字段 → null（不可用，不与空窗混淆）
    const noHook = await collectRuntime(fakePage(() => JSON.stringify({
      findings: [], hooksInstalled: false, interactionsObserved: 0,
    })));
    check('钩子未装（缺字段）windowFindings=null',
      noHook.windowFindings === null && runtimeWindowSummary(noHook).windowFindings === null,
      JSON.stringify(runtimeWindowSummary(noHook)));

    // 采集器自身错误状态透传：不得把报错的空结果伪装成有效采集。
    // interactionsObserved=1 让 collectError 成为唯一可致无效的因素——
    // 否则该对象本就因「一次交互都没观测到」判无效，断言恒真、守护不到此行为。
    const collectorErr = await collectRuntime(fakePage(() => JSON.stringify({
      findings: [], hooksInstalled: true, interactionsObserved: 1, collectError: 'install-phase-failed',
    })));
    check('collectRuntime 透传采集器 collectError',
      collectorErr.collectError === 'install-phase-failed',
      JSON.stringify(collectorErr));
    check('runtimeValid：仅 collectError 非空即判无效（其余条件均满足）',
      runtimeValid(collectorErr) === false
        && runtimeValid({ hooksInstalled: true, interactionsObserved: 1, collectError: null }) === true,
      JSON.stringify({ collectorErr: runtimeValid(collectorErr) }));

    // evaluate 抛错：windowFindings=null + collectError 留因（catch 分支）
    const threw = await collectRuntime(fakePage(() => { throw new Error('context destroyed'); }));
    check('evaluate 抛错 → windowFindings=null 且 collectError 留因',
      threw.windowFindings === null && threw.collectError.indexOf('context destroyed') !== -1
        && threw.findings.length === 0,
      JSON.stringify(threw));

    // noop（未导航）：无字段 → null
    check('noop 落地（无字段）windowFindings=null',
      runtimeWindowSummary({ hooksInstalled: false, collectError: 'noop-未导航' }).windowFindings === null);
  })().then(() => {
    console.log('----');
    console.log('pass=' + pass + ' fail=' + fail);
    process.exit(fail ? 1 : 0);
  }, (e) => { console.log('[FAIL] collectRuntime 异步用例异常: ' + e); process.exit(1); });
}
