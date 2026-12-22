# call_stat · 调用量统计（总量 + 分业务）

`call_stat/` 是「每次 HTTP 访问按天累计总量、每个 `productId` 按命中的业务类型分桶累计、缓冲落 SQLite、可查询 / 导出」的独立模块。配置、代码、运行时产物、说明全部锚在包内，按 `__file__` 定位，与启动 CWD 无关。

```
call_stat/.env          唯一配置来源（4 键）
call_stat/runtime/      唯一产物目录（call_sum.db / export/ / selftest/）
Readme.md               本文件
```

`import call_stat` 零 I/O、零第三方依赖：不读 `.env`、不建目录、不连库、不加载 fastapi；配置在首次调用 `startup()` / `record_call()` 等入口时加载一次并冻结。不读项目根的任何配置文件，也不读系统环境变量。

`main.py` 如何编排 lifespan、middleware、路由注册与业务埋点属于集成层，见[根 README](../README.md)。

## 1. 统计口径（重要）

| 维度 | 计数对象 | 埋点位置 | 一天一条的含义 |
|---|---|---|---|
| 总量 `callCount` | 每一次 HTTP 访问（含 `GET /api/callStat` 自己，无论成功失败） | `count_call_middleware` 的 `finally` | 请求数 |
| 分业务 `byBusiness` | `POST /api/speechQryService` 里**每个 `productId`** 最终命中的业务对象类型 | `main.py::marketAssistant` 组装 `allScripts` 的循环 | 业务命中次数 |

- 两者**分母不同**：一次带 N 个 `productId` 的主链路请求，总量 +1、分业务合计 +N；`GET /api/callStat` 只进总量，不进分业务；参数校验失败（未进入编排、没有产品对象）也不进分业务。
- 业务 key 与六类路由一一对应（`services/routing.py::BUSINESS_KEY_BY_TYPE`）：

| key | 路由 | 说明 |
|---|---|---|
| `opportunity_recall` | 1 | 商机回捞 `F09554/55/56`（3 个静态 ID） |
| `loss_control` | 2 | 控损 `F09591`（1 个静态 ID） |
| `diagnosis` | 3 | 诊断 8 表动态命中 |
| `new_fallback` | 4 | **新兜底**：`product_info_and_scripts.xlsx` 三表，诊断返回 `None` 后先接手 |
| `selling_point` | 5 | **旧兜底**（卖点维表话术）：新兜底数据不全后接手 |
| `raw` | 6 | 兜底 `ProductInfoRaw`，响应 `code: "2"` |

- 业务 key 是**代码常量**（`call_stat/business.py::BUSINESS_KEYS` 与 `services/routing.py::BUSINESS_KEY_BY_TYPE` 两份声明，改动必须同步），不是 `.env` 配置项；查询结果按这 6 个 key 补齐 0，库里出现过的历史 / 新增 key 也会保留在 `byBusiness` 里。`call_business_sum` 以 `(date, business)` 为键，加业务 key 无需改表结构。
- 只按业务类型分桶，**不按 `product_id`、不按状态码、不按用户**；需要更细粒度见第 10 节。

## 2. 运行与退出码

```bash
python -m call_stat --date 2026-11-16                        # 单日：总量 + 全部分业务
python -m call_stat --date 2026-11-16 --business diagnosis  # 单日：只看诊断
python -m call_stat --month 2026-11                          # 整月每天（补 0）
python -m call_stat --month 2026-11 --business raw           # 整月：只看兜底
python -m call_stat --month 2026-11 --export                 # 同时导出 CSV（含业务列）
python -m call_stat --flush                                  # 把本进程未落库增量写入库（幂等）
python -m call_stat --self-check                             # 自检，临时库用完即删
```

`--date` 与 `--month` 互斥且必须二选一；`--business` 是附加筛选，可与任一个搭配。缺参（打印帮助）或同时给两个日期参数由 argparse / 空参分支拦截，返回码 2；日期 / 月份 / `business` 格式非法返回码 1；运行异常返回码 2；正常 0。`--self-check` / `--flush` 是独立动作，优先于查询执行。

