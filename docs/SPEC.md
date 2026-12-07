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
