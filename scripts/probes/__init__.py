"""可执行探针包（v4.1 D3）。

- `registry`：探针登记表（id/类别/读写/模板/实际输入）；
- `readonly`：只读探针实现，供 `bench/oracle_probe.py` 做触达验证；
- `payloads/`：四类载荷库；
- `snippets/`：页面内批打片段（evaluate_script 注入）；
- `mutations`：写请求变形器（只生成，不执行）。
"""
