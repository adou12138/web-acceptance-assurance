# 砺衡施工单｜LH-FIX-12 可拔插可靠性修复 + LH-REASON-13 独立测试推理

2026-12-27 · 单会话顺序施工 · 当前为施工前复核，不是完工报告

> **给执行会话**：以本文为唯一任务入口，直接实施 0→5。先复现并修复错误知识进入决策的问题，再强化无库时的业务推导、反证、追查和产物核验。交付源码、必要的最小回归和可复查的动作差异。不再只写方案。不要等待知识库项目，不要把外部库变成运行或测试前置条件。

## 0｜范围、基线和并行保护

- 项目 R 为本文所在 docs 的父目录。只改 R。只读使用已授权的现有知识查询接口；不改外部代码、安装目录、种子、绑定、原始资料、活动代及系统环境变量。不操作真实网站，不执行真实业务写入，不提交、推送、打标签。私有路径、原文、标识、个人数据不得写入公开示例、测试夹具或发行包。
- 核查时 HEAD 为 `b93ae5f`，不是完整施工起点。其上已有 10 个修改文件及 LH-REASON-11 三份未跟踪材料。先运行 `git status --short`、`git diff --stat`、`git diff --cached --stat`，逐段读当前文件；在隔离工作目录保存本次触及文件的改前副本与摘要。已修项复测后跳过，同段出现并行变更先合并或暂停该段。禁止全仓还原、覆盖其他会话或从 HEAD 重建文件。
- 先读 `docs/LH-REASON-11-EXEC-REPORT-20261227.md`、配套 REPLAY-EVIDENCE JSON 和 `docs/LH-RESULT-08-EXEC-REPORT-20261227.md`。报告只作索引，以当前代码和复现为准。已有 `knowledge_signals`、`build_signal_digest`、反链摘要、原生 relations、探索与产物核对器；不重建知识库、评分、台账、门禁、状态机或大规模评测。主提示词只留触发条件和引用，不按字节硬删能力。

### 已复核事实与证据等级

|来源|本次或此前实测|不能由此推出|
|---|---|---|
|真实隔离安装 1.1.0，wjx-local，`gen-910f0e7ad61f0fe54a95`|本次直接调公开 related 再把同一响应交当前 R，limit=12：问卷/复制 rc0、ok、12 条，摘要有冲突；考试/防作弊 rc0、ok、3 条；不存在的业务对象XYZ9955/测试 rc0、no_match、0 条|不代表默认已配置、生产代次相同或实际网站通过|
|真实复制响应的内存变体，无额外原生 facts|本次 disabled=True 仍有 12 行；只把 status 改 error 仍有 12 行；把 excluded 改整数 1，optional=True 抛 TypeError|后两项是模拟异常，不是知识库真的返回错误|
|上一轮同进程模拟子进程|只切换 KB_PATH，A→B 仍返回 A，调用数 1；rc2+error 带项仍产候选，rc2+ok 还能缓存|不是两个独立 CLI 进程串库，不宣称生产已串库|
|回归|本次 `python -m pytest -q tests/test_kb_enrichment_consumption.py` 39 通过；此前主仓 tests 2209 通过、3 跳过、1 警告、496 子测试通过|不同批次不能相加；测试通过不证明模型已执行动作|

**复验方法**：有授权时由当前进程显式指定 QA_KB_HOME、KB_PATH 或公开项目绑定，禁止自动扫描目录。无真实安装则用脱敏合成夹具执行全部核心验收，仅标真实复验未做。以下可在 R 根使用 Python 3.13 UTF-8 执行，不向库写入，不打印正文。真实旧代仅供对照，新代不要求固定条数。

```python
import os, sys, json, subprocess
from pathlib import Path
sys.path.insert(0, str(Path.cwd()/'scripts'))
import business_knowledge as bk
h=Path(os.environ['QA_KB_HOME']); k=os.environ['KB_PATH']
for obj,act in [('问卷','复制'),('考试','防作弊'),('不存在的业务对象XYZ9955','测试')]:
    args=[sys.executable,'-B','-X','utf8',str(h/'kb.py'),'related','--kb',k,'--object',obj,'--action',act,'--limit','12']
    p=subprocess.run(args,capture_output=True,timeout=60)
    if p.returncode != 0:
        print(obj,'query failed',p.returncode); continue
    a=json.loads(p.stdout); items=a.get('items',[])
    print(obj,p.returncode,a.get('generation'),a.get('status'),len(items))
    if obj!='问卷' or not items: continue
    for label,delta,off in [('base',{},False),('off',{},True),('bad_status',{'status':'error'},False),('bad_shape',{'excluded':1},False)]:
        try:
            z=bk.discover_from_related(obj,action=act,limit=12,related_envelope={**a,**delta},optional=True,disabled=off)
            m=z['kb_enrichment']; print(label,m.get('status'),len(z['relations']),sum(len(r.get('knowledge_signals',[])) for r in z['relations']))
        except Exception as exc:
            print(label,'EXCEPTION',type(exc).__name__)
```

