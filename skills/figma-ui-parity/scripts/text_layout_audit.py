#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文本布局审计（7.46 溢出 / 7.47 行数 / 7.48 隐藏标点 / 7.49 间距 / 7.50 背景层叠）

输入 page.json 由 scripts/collect_page_inventory.js 产出，含：
  texts[]        文本节点（字号、颜色、行高、行数、scrollW/clientW、punctuationOnly）
  overflow[]     水平溢出元素
  hiddenTexts[]  隐藏文本明细
  spacings[]     相邻区块纵向间距
  styleSamples[] 可交互元素完整样式

可选 --design 提供设计侧文本基线，用于判定换行位置与文案差异。

输出 text_layout.json，findings 结构符合 schemas/defect.schema.json。
用法：
  python text_layout_audit.py --page runs/x/page.json --out runs/x/text_layout.json
  python text_layout_audit.py --page runs/x/page.json --design design-model.json --viewport 390 --out runs/x/text_layout.json
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys

# 纯标点：两端允许空白，本体只由标点构成
PUNCT_ONLY = re.compile(r'^[\s，,。.、；;：:！!？?\-—_·…（）()【】\[\]"\'“”‘’]+$')
# 分隔类标点独立成节点最常见的问题来源（引号/括号本身常作为装饰 span，不报）
SEPARATOR = re.compile(r'^[\s，,、；;：:。.]+$')
TRANSPARENT = ('rgba(0, 0, 0, 0)', 'transparent', '')


def load_json(path):
    with io.open(path, encoding='utf-8') as f:
        return json.load(f)


def normalize_text(t):
    """兼容新旧两版 texts 结构。"""
    raw = (t.get('text') or t.get('t') or '').strip()
    rect = t.get('rect') or {}
    x = rect.get('x', t.get('x', 0))
    y = rect.get('y', t.get('y', 0))
    w = rect.get('w', t.get('w', 0))
    h = rect.get('h', 0)
    return {
        'selector': t.get('selector') or '',
        'nth': t.get('nth', 0),
        'text': raw,
        # text 是展示用短文本；textFull 用于与设计文本配对（长段落靠它才配得上）
        'textFull': (t.get('textFull') or raw).strip(),
        'len': t.get('len', len(raw)),
        'rect': {'x': x, 'y': y, 'w': w, 'h': h},
        'fontSize': t.get('fontSize', t.get('fs')) or 0,
        'lineHeight': t.get('lineHeight') or 0,
        'lines': t.get('lines'),
        'scrollW': t.get('scrollW', t.get('w', 0)) or 0,
        'clientW': t.get('clientW', t.get('w', 0)) or 0,
        'punctuationOnly': t.get('punctuationOnly', bool(PUNCT_ONLY.match(raw)) and len(raw) <= 2),
        'parentText': t.get('parentText') or '',
        'color': t.get('color', t.get('c')) or '',
    }


def fingerprint(page, el, dim, viewport):
    raw = '|'.join([
        page or '', (el or {}).get('selector', ''), str((el or {}).get('nth', '')),
        dim, str(viewport or ''),
    ])
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]


def element_of(el):
    rect = (el or {}).get('rect') or {}
    return {
        'selector': (el or {}).get('selector', '') or 'page',
        'nth': int((el or {}).get('nth', 0) or 0),
        'bbox': {
            'x': rect.get('x', 0) or 0, 'y': rect.get('y', 0) or 0,
            'w': rect.get('w', 0) or 0, 'h': rect.get('h', 0) or 0,
        },
    }


def make_finding(page, viewport, dim, severity, confidence, status, symptom,
                 expected, actual, el, category, suggestion=None, delta=None):
    f = {
        'id': 'TL-%s-%s' % (dim.replace('.', ''), fingerprint(page, el, dim, viewport)[:8]),
        'fingerprint': fingerprint(page, el, dim, viewport),
        'dimension': dim,
        'severity': severity,
        'confidence': confidence,
        'status': status,
        'page': page,
        'viewport': viewport,
        'category': category,
        'symptom': symptom,
        'expected': expected,
        'actual': actual,
        'element': element_of(el),
        'reproduction': ['打开页面并滚动到该元素位置', '查看元素文本与容器边界'],
    }
    if suggestion:
        f['suggestion'] = suggestion
    if delta is not None:
        f['delta'] = delta
    return f


