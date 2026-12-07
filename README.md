> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 帆船港湾航线精排与海域航段打散及阵风窗口时效重排 (`sail_regatta_rank`)

面向港湾帆船训练基地与离岸训练编队的航线排序引擎，基于 Python 3.11 纯标准库实现船长资格与吃水请求清洗、单趟 Welford 涌浪/阵风特征标准化、平移 LogSumExp 与温度缩放精排、Helmholtz 自由能异常海况拒识、滑动窗海域打散与 `Decimal` 最大余额法配额分配、大风预警半开窗剔除、SQLite WAL 策略版本乐观锁与跨模块配置失效、防篡改台账导出及离线评测。

## 快速运行

### 运行单元测试（纯标准库，零安装）
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 运行 CLI 演示与退化场景演练
```bash
PYTHONPATH=src python3 -m sail_regatta_rank.cli demo
PYTHONPATH=src python3 -m sail_regatta_rank.cli degraded
```

### 启动 HTTP API 服务（默认端口 8000，Compose 映射 `19416:8000`）
```bash
PYTHONPATH=src python3 -m sail_regatta_rank.cli serve --host 0.0.0.0 --port 8000
```

## 核心子包结构

- `skipper_ctx_prep`：船长资质、船型吃水、航期时间窗清洗与缺失兜底
- `swell_welford_norm`：涌浪高度、阵风风速与航程单趟 Welford 稳健标准化
- `leg_safety_ranker`：平移 LogSumExp/Softmax 适航精排、温度校准、自由能 OOD 拒识与动态掩码批不变性推理
- `sector_div_mixer`：海域航段滑动窗口防连屏打散与 `Decimal` 最大余额法配额分配，新增槽位级空位决策（`mix_routes_with_vacancies`），单一海域扎堆时由系统决定留空位数
- `departure_order`：改造后的精排出航单（`departure_order`）契约——逐航段标注对本船吃水的富余水深（UKC），资质/UKC 硬闸门先于配额剔除，船员少于船型定额拒绝出单，单张出航单的排序与配额钉扎同一 `policy_version/config_hash`
- `gust_window_rerank`：大风预警严格半开窗口 `[gale_start, gale_end)` 剔除与适航风窗时间衰减加权
- `regatta_policy_vault`：海域配额与阵风阈值发布/回滚、SQLite WAL `BEGIN IMMEDIATE` 乐观锁与 `config_hash` 广播失效
- `sail_rank_ledger`：航线终排与预警拦截哈希链台账及原子 `os.replace` JSON 导出
- `regatta_eval_suite`：NDCG@K、MRR、海域多样性熵与空集安全评测探针