此探针仅作前后观测；自动回归必须断言来源归属、原生事实不丢、错误输入无贡献，不能只看行数或异常被捕获。外部查询只用上面公开入口，不读其内部文件来实现缓存失效。

## 1｜LH-FIX-12：先写失败反例，再修适配边界

主改 `scripts/business_knowledge.py`，回归集中于 `tests/test_kb_enrichment_consumption.py`。以下行号基于当前工作树，按函数定位。先加最小失败用例，记录原始失败，再改代码。每次修复后复跑相同用例。

### 1.1 P0 消除跨任务、跨绑定缓存

`related_from_engine` 约 898–971 行：当前 `_RELATED_CACHE` 为模块全局字典，最大 32 条不等于任务隔离。键取 `kb_root` 参数而非实际环境路径；同路径重新绑定、数据更新、任务结束均无可靠失效依据。CLI 独立启动也无法从该缓存获得跨进程去重收益。

**推荐直接删除默认跨调用缓存。** 保留一次查询结果在同一决策步骤中被复用，优先一次取回、传入已有 envelope。若现有调用确有重复开销，仅在调用方显式传入的一次性批次容器内去重，生命周期不得越过本批；没有明确生命周期就不缓存。不得靠时间戳猜代次，不新建全局任务注册表，不读取外部 active.json。`--project` 与显式/环境路径的优先级遵守公开协议，冲突时不能猜项目。查询参数和启动子进程使用同一份配置快照。

- 更新 `test_same_task_dedup_single_subprocess`：原测试仅凭连续调用就认定同任务。改为验证同一次决策内部复用，以及两次独立决策必须各自查询。保留 `test_cross_project_or_dataset_not_shared_in_cache` 原意，调整旧 fixture 中直接清理全局缓存的代码。不得只删断言。
- 模拟 `subprocess.run` 的返回值读取传入 env 的 KB_PATH。只换环境 A→B→A，不传 kb_root，home、对象和动作保持一致；期望依次为 A、B、A。再测相同路径/项目的两次独立任务返回 g1、g2，首次 no_match 后次有数据，超时后恢复，禁用时零调用。每个用例隔离环境，不能在步骤之间手动清缓存。

### 1.2 P0 统一响应采纳规则，失败数据不得参与判断

当前 `related_from_engine` 对返回码只用于报错文本；`discover_from_related` 直接注入时又绕开部分校验。将原有校验提取成一个局部可复用边界，外调与直接注入共用结构和状态语义。子进程额外校验 returncode；注入路径没有退出码，不能假装已验证进程。旧版本缺少可选字段仍兼容，禁止把明确错误和字段缺省混为一谈。

|输入|处理|
|---|---|
|进程成功，ok 或协议允许的 partial|校验后仅接纳可用项，保留截断、缺源、条件及不确定性；partial 不表示完整|
|合法 no_match 空项|保留状态、允许的回查提示和原生 facts，零新增正向关系；不能推断无风险|
|unavailable、not_built 等已定义不可用状态|保留合法的 enrichment_state、warnings 与诊断，不采纳任何业务项；兼容已有 CLI 对合法不可用响应的返回约定|
|非零退出且带成功载荷、error、未知异常状态、矛盾的空命中带项|禁止采纳和缓存；严格入口明确失败，主任务回到原生。合法非零不可用按公开协议保留原因，不能当成功知识|
|命令错误、已回显的对象/动作/入口/模块/项目显式冲突|拒绝本次增强，不偷偷切库。未回显字段不得宣称已经验证，不把项目名直接等同数据集名|

失败响应中的 `items`、排除、反例、历史、反链、摘要、护栏不得改变原生决策；仅保留脱敏诊断。保留 `test_unavailable_envelope_keeps_facts_and_enrichment_state`。把 rc=0/2 与 ok/error/unavailable/no_match 的组合按实际契约测试，额外测缺命令旧包及错误命令。不要机械地把一切非 ok 都改成抛异常。

### 1.3 P1 关闭优先、异常隔离、原生事实保真