## 3. 目录分层

| 层 | 文件 | 职责 |
|---|---|---|
| 口径 | `business.py` | `BUSINESS_KEYS` 六个 key 常量 + key 合法性校验（零 I/O、零第三方依赖） |
| 配置 | `config.py` | 读 `.env`、默认值与数值容错、冻结 `CallStatConfig`、产物路径越界校验 |
| 存储 | `store.py` | SQLite 建两张表 / 读总量 / 读分业务 / 累加增量 / 读整月；只做 I/O，不持有全局状态 |
| 计数 | `counter.py` | `RLock` + 四个全局字典；`startup` / `record_call` / `record_business_call` / `flush` / 查询；`atexit` 兜底 |
| 查询 | `query.py` | 日期 / 月份 / `business` 严格校验与响应组装（纯函数，`web` 与 `cli` 共用） |
| 集成 | `web.py` | `count_call_middleware` 与 `build_router()`；fastapi 在函数内延迟导入 |
| 命令行 | `cli.py` / `__main__.py` | `python -m call_stat`：查询、CSV 导出、flush、自检 |
| 门面 | `__init__.py` | 公共 API 与 `__getattr__` 延迟导出 |
| 产物 | `runtime/` | `.gitkeep` 占位；运行后生成库、CSV、自检临时目录 |

依赖只有标准库（`sqlite3` / `argparse` / `csv` / `json` / `threading` / `atexit` / `dataclasses` / `pathlib` / `re`）。`build_router()` 内部才 `from fastapi import APIRouter`，纯库 / CLI 场景不需要装 fastapi。

## 4. 配置

唯一来源 `call_stat/.env`，唯一入口 `get_config()`（内部调 `load_config()`）。语法只认整行 `#` 注释与 `KEY=VALUE`，不支持引号、行内注释或 `${VAR}` 插值。改完重启在线进程生效（首次调用时读一次并冻结）。

| 文件 | 作用 |
|---|---|
| `.env` | 与 `config.py` 同目录，日常改这个；不含凭据 |
| `.env.example` | 带注释的键说明；新环境可 `cp call_stat/.env.example call_stat/.env` |
| `config.py::_DEFAULTS` | 4 个键的默认值；新增参数在这里加一行并写进 `.env.example` |

| `.env` 键 | 默认值 | 约束 |
|---|---|---|
| `CALL_STAT_FLUSH_THRESHOLD` | `100` | 正整数；非数字 / ≤0 / 缺键一律回落 100。调小可缩小强杀时丢失的尾部窗口 |
| `CALL_STAT_QUERY_PATH` | `/api/callStat` | 必须以 `/` 开头且不含空格 / `?`；由 `build_router()` 注册 |
| `CALL_STAT_DB_FILENAME` | `call_sum.db` | 只能是纯文件名，落在 `runtime/` 下 |
| `CALL_STAT_EXPORT_DIRNAME` | `export` | 只能是纯目录名，落在 `runtime/` 下 |

业务 key 是代码常量，新增 / 改名业务要走代码改动 + 两侧声明同步，不靠 `.env` 开关。

产物边界由代码强制：`../`、`/tmp/x`、含路径分隔符的值一律被拒绝、打印 WARNING 并回落默认；`configure(db_path=...)`（仅自检注入）也校验目标必须位于 `RUNTIME_DIR` 内。根目录 `.gitignore` 已忽略 `call_stat/runtime/*`（保留 `.gitkeep`）。

## 5. 部署

