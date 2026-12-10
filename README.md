# ADC-015 分布式延迟直方图无提示排障台

提示词文档：[adc-015_提示词_1209.md](adc-015_提示词_1209.md)，共 6 个 0-1 代码生成题、6 个 Feature 迭代题。

每题从本项目同一份初始代码独立运行；0-1 题表示新增当前工程尚未具备的完整能力。复制单条完整题面给 Coding Agent，并提供本项目目录。详细启动和留存说明见[五项目跑题说明](../ADC-011-015_跑题说明.md)。


Python 3 标准库。五个职责模块为 `snapshots`（节点窗口输入）、`buckets`（累计计数不变量）、`aggregate`（节点聚合）、`diagnose`（筛选和对照实验）、`evidence`（可复现证据报告）。运行 `python3 -m adc015` 只看请求总量、延迟总量、桶边界及累计计数；用 `--node` 与 `--window` 缩小范围，`--evidence` 查看约束差异。将含 `evidence`、`reason` 和 `replacements` 的 JSON 文件传给 `--candidate` 可对修正后的统计重新运行现有不变量检查；`python3 -m unittest discover -s tests -v` 检查正常及保留样本。

默认数据包含一个未在初始输出标注的统计异常。程序仅提供观测、筛选和重新聚合，不在默认报告里给出故障位置或原因。计数与延迟单位分别为请求和毫秒；桶边界为包含式上界，输入契约中的请求延迟位于 0～1000 毫秒。

`--stream` 可重放带节点窗口修订与重复上报的到达序列，再输出同一类公开总览；`ledger` 保留接纳、重复和过期的状态。当前流仍是本地可重放夹具，尚无请求级原始证据或跨版本桶映射。

`--repair path/to/repair.py` 可加载一个导出 `repair(rows)` 的修正模块，先检查可见样本，再在配置了 `ADC015_HELDOUT_PATH` 的评测环境中对另一组输入与独立参考结果逐项核对。命令只公开隐藏样本的通过状态；未配置隐藏样本时明确显示 `not_configured`。这是一套本地评测接口，不提供对不受信任 Python 代码的进程隔离。

`--record-trace` 增加了请求级来源与节点上报并存的实验。初始输出仍只有总请求数、延迟总量、桶边界和累计计数；加 `--evidence` 后才显示按请求独立重聚合与公开快照之间的差异。普通累计不变量仍可能通过，因此此入口可验证证据是否真的来自请求而非只修正汇总数字。`python3 bench_provenance.py` 测量该链路的处理耗时与跟踪内存峰值。

`event_windows` 增加按请求事件时间投影窗口的独立参考，迟到到达仍属于原事件窗口。它单独不处理跨窗口修订或时钟校正。

`timeline` 把请求版本与节点公开上报放在同一可重放时间线。测试中一条请求的事件时间跨越窗口边界后，公开上报与请求来源分别在两个窗口出现差异；初始视图仍不说明原因。当前没有跨来源的统一修正提交。
`python3 bench_timeline.py` 在 57000 条请求记录与 80 份报告上核对两来源并测量耗时和 Python 跟踪内存。

## 交互诊断台（0-1 新增能力）

`adc015.workbench` 把上述零散观测串成一条可交互、可留存、可提交的诊断过程；`adc015.web` 是零第三方依赖的本地 Web 工作台（`adc015/webapp/` 为原生 HTML/JS/CSS）。

- 启动：`python3 -m adc015 --workbench --host 127.0.0.1 --port 8765`，浏览器打开 `http://127.0.0.1:8765/`。
- 也可直接运行无头完整诊断并落盘提交包：`python3 -m adc015 --diagnose-out diagnosis_output`（退出码 0 表示两份修正均通过统一校验）。
- 四个可切换的**输入版本**：`public`（默认 `samples()` 公开总览）、`stream`（版本化到达重放，含 accepted/duplicate/stale）、`trace`（`sample_published()` + `sample_records()` 请求来源）、`timeline`（跨窗口事件时间线）。每个数据集与每次筛选都记录 sha256 指纹、选中行快照、选择参数、约束结果与假设，会话可导出/落盘为 JSON。
- 五类**统计约束**由用户勾选：总量非负、累计桶单调不减、末桶等于请求数、延迟总量与桶计数可行域一致（按包含式上界与整数毫秒契约推导上下界）、与请求级重聚合逐字段一致。初始视图（`overview`）只含请求数、延迟总量、边界与累计计数，不标注故障位置或原因；差异只在执行筛选步骤后出现。
- 修正有两条确定性策略：`constraint`（相邻倒置累计值转置；延迟可行域冲突时的最小累计编辑，保持请求数与延迟总量不变）与 `source`（以 `materialize(全部请求)` 逐字段替换）。`verify_unified` 同时要求身份/顺序保持、全部约束通过、且（有请求来源时）修正结果与完整请求重聚合**逐字段相等**——请求数、延迟总量、累计桶三者同时一致。
- 证据包包含复现命令、Python/版本/ git 修订、输入指纹、步骤台账、假设台账、确认异常与修正校验；`--diagnose-out` 产出 `session_*.json`、`evidence_*.json`、CLI 可直接消费的 `correction_*.json`（`python3 -m adc015 --record-trace --candidate diagnosis_output/correction_trace.json`）、`performance.json`、`lab_bench_outputs.json`、`evidence_submission.json`、`MANIFEST.json` 与 `诊断报告.md`。
- `performance_comparison(scale=1000, runs=7)` 用与 `bench_*` 相同的 `perf_counter` 中位（去掉首次预热）与 `tracemalloc` 峰值方法，对照完整请求重聚合参考：交互总览/单窗口下钻比 57000 请求重聚合便宜 2–4 个数量级，最终证据的 reconcile 与 `bench_provenance.py` 同阶（约 86 ms / 5.6 MB）；全量逐行审计的成本也如实列出。
- API：`GET /api/datasets`、`POST /api/sessions`、`GET /api/sessions/<id>`、`POST /api/sessions/<id>/step|hypothesis|hypothesis-status|correction|evidence`、`GET /api/performance`、`GET /api/sessions/<id>/export`。测试见 `tests/test_workbench.py`（含线程内 HTTP 端到端冒烟）。