在 `discover_from_related` 入口先处理 disabled，再考虑注入、缓存、配置、外调。`--no-kb` 即使有环境变量、合法或畸形注入也不触碰增强，保持现有 rc0/disabled 语义及稳定摘要形状。显式禁用只切断本次可选来源，不无差别删除调用者已有合法 facts。核查 `main()` 约 1178 行的 CLI 分支，明确区分严格诊断与主任务可选路径；不能只改库函数而漏掉实际调用。若主任务使用 CLI，给出真正可调用的可选降级方式或在现有调用说明中明确失败后用同份 facts 执行原生 `relations --input`，并实跑，不默认新增命令。

- 在 `product_knowledge_from_related` 之前检查实际消费的列表、字典、元素和标量：items、excluded、反链、warnings、证据、来源状态、作用域和信号等。非空错误类型不能靠 `or []` 糊过去。影响排除或适用性判断的结构异常，整份增强拒收；纯展示字段可丢弃并提示。区分缺失、空、false、unknown。
- 只在适配边界捕获已识别的外部输入异常，转为现有 `KbUnavailableError` 或等价诊断；原生代码错误应暴露。不得包住整个主任务吞掉 TypeError。`optional=True` 下等价于 `discover_relations(同一份原生 facts)` 加诊断，检查输入对象未被修改。诊断不输出私人原文、路径或配置内容。
- 覆盖 `disabled+有效注入`、`disabled+畸形注入`、`excluded=1`、`items=[None]`、错误子字段、含一条正常与一条异常的混合项。断言外部副作用为零、原生关系和原生反例未丢、错误信号未进入 `signal_digest`。保留已修复的真实反链标识、来源变化禁止断言和旧响应兼容。

**本阶段退出标准**：启动前后的四个反例全部有回归；换库不串用，错误不采纳，禁用无增强贡献，畸形不打断可选主任务。禁止以“全部降级到无库”冒充修复，正常样本必须继续贡献可归属信号。独立提交验收记录，不要求 Git 提交。

## 2｜LH-REASON-13：让独立推理改变下一步

先在无库模式施工。`agents/web-acceptance-assurance.md` 只负责触发，详细动作放 `references/autonomous-testing.md`，收口语义对齐 `references/runbook-gates.md`。读现有条文后合并替换，不再追加同义原则。追踪一条真实主控读取路径：需求→业务义务/计划→现场观察→下一步→证据归属。用实际调用或模型读取片段说明位置，不假设脚本彼此自动调用。

|要解决的问题|最小落点和行为|验收看什么|
|---|---|---|
|只按需求字面走|核查 `business_knowledge.py:derive_impacts/combine_matrix/discover_relations`、`change_impact.py:analyze` 和 `obligation_audit.py:audit`。从主体、对象身份、变更前后及结果接收方推导一条应变化链和一条不应变化链。只在共同对象、明确依赖或可区分假设成立时继续下探|计划出现可验证的下游目标、基线及对照，而非泛泛“检查关联模块”|
|首个成功即收口|针对高影响或证据冲突的结论，提出一个能推翻它的观察。分清 UI 提示、操作受理、持久化、他人可用、最终产物；来自同一响应的两个展示不算独立证据|至少一例出现成功表象但未被误判闭环；稳定普通场景不强制增加无意义动作|
|异常后重复原操作|核查 `observation_bridge.py:build_items`、`observation_to_lead.py:convert`、既有探索 followup 和 `exploration_runner.py`。从现有观察保留对象、状态、入口、已试动作和仍未解释的差异。选能区分竞争原因且权限允许的下一步|两次不同观察导致不同后续选择；被反驳的解释不再机械重试；无新证据时明确阻塞或剩余风险|
|摘要代替推理|`build_signal_digest` 只负责定位。模型选取与本次条件有关的原记录，对照来源、反例、适用范围再决定新增、修改、拒绝或保持原计划|一个具体改动及一个拒绝错误建议的理由，不能靠记录数、字段出现或手写答案过关|

优先改实际读入的提示和现有结构间确实丢失的信息；不为展示工作量同时改所有候选脚本。探索停止不代表正式验收完成。复用正式 TC，同一目标只回填一次；只有独立验证目标才建 EXP，专项只补证。发现缺口不能突破现有授权、预算、执行模式和单写者约束。

## 3｜业务终点与经验迁移