- 是在线进程内的模块，不需要额外常驻进程；`python -m call_stat ...` 是按需查询 / 维护命令。
- 调整阈值或查询路径只改 `call_stat/.env`，重启在线进程生效。
- 部署时不要整目录覆盖 `call_stat/`；需要把数据挂到独立盘时，可把 `runtime/` 做成软链。
- 新表 `call_business_sum` 由 `store.connect()` 的 `CREATE TABLE IF NOT EXISTS` 自动创建；历史日期没有分业务数据时，查询会按 6 个 key 补 0。

## 6. 存储与缓冲写入

`runtime/call_sum.db` 内两张表：

```sql
-- 总量（原结构、原语义不变）
CREATE TABLE IF NOT EXISTS call_sum (
    date TEXT PRIMARY KEY,
    call_count INTEGER NOT NULL DEFAULT 0
);
-- 分业务
CREATE TABLE IF NOT EXISTS call_business_sum (
    date       TEXT    NOT NULL,
    business   TEXT    NOT NULL,
    call_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (date, business)
);
```

两张表都是一天一条（分业务是一天 × 一个 key 一条），只存累计整数、不删除、不加额外索引；落库是 `call_count = call_count + ?` 的累加（首次 `INSERT`），不是覆盖，因此重启与多进程都不会互相清零。分业务的多个 key 在**同一个事务**里批量累加，要么全成功、要么全保留 pending 重试。

进程内四个全局字典（`RLock` 保护）：

| 变量 | 含义 |
|---|---|
| `_DAY_TOTAL[date]` | 当天总量完整累计 = 已落库 + 本进程所有请求 |
| `_PENDING[date]` | 总量里「尚未落库」的增量 |
| `_BUSINESS_DAY_TOTAL[date][key]` | 当天该业务完整累计 |
| `_BUSINESS_PENDING[date][key]` | 该业务「尚未落库」的增量 |

流程：

1. 每次 HTTP 访问：`record_call()` 让总量 +1；主链路每命中一个 `productId`：`record_business_call(key)` 让该业务 +1。两者都在纯内存完成，热路径不读库。
2. 某日期总量 `_PENDING` 累计到 `flush_threshold` 才把这段增量写库；分业务则是**当天所有业务 pending 之和**达到阈值时，把该日期所有 key 的增量一次性写库。成功后清零，`*_DAY_TOTAL` 不受落库影响。
3. 跨天残留：前一天不足阈值就跨天时，后续请求顺带重试落库，不会把今天记到昨天，也不丢昨天的尾部。
4. 写库失败：保留对应 pending 并告警，下一轮重试；`*_DAY_TOTAL` 仍准确，异常不抛给正在处理的请求。
5. `flush()` 同时收尾总量与分业务；返回 dict 中总量残留用 `date` 作 key、分业务残留用 `date:business:<key>` 作 key，`flush() == {}` 与 `--flush` 打印均以此为准。

`startup()` 从库读回当天已落库值，分别恢复总量与分业务基数；即使 lifespan 未执行，首次计数也会由 `_ensure_day()` / `_ensure_business_day()` 懒加载恢复。唯一缺口仍是强杀 / 崩溃：不足阈值、未落库的那一段会丢（默认最多 99 次），正常关闭（SIGTERM / lifespan shutdown）不丢。

## 7. 生命周期与在线接入

| 阶段 | 动作 |
|---|---|
| startup（`yield` 之前） | `startup()`：建两张表、恢复当天总量与分业务基数，日志打印「当天总访问 N 次」 |
| 运行期 | middleware 每次请求 `record_call()`；`marketAssistant` 每命中一个产品对象 `record_business_call(business_key_of(obj))` |
| shutdown（`yield` 之后） | `flush()` 补齐总量与分业务不足阈值的尾部增量 |
| 非 ASGI 兜底 | 模块内 `atexit.register(flush)`；两处幂等，`flush()` 在无 pending 时提前返回 |

接入（`query_path` 由包内 `.env` 决定）：