def audit_overflow(page, viewport, overflow):
    """7.46 文本与容器溢出 / 裁切

    只对承载可见文案的容器定级为缺陷；纯装饰容器（无文本、靠 overflow-x:hidden
    裁切光晕/示意图）降为待核实，否则每个卡片光晕都会变成一条 P1。
    """
    out = []
    for o in overflow or []:
        sw = o.get('scrollW') or 0
        cw = o.get('clientW') or 0
        if cw <= 0 or sw - cw <= 2:
            continue
        clipped = (o.get('overflowX') or '') in ('hidden', 'clip')
        text = (o.get('text') or '').strip()[:30]
        # nowrap 说明文本被强制单行，超出即真裁切；带绝对定位子元素的容器
        # 横向超出多来自光晕/浮动卡，属设计内裁切，降为待核实。
        nowrap = (o.get('whiteSpace') or '').strip() == 'nowrap'
        decorative = bool(o.get('hasAbsChild')) and not nowrap
        label = '「%s」' % text if text else '该容器'
        if decorative or not text:
            out.append(make_finding(
                page, viewport, '7.46', 'P3', 0.45, 'pending',
                '容器横向超出 %dpx（%s）' % (
                    sw - cw, '含绝对定位装饰' if decorative else '未承载可见文案'),
                '装饰容器允许裁切，但需确认非设计遗漏',
                'scrollWidth=%d > clientWidth=%d，overflow-x=%s' % (sw, cw, o.get('overflowX')),
                o, '7.46|overflow-decor',
                '确认该溢出是否为设计内的光晕/示意图裁切；若容器内应显示内容则需修正',
                delta=sw - cw))
            continue
        if clipped:
            out.append(make_finding(
                page, viewport, '7.46', 'P1', 0.85, 'confirmed',
                '%s内容超出容器宽度并被裁切，右侧文字不可见' % label,
                '文本应在容器内完整换行显示',
                'scrollWidth=%d > clientWidth=%d，overflow-x=%s' % (sw, cw, o.get('overflowX')),
                o, '7.46|overflow-clip',
                '检查 white-space / overflow 设置，改为正常换行或允许横向滚动',
                delta=sw - cw))
        else:
            out.append(make_finding(
                page, viewport, '7.46', 'P2', 0.8, 'confirmed',
                '%s内容超出容器宽度，产生横向溢出' % label,
                '内容不应撑破容器',
                'scrollWidth=%d > clientWidth=%d' % (sw, cw),
                o, '7.46|overflow-x',
                '收紧内边距或调整字号，避免容器横向撑破',
                delta=sw - cw))
    return out


def hidden_separators(hidden_texts):
    """隐藏标点索引：整句（归一化）→ 该句下被隐藏的标点集合。

    单端判定只能看到「这个标点在页面上可见」，看不到「实现方本来就会隐藏它」。
    同页里已经被隐藏的同类标点正是这条现场证据：同一句的标点被隐藏了、这个没有，
    说明是漏隐藏，而不是设计要求该端显示。
    """
    idx = {}
    for h in hidden_texts or []:
        raw = (h.get('text') or '').strip()
        if not raw or not SEPARATOR.match(raw):
            continue
        parent = re.sub(r'\s+', '', h.get('parentText') or '')
        if not parent:
            continue
        idx.setdefault(parent, set()).add(raw)
    return idx


