# 改造前基线（2026-12-25）
- 代码基线：v2.9.0（提交 4f8dc6f）叠加上一轮未提交的 4 个文件改动。
- 样本分组：1037802/1037937 为开发样本；1037842/1038027 为回归样本；新增未见需求仅用于盲测，不提前看人工答案。
- 本基线只记录静态事实，不以现有单测通过宣称检出提升。
- 改造后版本：2.11.0（本轮整体完成后由用户发布；改动尚未提交时冻结文件记 `worktree_dirty=true`，树内容以哈希为准）。
- 改造前测试：2460 passed（含 610 subtests），用时约10分钟；pytest 缓存目录权限告警与结论无关。

## v2.11.0 闭环六阶段改造后现状（2026-12-25）
- 已冻结基线：`docs/samples/20261225/baseline-freeze.json`（版本、提交与 `worktree_dirty` 标记、提示词/脚本/引用哈希、样本分组就绪数）。
- 样本清单：`sample-groups.csv` 已改为机器可读列（sample_id/group/known_answer/layer/status/note）；已知答案的 4 条只作 dev/regression；blind/control/live 均为 `pending`，尚无就绪独立盲测样本。
- 比较条件：`eval-conditions.json` 中题面/环境/授权/模型仍为 `pending-frozen-*`；`eval-scoring.json` 仅声明指标与最低盲测数，不预填分数。
- 结论口径：独立盲测执行前，阶段 5 的真实结论只能是“尚未证明”；不得用既有单测或历史已知答案样本替代。