```python
from call_stat import startup, flush, count_call_middleware, build_router
from call_stat import record_business_call
from services import business_key_of

app = FastAPI(lifespan=lifespan)          # lifespan 内 startup() / flush()
app.middleware("http")(count_call_middleware)
app.include_router(build_router())

# main.py 组装 allScripts 的循环内：
for product_obj in product_obj_list:
    record_business_call(business_key_of(product_obj))
    ...
```

`uvicorn` 的 SIGTERM 退出路径不经过 `atexit`，所以 lifespan 的 `finally` 必须显式 `flush()`；这一编排责任在 `main.py`，不在本模块。仅 import 不产生任何 I/O。

**为什么分业务不在 middleware 里做**：middleware 拿不到响应体里的 `allScripts`，业务类型只有路由跑完才知道；放在 `marketAssistant` 里与判定 `code` 共用同一组 `isinstance`，不会出现「`code=0` 但记到 `raw`」的错位。

## 8. GET 查询

路径取自 `CALL_STAT_QUERY_PATH`（默认 `/api/callStat`）。`date` / `month` 必须且只能提供一个；`business` 可选。校验失败返回 `{"res_code": 1, "res_desc": "...", "result": ""}`（HTTP 200，与项目其它接口一致）。

| 参数 | 返回 `result` |
|---|---|
| `date=2026-11-16` | `{"date": "...", "callCount": 123, "byBusiness": {"opportunity_recall": 40, "loss_control": 12, "diagnosis": 30, "new_fallback": 11, "selling_point": 38, "raw": 3}}` |
| `date=...&business=diagnosis` | `{"date": "...", "business": "diagnosis", "callCount": 30}` |
| `month=2026-11` | `{"month": "...", "days": [{"date": "...", "callCount": 0, "byBusiness": {6 个 key 补 0}}, ...]}` |
| `month=...&business=raw` | `{"month": "...", "business": "raw", "days": [{"date": "...", "callCount": 0}, ...]}` |

```bash
curl "http://host:8989/api/callStat?date=2026-11-16"
curl "http://host:8989/api/callStat?date=2026-11-16&business=diagnosis"
curl "http://host:8989/api/callStat?month=2026-11&business=selling_point"
```

端口跟随**项目根 `.env`** 的 `CRM_PORT`（由 `app_config.resolve_port()` 解析），改端口时把 `host` 后的端口同步替换即可。

- 不传 `business` 时，原有字段 `date` / `callCount` / `month` / `days` 形状不变，只追加 `byBusiness` 字段。
- 单日与月查询都读到完整累计（含尚未落库部分）：本进程有活动的日期用 `*_DAY_TOTAL`，历史日期用「库 + pending」。
- 月查询按 `calendar.monthrange` 补齐整月每一天，无记录补 `0`（分业务按 6 个 key 各自补 0）。
- 该 GET 自身也经过 middleware 计入总量，但计数在 `finally` 阶段，本次返回的 `callCount` 不含本次请求；**它不产生任何分业务计数**。
- 日期 / 月份用正则 + `strptime` 严格校验；`business` 只允许小写字母 / 数字 / 下划线（SQL 全参数化），`BAD KEY!` 会被拒绝。

## 9. 降级与容错

| 触发 | 行为 |
|---|---|
| `.env` 缺失 / 缺键 / 数值非法 | 静默或告警后回落内置默认值，不阻断在线服务 |
| 产物名写成 `../` 或绝对路径 | 拒绝并回落包内默认值，产物恒在 `runtime/` |
| 启动读库失败 | 只告警、总量与分业务基数按 0 恢复，服务照常启动 |
| 单日 / 月查询读库失败 | 降级为 0 / 空 dict，按 0 补齐，不抛 500 |
| 总量写库失败 | 保留 `_PENDING` 告警、下轮重试；`_DAY_TOTAL` 仍准确 |
| **分业务写库失败** | 保留 `_BUSINESS_PENDING` 告警、下轮重试；`_BUSINESS_DAY_TOTAL` 仍准确，查询照常返回完整累计 |
| **非法 / 未知业务 key** | 告警后降级计入 `raw`，不抛异常、不写脏 key |
| `record_business_call` 本身异常 | 属旁路统计，不向上抛给 `marketAssistant`，主链路话术不受影响（见下） |
| SQLite 瞬时 `disk I/O error` | 有限次退避重试；首次仍用默认 journal，重试连接才把 journal 放内存（仅该连接生效）；只有 commit 成功才返回 True，重试不会重复累加 |