def audit_punctuation(page, viewport, texts, hidden_texts, design=None):
    """7.48 可见的纯标点节点：常是应随端别隐藏却没隐藏的分隔符

    判定口径：只关注分隔类标点（逗号/顿号/分号/冒号/句号）。
    有设计稿时按端别对照——设计稿该端文本里不含这个标点，页面却渲染出来，即为缺陷。
    没有设计稿时降为 pending，因为无法判断该端是否本就该显示；
    但同页已有的「已隐藏标点」可以作为漏隐藏的自证，用来提高置信度。
    """
    out = []
    hidden_sep = hidden_separators(hidden_texts)
    design_blob = ''
    if design:
        parts = []
        for node in design.get('flat') or []:
            if node.get('type') != 'TEXT':
                continue
            parts.append(re.sub(r'\s+', '', (node.get('text') or {}).get('characters') or ''))
        design_blob = ''.join(parts)

    for t in texts:
        raw = t.get('text') or ''
        if not SEPARATOR.match(raw):
            continue
        if t.get('len', 0) == 0:
            continue
        mark = raw.strip()
        parent = re.sub(r'\s+', '', t.get('parentText') or '')
        # 同一句里已有被隐藏的同类标点：实现方本来就会隐藏它，这个漏了
        sibling_hidden = bool(parent) and mark in hidden_sep.get(parent, ())

        # 按句对照，顺序不能反：
        # 1) 设计稿存在「带标点的整句」→ 该端本就有此标点，合理
        # 2) 设计稿只存在「去掉标点的同一句」→ 该端本就不含此标点，页面多出来了
        # 3) 两种都对不上 → 无法判断，降待核实
        # 不能只看「设计稿全文有没有逗号」——正文必然有逗号，等于永远判标题多逗号为合理。
        if design_blob and parent:
            if parent in design_blob:
                continue
            base = parent.replace(mark, '')
            if base and base in design_blob:
                f = make_finding(
                    page, viewport, '7.48', 'P2', 0.9 if sibling_hidden else 0.85, 'confirmed',
                    '「%s」中多出标点「%s」，设计稿该端同一句不含此标点' % (parent[:24], mark),
                    '该端文案与设计稿一致，不含此标点',
                    '设计稿存在「%s」且不含「%s」；页面把该标点渲染成独立可见节点 (%d,%d)' % (
                        base[:24], mark, int(t['rect'].get('x', 0)), int(t['rect'].get('y', 0))),
                    t, '7.48|extra-punctuation',
                    '按端别条件渲染该标点，或在该端样式中隐藏此节点')
                if sibling_hidden:
                    f['symptom'] += '（同句另有一处同类标点已被隐藏，属漏隐藏）'
                    f['evidence'] = [{'type': 'dom', 'result': 'hidden-sibling',
                                      'property': '同句存在被隐藏的同类标点节点'}]
                out.append(f)
                continue

        f = make_finding(
            page, viewport, '7.48', 'P2', 0.75 if sibling_hidden else 0.6, 'pending',
            '页面存在独立可见的分隔标点「%s」' % mark,
            '分隔类标点应按设计在各端分别显示或隐藏',
            '该标点作为独立文本节点可见，位置 (%d,%d)，字号 %s；%s' % (
                int(t['rect'].get('x', 0)), int(t['rect'].get('y', 0)), t.get('fontSize'),
                '同句另有一处同类标点已被隐藏（疑似漏隐藏）' if sibling_hidden else
                ('设计稿未找到同源句子' if (design_blob and parent) else '无设计基准或缺少整句上下文')),
            t, '7.48|punctuation-node',
            '核对设计稿该端是否应隐藏此标点；若应隐藏，补 display:none 或按端别条件渲染')
        if sibling_hidden:
            f['evidence'] = [{'type': 'dom', 'result': 'hidden-sibling',
                              'property': '同句存在被隐藏的同类标点节点'}]
        out.append(f)
    return out


