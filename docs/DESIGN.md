# 帆船港湾航线精排与海域航段打散及阵风窗口时效重排 设计文档

## 1. 项目定位与核心目标
- **应用领域**：AI/ML - 搜索与推荐
- **工程定位**：面向港湾训练航线编排的纯标准库排序与重排引擎，集成 SQLite WAL 持久化策略库、哈希链决策台账及标准库 HTTP JSON 服务。
- **目标场景**：港湾值班调度员与训练船长在出发前提交船长资质、船型吃水与目标训练时间窗，系统对候选海域航段完成适航风险精排、异常气象与未登记船型拒识、大风半开窗安全剔除及海域配额均衡打散，输出可追溯终排航线清单。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `skipper_ctx_prep` | 船长资质别名归一、船型吃水补全与航期 UTC 校验 | `POST /api/skipper/prepare` | `src/sail_regatta_rank/skipper_ctx_prep/service.py` | `tests/test_skipper_ctx_prep.py` |
| `swell_welford_norm` | 涌浪高度、阵风与航程单趟 Welford 在线标准化 | `POST /api/features/normalize` | `src/sail_regatta_rank/swell_welford_norm/service.py` | `tests/test_swell_welford_norm.py` |
| `leg_safety_ranker` | 平移 LogSumExp 适航打分、温度校准、OOD 拒识与批不变推理 | `POST /api/rank/routes` / `POST /api/rank/batch` | `src/sail_regatta_rank/leg_safety_ranker/service.py` | `tests/test_leg_safety_ranker.py` |
| `sector_div_mixer` | 滑动窗海域防连屏打散与 `Decimal` 最大余额法配额分配；槽位级空位决策 | `POST /api/rank/routes` / `POST /api/departure-orders` | `src/sail_regatta_rank/sector_div_mixer/service.py` | `tests/test_sector_div_mixer.py` |
| `departure_order` | 出航单装配、逐段富余水深标注、资质/UKC 先于配额的硬闸门、船员船型定额拒单、空位决策与版本钉扎 | `POST /api/rank/routes` / `POST /api/departure-orders` | `src/sail_regatta_rank/departure_order/service.py` | `tests/test_departure_order.py` |
| `gust_window_rerank` | 大风预警半开窗 `[gale_start, gale_end)` 剔除与风窗时间衰减加权 | `POST /api/rank/routes` | `src/sail_regatta_rank/gust_window_rerank/service.py` | `tests/test_gust_window_rerank.py` |
| `regatta_policy_vault` | 配额/阵风策略版本乐观锁发布回滚与 `config_hash` 广播失效 | `CLI policy` / `POST /api/policy/publish` | `src/sail_regatta_rank/regatta_policy_vault/service.py` | `tests/test_regatta_policy_vault.py` |
| `sail_rank_ledger` | 终排与预警剔除哈希链存证及 `os.replace` 原子 JSON 导出 | `GET /api/ledger/entries` / `POST /api/ledger/export` | `src/sail_regatta_rank/sail_rank_ledger/service.py` | `tests/test_sail_rank_ledger.py` |
| `regatta_eval_suite` | NDCG@K、MRR、多样性熵与空集/无正例安全评测 | `CLI eval` / `POST /api/eval/probe` | `src/sail_regatta_rank/regatta_eval_suite/service.py` | `tests/test_regatta_eval_suite.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 极端适航 Logits（如 `±500`） | 直接求指数导致上溢 `inf` 或全下溢 `0/0` 出现 `NaN` | 先减去温度缩放后最大项再求指数，并与 60 位 `Decimal` 基线对账 | `src/sail_regatta_rank/leg_safety_ranker/service.py` | `tests/test_leg_safety_ranker.py::TestLegSafetyRanker::test_shifted_logsumexp_extreme_logits` |
| 大偏置常数涌浪或零方差平静海况 | 方差计算灾难性抵消为负或零方差除零崩溃 | 单趟 Welford 在线累积 `M2`，`eps` 置于开方内，零方差通道输出 `0.0` 并附诊断码 | `src/sail_regatta_rank/swell_welford_norm/service.py` | `tests/test_swell_welford_norm.py::TestSwellWelfordNorm::test_large_offset_and_zero_variance` |
| 混合长度候选动态拼批推理 | 填充槽参与极值或分母计算污染单条分数 | 推理前按请求独立应用有效位掩码并隔离统计量，保证 `batch=1` 与 `batch=N` 一致 | `src/sail_regatta_rank/leg_safety_ranker/service.py` | `tests/test_leg_safety_ranker.py::TestLegSafetyRanker::test_dynamic_padding_batch_invariance` |
| 未知船型、风暴极端阵风与低证据平分 | 未校准输出给出高置信错误放行 | 温度缩放校准 ECE，叠加 Helmholtz 自由能阈值与船型/风浪门限触发显式拒识 | `src/sail_regatta_rank/leg_safety_ranker/service.py` | `tests/test_leg_safety_ranker.py::TestLegSafetyRanker::test_temperature_calibration_and_ood_rejection` |
| 大风预警窗口与预约时段首尾相接 | 闭区间判定误杀刚解封的航段或未归一时区漏筛 | 统一转换 UTC 后严格按半开区间 `slot_start < gale_end and gale_start < slot_end` 判定 | `src/sail_regatta_rank/gust_window_rerank/service.py` | `tests/test_gust_window_rerank.py::TestGustWindowRerank::test_half_open_gale_window_boundary_and_timezone` |
| 不可整除海域配额分配（如三海域平分 7 位） | 各自四舍五入后总名额与目标 `top_k` 不等 | 采用 `Decimal` 精确比例配合最大余额法逐位补齐，保证总额严格守恒 | `src/sail_regatta_rank/sector_div_mixer/service.py` | `tests/test_sector_div_mixer.py::TestSectorDivMixer::test_decimal_largest_remainder_conservation` |
| 资质/富余水深不达标航段混入配额后再从出航单划掉 | 不合格航段先占海域配额、台账与配额失真 | 大风剔除后、配额分配前执行 `DepartureOrderService.assess_eligibility` 硬闸门；mixer 只接收合格池，配额可用计数只含合格航段，不合格记录进审计与台账 | `src/sail_regatta_rank/departure_order/service.py` | `tests/test_departure_order.py::TestUKCAnnotationAndHardEligibility::test_cert_and_ukc_failures_are_excluded_before_quota` |
| 仅一个海域存在合格航段，强补 `top_k` 导致航段扎堆 | 旧四趟兜底Pass 强制足额，单海域产出连续同扇区 | 新增 `mix_routes_with_vacancies` 槽位级滑窗调度：无安全槽位即记录空位并继续，空位充当间隔；默认 `spacing` 模式系统自定空位数（`K=5,W=3` 单海域补槽 1、4，空 2/3/5），旧 `mix_routes` 足额行为保留 | `src/sail_regatta_rank/sector_div_mixer/service.py` | `tests/test_departure_order.py::TestVacancyDecision` |
| 船员少于船型定额仍出单 | 训练安全与船型配员规则被绕过 | 开单即按 `KNOWN_VESSEL_DEFAULTS.min_crew` 核对，不足返回 `CREW_QUOTA_INSUFFICIENT` 拒单并写哈希链台账；未在册船型归 OOD 路径 | `src/sail_regatta_rank/departure_order/contracts.py` / `rank_orchestrator.py` | `tests/test_departure_order.py::TestCrewQuotaRejection` |
| 精排与策略回滚并发，同一张单排序与配额跨版本 | 共享 ranker/gust 配置被广播中途替换，评分用新版、配额用旧版 | 入口钉扎不可变 `RegattaPolicySnapshot`，请求级 `RankerCalibrationConfig/RegattaTimeDecayConfig` 显式传入评分与重排；编排器 `RLock` 串行出单与换版，策略库连接 `RLock` 保护；响应各处版本号/哈希一致 | `src/sail_regatta_rank/rank_orchestrator.py`、`leg_safety_ranker/service.py`、`gust_window_rerank/service.py` | `tests/test_departure_order.py::TestVersionPinningUnderConcurrency` |
| 多调度员并发更新配额策略 | 携带陈旧版本号的提交无条件覆盖最新规则 | SQLite WAL `BEGIN IMMEDIATE` 事务内核对 `expected_version`，不匹配即抛冲突错误 | `src/sail_regatta_rank/regatta_policy_vault/service.py` | `tests/test_regatta_policy_vault.py::TestRegattaPolicyVault::test_optimistic_lock_rejects_stale_version` |
| 策略换版或回滚后下游缓存滞留 | 精排评分、阵风窗口与台账视图仍命中旧策略 | 生成新 `config_hash` 并同步广播失效 `leg_safety_ranker`、`gust_window_rerank`、`sail_rank_ledger` | `src/sail_regatta_rank/regatta_policy_vault/service.py` | `tests/test_end_to_end.py::TestEndToEndSailPipeline::test_policy_mutation_invalidates_downstream_caches` |
| 离线评测遇到空候选集或全零相关性标注 | 计算 `NDCG@K` 时出现 `0/0` 异常或虚高分数 | 显式区分 `EMPTY_CANDIDATES` 与 `ZERO_RELEVANT_DOCS` 状态码，返回 `0.0` 并独立计数 | `src/sail_regatta_rank/regatta_eval_suite/service.py` | `tests/test_regatta_eval_suite.py::TestRegattaEvalSuite::test_empty_and_zero_relevant_safe_handling` |

## 4. 核心一致性与工程不变式
- **数值精度与批不变性**：在 `±500` 极端 Logits 下，平移 LogSumExp 与 60 位 `Decimal` Oracle 绝对误差 `< 1e-6`；`batch=1` 与混合填充 `batch=N` 非掩码位置概率及自由能偏差 `< 1e-6`。
- **配额守恒与半开区间边界**：所有候选足额场景下 `sum(allocated.values()) == top_k` 恒成立；大风预警 `[gale_start, gale_end)` 与航期 `[slot_start, slot_end)` 首尾贴合时不发生误拦截。
- **策略版本单调与台账防篡改**：策略发布与回滚始终推进单调递增版本号并刷新 `config_hash`；台账每条记录通过 SHA-256 前向哈希链串联，导出先写同目录临时文件并 `fsync`，再以 `os.replace` 原子替换目标路径。

## 5. 当前范围与运行边界
- 全部模块基于 Python 3.11 标准库运行，不依赖第三方数值库、Web 框架或外部气象接口，适合容器断网只读执行。
- 当前版本不包含 NMEA 船舶硬件串口采集与电子海图（ENC）矢量渲染界面，气象与航段候选通过结构化 JSON 与 HTTP/CLI 传入。