> 实现说明：`record_business_call` 内部走的是与总量相同的纯内存 + 幂等落库路径，外部 I/O 由 `store` 的 try / 重试 / 告警兜住；`main.py` 的调用处再包一层 `try/except` 只记日志，双保险保证「统计挂了不影响话术」。

## 10. CLI 导出与自检

`--month YYYY-MM --export` 写出 `runtime/export/call_stat_YYYY-MM.csv`（UTF-8 BOM）：

- 不筛选：`date,callCount,opportunity_recall,loss_control,diagnosis,new_fallback,selling_point,raw,other`；`other` 是库里出现过的、不在 6 个固定 key 里的累计值。
- 带 `--business KEY`：文件名 `call_stat_YYYY-MM_KEY.csv`，列 `date,business,callCount`。

`python -m call_stat --self-check` 在 `runtime/selftest/` 用阈值 3 跑一遍并清理，断言：

- 空库启动基数为 0；连续 7 次 HTTP 访问返回 1..7；第 3、6 次触发落库，库里 6、内存 7。
- 7 个 `productId` 分布到 4 个业务 key（2/2/1/1/1），`byBusiness` 合计 7；`flush()` 后两张表都补齐到 7。
- `date_result()` / `month_result()` 的 `byBusiness`、`business` 筛选、月补齐形状正确。
- 清空内存模拟重启：`startup()` 恢复总量 7 **与分业务 7**，再计一次总量为 8。
- 参数校验拒绝空参 / 双参 / 非法日期 / 非法月份 / 非法 `business`；接受合法 `business`。
- 临时库路径确实位于 `runtime/` 内。

以下三条是模块性质，**不在 `--self-check` 的断言里**，需另行验证：`import call_stat` 后 `runtime/` 不应多出任何文件；`CALL_STAT_QUERY_PATH` 改值后 `build_router()` 注册路径随之变化；`configure(db_path='/tmp/x')` 必须抛 `ValueError`。

## 11. 行为约定与已知限制

1. 两张表都只存累计整数；落库为累加，首次 `INSERT`；分业务多 key 单事务批量写。
2. 总量 / 分业务各一组双字典语义：阈值 flush、跨天残留重试、写失败保留增量。
3. 热路径不读库；GET 返回完整累计但不含本次请求；日期严格校验与 `res_code` 响应形状；`business` 可选筛选，不传时只在原响应上追加 `byBusiness`。
4. lifespan shutdown + `atexit` 双幂等；强杀会丢不足阈值的尾部窗口（默认最多 99 次）。
5. CLI 是独立进程：它看到的是「库 + 本进程 pending」，在线 API 进程内存里尚未落库的尾部增量 CLI 看不到；要查完整值需等阈值触发、正常关闭后再查，或直接请求 GET 接口。
6. 多个进程同时写同一个库靠 `+delta` 累加，不会互相覆盖；各自的内存基数只在自己进程内准确。
7. 本模块只统计「HTTP 访问次数（总量）」与「主链路 `productId` 命中的业务类型（分业务）」，不区分接口、状态码与用户；上线前的历史日期没有分业务数据，按 0 补齐。
8. **若要改成按 `product_id` 明细统计**：把 `call_business_sum` 的主键扩成 `(date, business, product_id)`，`store.add_business_delta` 的入参改成 `(date, business, product_id) -> delta`，`main.py` 把 `one_product_obj.id` 一并传入，`query` 增加 `product` 参数即可；总量表与 `byBusiness` 汇总逻辑不用动。