def design_lines(node):
    """设计侧行数。

    Figma 的自动换行不写进 characters（只有硬换行才有 \\n），所以
    「characters.count('\\n') + 1」恒等于 1——拿它跟页面实测行数比，任何折成
    两行以上的段落都会被判成「页面多了一行」。改以设计容器高 / 行高估算为主
    （文本节点高度 = 行数 × lineHeight，估算值接近整数），硬换行数取 max；
    连估算依据都没有时（单段落）不出结论，避免整体误报。
    返回 {'lines': int, 'basis': 'hard'|'estimate'} 或 None（无法判定）。
    """
    text = node.get('text') or {}
    chars = (text.get('characters') or '').strip()
    if not chars:
        return None
    hard = chars.count('\n') + 1
    line_height = text.get('lineHeight')
    lh_px = line_height.get('px') if isinstance(line_height, dict) else line_height
    height = (node.get('rect') or {}).get('h')
    est = None
    try:
        if lh_px and height:
            est = int(round(float(height) / float(lh_px)))
            if est <= 0:
                est = None
    except (TypeError, ValueError):
        est = None
    if est is None:
        # 只有硬换行可依据：单段落无法区分「设计就是一行」与「设计自动换行但
        # 估算不可用」，出结论必然误报，直接放弃。
        return {'lines': hard, 'basis': 'hard'} if hard > 1 else None
    if hard >= est:
        return {'lines': hard, 'basis': 'hard'}
    return {'lines': est, 'basis': 'estimate'}


def match_design_text(dmap, page_text):
    """页面文本 → 设计侧行数信息。

    采集侧对页面文本做了长度截断（text 80 / textFull 400 字符），长段落与设计
    文本做等值比较必然配不上，而这恰恰是最需要判换行的对象。因此等值不中时
    退到前缀匹配，且只在唯一命中时采用——多命中说明前缀区分度不足，宁可不判。
    """
    key = re.sub(r'\s+', '', page_text or '')
    if not key:
        return None
    if key in dmap:
        return dmap[key]
    hits = [v for k, v in dmap.items() if k.startswith(key)]
    return hits[0] if len(hits) == 1 else None


def audit_lines(page, viewport, texts, design):
    """7.47 行数与设计断行位置"""
    if not design:
        return []
    dmap = {}
    for node in design.get('flat') or []:
        if node.get('type') != 'TEXT' or node.get('visible') is False:
            continue
        chars = ((node.get('text') or {}).get('characters') or '').strip()
        if not chars:
            continue
        info = design_lines(node)
        if info is None:
            continue
        dmap[re.sub(r'\s+', '', chars)] = info

    out = []
    for t in texts:
        d = match_design_text(dmap, t.get('textFull') or t['text'])
        if d is None:
            continue
        actual_lines = t.get('lines')
        if actual_lines is None or actual_lines <= 0:
            continue
        if actual_lines != d['lines']:
            out.append(make_finding(
                page, viewport, '7.47', 'P2', 0.7 if d['basis'] == 'hard' else 0.6, 'confirmed',
                '文案「%s」实际 %d 行，设计稿 %d 行，断行位置不一致' % (
                    t['text'][:24], actual_lines, d['lines']),
                '断行与设计稿一致（%d 行，%s）' % (
                    d['lines'], '硬换行' if d['basis'] == 'hard' else '按容器高与行高估算'),
                '实测 %d 行，容器宽 %d' % (actual_lines, t.get('clientW', 0)),
                t, '7.47|line-break',
                '对照设计稿调整容器宽度或字号，使断行位置一致',
                delta=actual_lines - d['lines']))
    return out


def audit_spacing(page, viewport, spacings):
    """7.49 区块间距：重叠与异常留白"""
    out = []
    for s in spacings or []:
        try:
            gap = int(s.get('gap'))
        except (TypeError, ValueError):
            continue
        prev = (s.get('prev') or '')[:34]
        nxt = (s.get('next') or '')[:34]
        el = {'selector': nxt or prev, 'nth': 0, 'rect': {'x': 0, 'y': s.get('nextTop', 0), 'w': 0, 'h': 0}}
        if gap < -2:
            out.append(make_finding(
                page, viewport, '7.49', 'P1', 0.85, 'confirmed',
                '相邻区块纵向重叠 %dpx，内容可能被压住' % abs(gap),
                '相邻区块不应重叠',
                '%s 底部与 %s 顶部相差 %dpx' % (prev, nxt, gap),
                el, '7.49|overlap',
                '检查 margin 负值与绝对定位，恢复正常文档流间距',
                delta=gap))
        elif gap > 200:
            out.append(make_finding(
                page, viewport, '7.49', 'P3', 0.55, 'pending',
                '相邻区块之间留白 %dpx，明显偏大' % gap,
                '留白应与设计稿的区块间距一致',
                '%s 与 %s 间距 %dpx' % (prev, nxt, gap),
                el, '7.49|large-gap',
                '核对设计稿该处间距；若实现偏大则收紧，若是设计留白则记入已确认偏差',
                delta=gap))
    return out


