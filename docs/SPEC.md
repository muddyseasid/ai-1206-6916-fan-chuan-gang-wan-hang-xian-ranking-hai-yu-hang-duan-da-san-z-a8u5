# `sail_regatta_rank` 技术规范与数据契约

## 1. 领域枚举与海域分类
- **海域分区（`sector`）**：
  - `INNER_BAY`（内湾静水训练区）
  - `OUTER_CHANNEL`（外港主航道区）
  - `HEADLAND_PASS`（岬角风切变区）
  - `REEF_CORRIDOR`（礁盘暗流走廊）
  - `OPEN_SOUND`（开阔海峡长航区）
- **标准船长资质**：`RYA_DAY_SKIPPER`、`RYA_COASTAL`、`ASA_104`、`ASA_106`、`CYA_INTERMEDIATE`、`OFFSHORE_MASTER`
- **标准训练船型**：`J70_KEELBOAT`（吃水 `1.45m`）、`BENETEAU_34`（吃水 `1.95m`）、`FAREAST_28R`（吃水 `1.75m`）、`CATAMARAN_40`（吃水 `1.20m`）、`LASER_DINGHY`（吃水 `0.78m`）、`OPTIMIST_YOUTH`（吃水 `0.62m`）

## 2. 核心数学定义与数值容限
1. **单趟 Welford 在线标准化**：
   - 增量更新：$\delta_1 = x_i - \mu_{i-1}$，$\mu_i = \mu_{i-1} + \delta_1 / i$，$\delta_2 = x_i - \mu_i$，$M_{2,i} = M_{2,i-1} + \delta_1 \delta_2$。
   - 总体方差：$\sigma^2 = \max(0.0, M_{2,n} / n)$。
   - 零方差保护：当 $\sigma^2 \le 10^{-12}$ 时，标准化输出强制置 `0.0` 并记录 `ZERO_VARIANCE_CHANNEL`；否则 $z_i = (x_i - \mu) / \sqrt{\sigma^2 + \epsilon}$，$\epsilon = 10^{-9}$。
2. **平移 LogSumExp 与温度缩放 Softmax**：
   - 令 $z_j = l_j / T$（$T > 0$），$m = \max_{j \in \text{valid}} z_j$。
   - $\text{LogSumExp}(l, T) = T \cdot \left(m + \ln \sum_{j \in \text{valid}} \exp(z_j - m)\right)$。
   - $p_j = \frac{\exp(z_j - m)}{\sum_{k \in \text{valid}} \exp(z_k - m)}$，相对 60 位 `Decimal` Oracle 绝对误差容限 `atol = 1e-6`。
3. **Helmholtz 自由能异常拒识**：
   - $E(x) = -T \cdot \ln \sum_{j \in \text{valid}} \exp(l_j / T)$。
   - 当 $E(x) > \theta_{\text{ood}}$，或船型不在在册船型集，或最大阵风超过安全上限时，置 `ood_rejected = True`。
4. **批不变性约束**：
   - 批处理输入中标记 `is_padding = True` 的槽位在极值归约、指数求和、自由能计算与概率输出前即被隔离，禁止跨请求汇总统计量；`batch=1` 与 `batch=N` 非填充位最大绝对误差 `< 1e-6`。
5. **Decimal 最大余额法配额分配**：
   - 使用 `decimal.Decimal` 计算精确配额 $q_s = K \cdot w_s / \sum_r w_r$，先分配 $\lfloor q_s \rfloor$，剩余名额按小数余数 $q_s - \lfloor q_s \rfloor$ 降序逐一补齐，确保 $\sum_s a_s = K$。
6. **大风预警半开窗口规则**：
   - 全部时间戳转换为 UTC 后判断 $[t_{\text{slot\_start}}, t_{\text{slot\_end}})$ 与 $[t_{\text{gale\_start}}, t_{\text{gale\_end}})$ 是否重叠：$t_{\text{slot\_start}} < t_{\text{gale\_end}} \land t_{\text{gale\_start}} < t_{\text{slot\_end}}$。
   - 时效衰减权重：$w_{\text{decay}} = \exp(-\ln 2 \cdot \Delta h / h_{1/2})$。