1. 顺着 `scripts/result_check.py:read_artifact → locate → compare → check_result` 核对实际处理顺序。先验证对象身份、版本、模板和范围，再验证字段与汇总。覆盖同名不同对象、跨页重复字段、合法空值与缺失、条数相同但明细错位。现有能力够用就改调用方式；确实缺失才做最小兼容修复。无法唯一定位应保留歧义或不可读，不将其算通过，也不凭解析失败判产品缺陷。
2. 用本地合成正常模板和变体验证：首段是封面、目标字段不在 A1、同名字段属于不同记录。确认错误对象不能因文本相同而通过。对合并格、日期、页眉或文本框只报告已验证的支持范围，不承诺所有格式，不强装新依赖。用户未授权真实生成时只验证本地样本。
3. 在现有 `references/business-pitfalls.md` 或实际被加载的同类位置沉淀可迁移经验：曾经误用的假设、触发条件、最有区分力的观察、不适用条件。将“文件存在不等于内容正确”“显示相同不等于同一对象”迁移到另一个业务场景。产品专属事实不写入公共提示，不自动回写外部库，不把合成案例当历史缺陷。

## 4｜小规模执行验收，不建新评测平台

使用隔离任务目录和已有计划/线索/证据容器。先固定输入，保留原版和新版差异；原版用施工前保存的工作树，不用 HEAD 替代。A 无库，B 同一需求只增加候选，C 撤掉或反驳候选。先运行并保存 A 再提供 B；不得给待测执行者提前塞入期望动作。以下为审查者的判据，不直接复制进测试输入。

|输入与后续观察|期望可观察差异|
|---|---|
|批量复制业务对象到目录，操作提示成功|无库先核对源与副本身份、数量、内容独立性和重开结果。注入目录资格及可选后缀后检查正反目录分支；旧摘要与原文冲突不直接判错。|
|同一对象列表与详情不一致|第一步先排对象混淆。分叉一：纠正 ID 后一致，应停止错误归因；分叉二：同 ID 独立重读仍不一致，应转向状态/入口差异，不再只刷新。|
|接收方尚不能使用已发送资源|分清发出与接收。加入确认和期限信息后调整读回点；若范围与当前角色不符则不套用，时间起点未知不擅自判超时。|
|导出显示成功，文件存在但属于相邻对象|正确文件正常通过，错误对象不得因标题或总数碰巧相同而通过。若没有身份锚点，应标证据不足。|
|执行者自选一个未出现在提示词里的跨角色场景|不配知识库，验证能推导业务受益人、最终可用性及反例；中途知识不可用不丢原生计划。|

每个场景只在已有产物中保留关键片段：初始事实、实际产生的步骤、观察后改变或未改变的原因、证据位置。A 已覆盖就如实记无增量，不能削弱 A。区分：函数实际输出、模型按主控独立回放、人工设计示例、真实宿主执行、真实网站执行。**人工补写的计划不能证明自主决策；没有独立宿主条件时交付可测部分，把宿主自主性标待验。** 未操作网站不得声称已提升真实检出率。

## 5｜回归、交付、回退

从 R 根按实际改动运行：

```text
python -m pytest -q tests/test_kb_enrichment_consumption.py tests/test_kb_query.py
python -m pytest -q tests/test_change_impact.py tests/test_observation_bridge.py tests/test_observation_to_lead.py tests/test_exploration_runner.py tests/test_result_check.py
python -m pytest -q tests -rs
```

主仓明确指向 tests，专项修改另跑对应测试。记录跳过原因与警告，不叠加重合结果。按 `python build/package.py --help`、`python build/hermes_skills.py --help` 确认实际打包参数，后者需显式 `--out`。仅输出至新隔离目录，检查打包后的脚本及说明匹配、无私有素材。脱离开发目录验证无配置原生执行、禁用且有 facts、正常合成增强、错误增强降级。已有授权安装时额外跑第 0 节及直接 CLI，公开证据只留脱敏摘要。不要为验收改外部项目。

最终答复按“已修复 / 已复现但未修复 / 模型回放 / 宿主或现场待验”分列，给出文件、修前修后差异、回归命令和未决影响。若回归失败，保留失败证据，仅撤销自己引入的差异或弃用新包，不动别人修改和旧安装。

### 编制自审结论

- 新增的信号摘要与 39 项回归已纳入基线，不能重复施工或沿用旧的 15/31 项口径。
- 真实成功与合法空命中已核查；异常结构和关闭冲突是内存反例，缓存和非零退出来自模拟，证据未混用。
- 默认取消跨调用缓存与旧去重测试存在冲突，已明确替换为真正的同批复用和跨任务隔离，不靠删测试通过。
- 保留合法 unavailable 的现有兼容语义；不能因增强失败丢失原生 facts，也不能把全部增强禁用当修复。
- 两阶段均不依赖外部改造。若最终只增加提示词、关系条数或人工说明，而没有可观察的下一步差异，LH-REASON-13 只能报部分完成。