def audit_background(page, viewport, style_samples):
    """7.50 背景层叠：多层渐变或多背景叠加，容易渲染出「底色重叠」

    单列维度而不并进 7.1：7.1 是「页面 vs 设计稿的静态样式清单比对」，产物是
    styleDiffs.json；本条只看页面自身渲染了几层背景，不需要设计稿。两者的证据
    来源与未执行原因都不同，混在一个编号里会让「7.1 已执行」遮住另一半没跑。

    background-clip:text 的元素是把渐变当文字色用（渐变标题），
    必须排除，否则每个渐变标题都会被误报成背景重叠。
    """
    out = []
    for s in style_samples or []:
        clip = (s.get('backgroundClip') or '').lower()
        if 'text' in clip:
            continue
        bgimg = (s.get('backgroundImage') or 'none')
        bgcolor = (s.get('backgroundColor') or '')
        gradients = bgimg.count('gradient') if bgimg != 'none' else 0
        has_color = bgcolor.strip() not in TRANSPARENT
        if gradients >= 2:
            out.append(make_finding(
                page, viewport, '7.50', 'P2', 0.6, 'pending',
                '「%s」叠加了 %d 层渐变背景' % ((s.get('text') or '')[:20], gradients),
                '按钮背景层数与设计稿一致',
                'background-image 含 %d 层 gradient' % gradients,
                s, '7.50|background-layers',
                '核对设计稿按钮背景是否为单层；多层叠加易出现底色偏色或重叠'))
        elif gradients >= 1 and has_color:
            out.append(make_finding(
                page, viewport, '7.50', 'P3', 0.5, 'pending',
                '「%s」同时设置背景色与背景图' % ((s.get('text') or '')[:20]),
                '背景色与背景图不应同时参与渲染',
                'backgroundColor=%s 且 backgroundImage 含 gradient' % bgcolor,
                s, '7.50|background-mix',
                '确认是否需保留底层背景色；不需要时置为 transparent'))
    return out


def main():
    ap = argparse.ArgumentParser(description='文本布局审计')
    ap.add_argument('--page', required=True, help='collect_page_inventory.js 产出的 page.json')
    ap.add_argument('--design', help='可选，设计模型 JSON（含 flat[].text.characters）')
    ap.add_argument('--viewport', default='', help='视口标识，如 1440 / 390')
    ap.add_argument('--out', required=True, help='输出 text_layout.json')
    args = ap.parse_args()

    page_data = load_json(args.page)
    design = load_json(args.design) if args.design else None
    page_url = page_data.get('url') or ''
    viewport = args.viewport or page_data.get('viewport', {}).get('w') or ''

    texts = [normalize_text(t) for t in (page_data.get('texts') or [])]
    hidden_texts = page_data.get('hiddenTexts') or []
    overflow = page_data.get('overflow') or []
    spacings = page_data.get('spacings') or []
    style_samples = page_data.get('styleSamples') or []

    findings = []
    findings += audit_overflow(page_url, viewport, overflow)
    findings += audit_punctuation(page_url, viewport, texts, hidden_texts, design)
    findings += audit_lines(page_url, viewport, texts, design)
    findings += audit_spacing(page_url, viewport, spacings)
    findings += audit_background(page_url, viewport, style_samples)

    summary = {
        'texts': len(texts),
        'overflow': len(overflow),
        'hiddenTexts': len(hidden_texts),
        'spacings': len(spacings),
        'styleSamples': len(style_samples),
        'findings': len(findings),
        'confirmed': len([f for f in findings if f['status'] == 'confirmed']),
        'pending': len([f for f in findings if f['status'] == 'pending']),
        'designProvided': bool(design),
    }

    out = {
        'schema': 'text-layout/1',
        'page': page_url,
        'viewport': viewport,
        'summary': summary,
        'findings': findings,
    }

    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    with io.open(args.out, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