## 3. 退化与异常原因码
| 原因码 | 触发模块 | 含义 |
|---|---|---|
| `ALIAS_MAPPED` | `skipper_ctx_prep` | 资质或船型俗称已归一到标准编码 |
| `NULL_SENTINEL_REPLACED` | `skipper_ctx_prep` | 空值哨兵（如 `-`、`N/A`、`未知`）已触发默认值兜底 |
| `ZERO_VARIANCE_CHANNEL` | `swell_welford_norm` | 特征通道方差近似为零，已短路返回 `0.0` |
| `OOD_FREE_ENERGY_EXCEEDED` | `leg_safety_ranker` | 自由能高于门限，证据平坦或分布异常 |
| `OOD_UNKNOWN_VESSEL` | `leg_safety_ranker` | 船型未在安全策略白名单登记 |
| `OOD_EXTREME_METEO` | `leg_safety_ranker` | 阵风或涌浪超越安全阈值 |
| `GALE_WINDOW_OVERLAP` | `gust_window_rerank` | 航期与大风预警半开窗存在重叠 |
| `DIVERSITY_RELAXED` | `sector_div_mixer` | 候选池单一导致滑动窗不连屏约束触发降级放行 |
| `STALE_VERSION_CONFLICT` | `regatta_policy_vault` | 乐观锁期望版本号与当前生效版本不一致 |
| `EMPTY_CANDIDATES` | `regatta_eval_suite` | 评测请求候选列表为空 |
| `ZERO_RELEVANT_DOCS` | `regatta_eval_suite` | 评测查询无任何正相关性航段（`IDCG = 0`） |
| `CREW_QUOTA_INSUFFICIENT` | `departure_order` | 船员数少于船型定额（`KNOWN_VESSEL_DEFAULTS[*].min_crew`），拒绝出单 |
| `CERT_QUALIFICATION_INSUFFICIENT` | `departure_order` | 船长资质等级低于航段 `min_cert_rank`（含未知资质 `rank=0`），航段不得入选 |
| `UNDERKEEL_CLEARANCE_INSUFFICIENT` | `departure_order` | 富余水深 `min_depth_m - vessel_draft_m` 低于适用标准（默认 `0.5m`，可由请求/航段/策略配置覆盖） |
| `NO_ELIGIBLE_LEGS` | `departure_order` | 资质与富余水深闸门后无任何合格航段，出航单拒绝签发 |
| `DIVERSITY_VACANCY_DECIDED` | `sector_div_mixer` / `departure_order` | 单一海域等场景下系统按滑窗非连屏规则主动留出空位，而非强行补齐导致扎堆 |
| `WINDOW_CLUSTER_RISK` | `sector_div_mixer` | 某槽位放置该海域航段将违反滑动窗密度约束，该槽位判定为空位 |

## 4. 出航单（Departure Order）契约与防错顺序

精排接口 `SailRegattaOrchestrator.rank_regatta_routes`（HTTP `POST /api/rank/routes` 与 `POST /api/departure-orders`，CLI `rank`）在原有各阶段结果之外返回 `departure_order`（别名 `sailing_order`），作为发给训练队的出航单：

1. **版本钉扎（version pinning）**：请求入口只读取一次不可变 `RegattaPolicySnapshot`，本单的安全精排参数（温度、自由能门限、风浪上限）、阵风衰减参数与海域配额权重全部由该快照构造请求级配置，显式传入 `LegSafetyRankerService.score_request(config=...)` 与 `GustWindowRerankService.rerank(config=...)`；台账、响应顶层、`safety_ranking`、`gust_rerank` 与 `departure_order` 的 `policy_version/config_hash` 必须一致（`version_consistent=true`）。发布/回滚与出单在编排器 `RLock` 临界区串行，策略库连接另有 `RLock` 保护；即使回滚广播在精排中途替换共享下游配置，本单仍使用开单时钉扎的版本。
2. **船员定额前置校验**：已知船型按 `KNOWN_VESSEL_DEFAULTS` 的 `min_crew` 核对 `prepared.crew_count`；不足时返回 `status=REJECTED`、`rejection_code=CREW_QUOTA_INSUFFICIENT` 的出航单并写入哈希链台账（不进入精排/配额）。未在册船型无船型定额，交由 `OOD_UNKNOWN_VESSEL` 拒识路径处理。
3. **资格/富余水深闸门先于配额**：大风半开窗剔除之后、`SectorDivMixerService` 配额分配之前，`DepartureOrderService.assess_eligibility` 逐段计算 `under_keel_clearance_m = min_depth_m - draft_m`，核对 `cert_rank >= min_cert_rank` 与 `UKC >= required_clearance_m`。标准解析顺序：请求 `min_under_keel_clearance_m` → 航段 `required_clearance_m/min_under_keel_clearance_m` 与全局标准取大 → `configs/regatta_policy.json:min_under_keel_clearance_m` → 默认 `0.5m`。不合格航段进入 `eligibility.ineligible` 审计列表且**不进入** mixer 候选；`allocate_sector_quotas` 的 `available_counts` 只统计合格池，因此不合格航段不可能先占海域配额再被从出航单上划掉。
4. **标有富余水深的出航行**：`departure_order.lines`（以及顶层 `final_shortlist`）每行含 `slot_index`、`leg_id/name/sector`、`under_keel_clearance_m`（别名 `ukc_m/clearance_m/depth_margin_m`）、`min_depth_m`、`vessel_draft_m`、`required_clearance_m`、资质与 `cert_ok/clearance_ok`、排序分与排名。
5. **系统决定留多少空位**：`SectorDivMixerService.mix_routes_with_vacancies` 在 `top_k` 个单上槽位上按 Decimal Hamilton 配额与滑动窗 `[window_size=3, max_in_window=1]` 逐槽贪心；某槽位没有“配额有余且窗内不扎堆”的合格航段时，该槽记为 `VacantSlotRecord(reason_code=WINDOW_CLUSTER_RISK/NO_ELIGIBLE_SUPPLY)` 并继续后续槽位（空位在槽位坐标中充当间隔；单海域 `K=5,W=3,M=1` 时落在槽位 1、4 各补一条，槽 2/3/5 留空）。出航单通过 `vacant_slots`、`vacant_count` 与 `vacancy_decision`（`mode=spacing|stop|relax_budget` 及规则说明）给出系统决定的空位数；默认 `spacing` 不做扎堆强补。旧 `mix_routes` 的足额强补与 `DIVERSITY_RELAXED` 行为保持不变，供既有调用方使用。
6. **零合格航段**：闸门后合格池为空时出航单 `status=REJECTED, rejection_code=NO_ELIGIBLE_LEGS`，全部不合格记录并入台账 `excluded_legs`，哈希链照常闭合。
