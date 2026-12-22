# AIassistantCRM · 项目说明

本文件是全局规格：系统组成、数据流、对外接口、路由、降级、部署与自检。各组件与业务层的详细契约见文末索引。

## 1. 系统组成与运行进程

| 侧 | 包 / 入口 | 进程数 | 职责 |
|---|---|---|---|
| 写入侧 | `python -m sftp_avl2db --task <AVL>` | 12 | 每个 AVL 一个进程：SFTP 拉取 AVL → 解析 → 写 `{AVL}.db` |
| 写入侧 | `python -m local_excel2db` | 1 | 轮询项目根 `excels/*.xlsx` → `dimensions.db` |
| 在线侧 | `python main.py` | 1 | FastAPI 在线 API（默认 `0.0.0.0:8989`，端口由项目根 `.env` 的 `CRM_PORT` 配置），只读业务库与维表，按 `product_id` 拼话术 |
| 在线侧模块 | `call_stat/` | 0（进程内） | HTTP 访问按天计**总量**，主链路每个 `productId` 按命中的业务类型计**分业务量**，缓冲落 `call_stat/runtime/call_sum.db`（两张表） |
| 在线侧模块 | `req_log/collector.py` | 0（进程内） | 请求采集：一次请求按 `productId` 拆成 N 条，**每天一张** `req_log_YYYYMMDD` 表落 `req_log/runtime/req_log.db`，最多保留 30 天 |
| 导出侧 | `python -m req_log` | 1 | 每日 01:00 把前一天全量采集日志导出为 `WA0636<yyyyMMdd>000000.AVL`，经 SFTP 回传到配置文件中现有的目录 |

部署时 15 个进程都要起。业务与计数数据的写入边界是：在线进程只写 `call_stat/runtime/call_sum.db`（`call_sum` 总量 + `call_business_sum` 分业务）与 `req_log/runtime/req_log.db`（请求采集日志，按天分表），业务库与维表均由写入侧独立维护；此外在线进程启动时会由 `configure_logging()` 在项目根 `log/` 下写 `INFO_YYYY-MM-DD.log` / `ERROR_YYYY-MM-DD.log`（按天轮转、保留 7 天），这是日志产物，不参与业务数据流。各包配置与运行时产物按 `__file__` 锚在包目录内，与启动 CWD 无关。

依赖清单与安装命令见 [`requirements.txt`](requirements.txt)（`python -m pip install -r requirements.txt`）：Python 3.10+；在线侧 `fastapi>=0.100 / uvicorn / pydantic>=2 / aiohttp / loguru`；写入侧同样需要 `loguru`（`sftp_avl2db/task_logging.py` 的 `TaskLogger` 默认实现，缺它 `python -m sftp_avl2db` 会直接抛 `RuntimeError`、退出码 2），另有 `paramiko`（SFTP）、`openpyxl`（xlsx）、`portalocker`（可选）、`requests`（冒烟脚本）。

**仅支持 Linux / Unix**：两个写入侧进程都依赖 `fcntl` 文件锁（`local_excel2db/watcher.py` 在拿锁时导入；`sftp_avl2db/state.py` 优先用 `portalocker`，缺失时回落到 `fcntl`），部署前先确认目标平台。

`import` 边界并非所有包一致：`sftp_avl2db / local_excel2db / call_stat / req_log / services` 五个包根零 I/O、零第三方依赖，靠 `__getattr__` 延迟导出，第三方库在入口函数内延迟加载；但 `IOP` 包根在 `__init__.py` 顶层链式导入 `transport / token / client`，三者模块顶层 `import aiohttp`，因此 `import IOP` 必须先装 `aiohttp`（配置仍只在构造 `IOPClient()` 时才读）；`src/log_util.py` 顶层 `from loguru import logger`、`src/exceptions.py` 顶层 `from fastapi import ...`，二者同样在 import 期就要第三方库。

**时区口径（运行约束）**：调用量按天计数（`call_stat/counter.py` 用 `datetime.date.today()`）、写入侧当天文件探测 /「昨天 + 今天」兜底与 `op_time` 过期清理（`sftp_avl2db/runner.py` 默认用 `datetime.now`，可注入 `now`）、请求采集日志的 `op_time` / `req_time` 与每日 01:00 导出（`req_log`，文件名日期 = 数据日）、在线日志按天轮转（`src/log_util.py` 用 `time.strftime` + `rotation="00:00"`）都取进程本地时间。容器镜像在 `Dockerfile` 设 `TZ=Asia/Shanghai`（固化在镜像层，改 `.env` 不影响）；若把部署环境的 `TZ` 改掉，需保证容器内本地时区与上游 AVL 文件名日期口径一致，否则跨天计数、拉取窗口与日志切分会偏移。

## 2. 目录结构

| 路径 | 职责 |
|---|---|
| `main.py` | 在线 API：入参校验、IOP 客户端 lifespan、请求级编排、响应组装；顶部常量为日志目录与业务路由，监听端口由 `app_config.resolve_port()` 解析后写入 `FASTAPI_CONFIG` |
| `src/` | 在线进程日志初始化与自定义异常 |
| `services/` | 在线话术业务层：读取配置、业务库只读、维表只读、六类路由（五类业务 + 兜底，含新兜底 / 旧兜底）、五类业务话术对象 |
| `IOP/` | 用户标签查询客户端（进程级共享会话，任何失败降级 `{}`） |
| `sftp_avl2db/` | 写入侧：SFTP AVL → SQLite 业务库 |
| `local_excel2db/` | 写入侧：Excel 维表 → SQLite `dimensions.db` |
| `call_stat/` | 调用量统计模块（配置、代码、产物均在包内） |
| `req_log/` | 请求采集日志（按天分表、最多 30 天）与每日 01:00 的 `WA0636` AVL 导出 / SFTP 回传（配置、代码、产物均在包内） |
| `excels/` | `local_excel2db` 唯一输入目录（随仓库提交） |
| `io_samples/` | AVL / IOP 响应 / xlsx 格式样例，仅用于离线复跑与格式对照 |
| `tests/` | 手工冒烟与离线自检脚本（非 pytest 单元测试） |
| `*/.env`、`*/.env.example` | 各组件实际配置与带注释的键模板 |
| `*/runtime/` | 各写入侧 / 统计模块的运行时数据目录（.gitignore 忽略，保留 `.gitkeep`） |

## 3. 数据流

```
SFTP AVL ──> sftp_avl2db ──> runtime/sqlite_db/{project}/{AVL}.db ──┐
                                                                     │
excels/*.xlsx ──> local_excel2db ──> runtime/sqlite_db/dimensions.db ─┤
                                                                     ├──> services/reader.py ──> services/routing.py ──> 产品对象 ──> main.py 响应
IOP 上游 ──> IOPClient（进程级共享）──> 请求级标签 ────────────────────┘        ▲
                                                          services/dimensions.py ─┘（每请求 3 次 mode=ro 连接：selling_points + label_name_mapping + 新兜底三表）

main.py ──> call_stat/runtime/call_sum.db（在线进程旁路写入：call_sum 总量 + call_business_sum 分业务）
main.py ──> req_log/runtime/req_log.db（在线进程旁路写入：一次请求 N 行，按天一张 req_log_YYYYMMDD 表）
main.py ──> log/INFO_*.log、log/ERROR_*.log（在线进程日志写入，非业务数据）

python -m req_log（每日 01:00）──> 读 req_log_YYYYMMDD 前一天全量
        ──> req_log/runtime/export/WA0636<yyyyMMdd>000000.AVL（无题头、5 字段 tab 分隔）
        ──> SFTP put 到 sftp_avl2db/.env 现有的 SFTP_REMOTE_PATH 目录
```

物理布局约定：

- 固定表名 = `{AVL}`，分表名 = `{AVL}_{分表号}`，分表号 `zlib.crc32(str(product_no).encode("utf-8")) % NUM_TABLES`。
- `F09591`（控损）与 `F09633`（诊断·用户场景对应关系）按 `product_no` 分表，默认 128 张；`F09633` 一个号码一行（`SCENE` / `REASON` 分号融合），分表键与在线查询键一致，一次请求只命中一张分表。
- 写入侧与在线侧各自独立声明库路径、表字段与分表数，代码 / 配置互不引用；唯一交集是磁盘上的 db 文件。改列顺序、分表数或库路径必须同步两侧声明（写入侧 `sftp_avl2db/table_schemas.py`、`avl_specs.py`、`.env`；在线侧 `services/db_config.py`、`services/.env`）。改分表数须重灌对应 AVL 全量数据。
- 每个 `{AVL}.db` 内另有 `_avl_meta` 批次水位表（写入侧维护、在线侧按同名只读），用于把查询限定在最近 `N` 个 `op_time` 批次；不参与分表与过期清理。
- 分表且开启 `<AVL>_DROP_BEFORE_INSERT` 的 AVL（`F09633`）走双套表原子切换：暂存套 `{AVL}_stage_{分表号}`、上一套 `{AVL}_old_{分表号}`，在线侧读的当前套仍是 `{AVL}_{分表号}`；stage 套带 `PRIMARY KEY`，用 `INSERT OR REPLACE` 灌入（重复号码由主键收敛），各组 RENAME 与 `_avl_meta` 水位推进在同一个 WAL 事务里提交，导入失败时当前套不动。触发条件由 `sftp_avl2db/profiles.py::build_task()` 判定；磁盘需容纳当前套 + stage 套两份。
- 商机、控损、诊断的 AVL 归属与库文件见 [`sftp_avl2db/README.md`](sftp_avl2db/README.md) 与 [`services/README.md`](services/README.md)；旧兜底（卖点话术）与新兜底都不读任何 AVL 表：前者只用 `dimensions.db` 里的 `selling_points` 一行，后者用 `product_info_and_scripts.xlsx` 落库后的三张表。

## 4. 配置来源

| 作用域 | 唯一来源 | 装配入口 | 缺文件 / 缺键行为 |
|---|---|---|---|
| IOP 客户端 | `IOP/.env`（键表见 `IOP/README.md` 第 4 节） | `IOPConfig.load()` | 回落 `config.py` 内置默认值 |
| SFTP 写入 | `sftp_avl2db/.env`（68 必需键 + 8 个可选 `<AVL>_DROP_BEFORE_INSERT` 覆盖键） | `load_profiles()` | 缺任一必需键直接 fail-fast |
| 调用量统计 | `call_stat/.env`（4 键；业务 key 为代码常量，不进配置） | `load_config()` | 缺文件告警；缺键静默回落 `config.py` 内置默认值，仅显式写了非法值才告警 |
| 请求采集 / 每日导出 | `req_log/.env`（6 键：库名、导出目录、保留天数、导出小时、AVL 前缀、空文件开关） | `load_config()` | 缺文件告警；缺键静默回落内置默认值，仅显式写了非法值才告警 |
| AVL 回传 SFTP | `sftp_avl2db/.env` 的公共 5 键（与拉取任务同一份） | `load_sftp_config()` | 缺任一键 fail-fast；上传目录即现有 `SFTP_REMOTE_PATH`，不新增路径配置 |
| 在线读取 | `services/.env`（7 键） | `db_config.load()` | 回落 `db_config.py` 代码内默认值 |
| 维表写入 | `local_excel2db/registry.json`（5 张表，含新兜底 3 张） | `load_registry()` | 配置损坏退出码 2 |
| 在线服务 | 项目根 `.env` | `app_config.resolve_port()`（内部调 `load_config()`） | 端口键 `CRM_PORT`，默认 `8989`；`LOG_DIR`、`MARKET_ASSISTANT_URL` 仍是 `main.py` 顶部常量，端口非法时启动 fail-fast |

**根 `.env` 与各包 `.env` 同语法**：只认整行 `#` 注释与 `KEY=VALUE`，不支持引号、行内注释、`${VAR}` 插值；都不读系统环境变量。仓库随附的 `.env` 为实际生效字符串；`.env.example` 是带注释的键模板，其中 `sftp_avl2db/.env.example` 与同目录 `.env` 的 68 个必需键逐键同值，差异只在可选键（`.env` 另含 8 个 `<AVL>_DROP_BEFORE_INSERT` 覆盖键，见第 10.2 节）；改完配置重启对应进程生效（配置对象首次加载后冻结）。

关键键名：

- `IOP/.env`：`IOP_TOKEN_HOST/PORT/ID/SECRET`、`IOP_CUSTINFO_HOST/PORT/VERSION/TYPE`、`IOP_TIMEOUT_TOTAL/CONNECT/SOCK_READ`、`IOP_RETRY_MAX_ATTEMPTS/BACKOFF_BASE/BACKOFF_FACTOR/BACKOFF_MAX/COOLDOWN`、`IOP_LIFETIME_DEFAULT_EXPIRES_IN/REFRESH_BUFFER/MIN_LIFETIME/MAX_EXPIRES_IN`、`IOP_LABELS_RETRY_ENABLED/MAX_ATTEMPTS/CODES/KEYWORDS`（标签查询遇「系统繁忙」等瞬时故障时，在一次业务调用内有限次重试，退避复用 `IOP_RETRY_BACKOFF_*`）。
- `services/.env`：`AVL_DB_ROOT`、`DIMENSIONS_DB`、`LOSS_CONTROL_NUM_TABLES`、`F09633_NUM_TABLES`，以及按业务分别配置的新鲜度窗口 `OPPORTUNITY_RECALL_FRESHNESS_WINDOW_DAYS`（默认 `2`）、`LOSS_CONTROL_FRESHNESS_WINDOW_DAYS`（默认 `2`）、`DIAGNOSIS_FRESHNESS_WINDOW_DAYS`（默认 `0`，关闭过滤）。
- `call_stat/.env`：`CALL_STAT_FLUSH_THRESHOLD`（默认 100）、`CALL_STAT_QUERY_PATH`（默认 `/api/callStat`）、`CALL_STAT_DB_FILENAME`（默认 `call_sum.db`）、`CALL_STAT_EXPORT_DIRNAME`（默认 `export`）。分业务统计**不新增配置键**：六个业务 key 由 `call_stat/business.py::BUSINESS_KEYS` 与 `services/routing.py::BUSINESS_KEY_BY_TYPE` 两份声明同步维护，详见 [`call_stat/Readme.md`](call_stat/Readme.md) 第 1 节。
- `req_log/.env`：`REQ_LOG_DB_FILENAME`（默认 `req_log.db`）、`REQ_LOG_EXPORT_DIRNAME`（`export`）、`REQ_LOG_RETENTION_DAYS`（`30`）、`REQ_LOG_EXPORT_HOUR`（`1`）、`REQ_LOG_AVL_PREFIX`（`WA0636`）、`REQ_LOG_SKIP_EMPTY_EXPORT`（`0`）。SFTP 上传不在这里配：复用 `sftp_avl2db/.env` 的 `SFTP_REMOTE_PATH` 现有目录，详见 [`req_log/README.md`](req_log/README.md) 第 3、5、7 节。
- `sftp_avl2db/.env`：SFTP 公共 5 项 + 全局模式开关 `AVL_DROP_BEFORE_INSERT`（`0` 关闭 / `1` 开启；开启后写入最新 AVL 前按 AVL 重建目标表，其中分表且开启的 `F09633` 走双套表原子切换而非 DROP，见第 3 节；可用 `<AVL>_DROP_BEFORE_INSERT` 覆盖）+ 每个 AVL 的 `<AVL>_BATCH_SIZE / _DATA_EXPIRE_DAYS / _LOCAL_FILE_EXPIRE_DAYS / _POLL_INTERVAL_SECONDS / _PURGE_CYCLE_DAYS`，分表 AVL 另加 `<AVL>_NUM_TABLES`；无项目级键。诊断 8 张表的 `_DATA_EXPIRE_DAYS` 统一为 `365`，商机 / 控损仍为 `3`。所有 AVL 的写入连接固定 `WAL + synchronous=NORMAL`，原子切换事务完整可回滚；详见 `sftp_avl2db/README.md` 第 5 节。

**在线服务端口**：唯一来源是**项目根 `.env`** 的 `CRM_PORT`（默认 `8989`），由 `app_config.resolve_port()`（内部调 `load_config()`）解析。`main.py` 的 `FASTAPI_CONFIG["port"]` 与 `run.sh` 的 `-p` 映射都取这一份值，改端口只改这一行，并删除重建容器（`docker rm -f crm5 && ./run.sh`）后生效，`docker restart` 不重算 `-p` 映射；不必改代码；与其它包的 `.env` 一样，不读系统环境变量。刻意不传 `--env-file` 与 `-e CRM_PORT`，避免创建容器时固化配置。

```bash
# 项目根 .env：把 8989 改成 9100，重建容器即监听 9100（-p 固化，restart 不重算）
CRM_PORT=8989

docker rm -f crm5 && ./run.sh                                       # 从 .env 读 CRM_PORT 生成 -p 映射
./run.sh python -c "from app_config import load_config; print(load_config())"   # 一次性任务，查看当前生效值
```

缺文件告警、缺键静默回落 `8989`；显式写了非整数或超出 `1~65535` 会在启动时抛 `ValueError` 直接退出，不静默回落（端口写错会让服务起在意外端口上）。根 `.env` 不含凭据、无需按 §10.2 替换，`.gitignore` 已放行根目录 `.env` 入库。改了端口后，冒烟脚本要同步设 `CRM_SMOKE_BASE_URL`（见 `tests/README.md`），否则仍打默认 `8989`。

## 5. 在线 API 契约

### POST `/api/speechQryService`

请求体（`Args` / `ProductIds`，pydantic 模型）：

```json
{"sceneId": "", "telnum": "15020868271", "staffid": "S001", "productId": [{"id": "202608041615335173"}]}
```

- `sceneId` 由 `Args` 声明（默认空串），`marketAssistant` 不读取它，不参与路由、标签与响应组装。
- `telnum`：非空、11 位数字；`productId`：非空数组，每项 `id` 非空。
- `staffid`（CRM 工号，可选）：**允许不传、传 `null`、传 `""`**，三者统一归一为空串，不参与任何入参校验、也不会触发 `RequestValidationError`；只在请求采集日志里作为 `staffid` 字段落库。非空值原样采集（不做格式 / 长度校验）。
- 违反校验统一返回 HTTP 200，分三类，处理器都注册在 `src/exceptions.py::register_errors_handlers()`：
  - `telnumError` → `{"res_code": 1, "res_desc": "电话号输入不正确", "result": ""}`
  - `productIdError` → `{"res_code": 1, "res_desc": "产品ID输入不正确", "result": ""}`
  - 请求体字段类型错误（如 `productId` 传字符串而非数组）触发 `RequestValidationError` → `{"res_code": 1, "res_desc": "参数校验错误", "result": "<str(exc) 原文>"}`，**`result` 非空**。
- 前两类由字段校验器抛出，第三类由 pydantic 抛出；`ProductIds.id` 默认 `""`、`Args.productId` 默认 `[]`，所以「缺 id 字段 / 整个 productId 缺失」会落到 `productIdError`，不会走 `RequestValidationError`。

成功响应：

```json
{
  "res_code": 0, "res_desc": "",
  "result": {"allScripts": [
    {"productId": "...", "productName": "...", "script": "...", "code": "0"}
  ]}
}
```

`code` 按产品对象类型判定：`"0"` 为五类业务对象带话术；`"2"` 为兜底对象，`productName` 与 `script` 均为空。不能按 `product_name` 是否为空判定。

### GET `/api/callStat`

- 参数 `date=YYYY-MM-DD` 或 `month=YYYY-MM`，必须且只能提供一个；可选 `business=<key>` 只筛某一业务。格式非法返回 `res_code: 1`。
- **总量口径**（老字段形状不变）：单日 `{"date": "2026-11-16", "callCount": 123}`；整月 `{"month": "2026-11", "days": [{"date": "2026-11-01", "callCount": 0}, ...]}`（补齐整月）。
- **分业务口径**：不传 `business` 时，单日响应追加 `byBusiness`（六类各一个整数，补 0），整月 `days` 每天追加 `byBusiness`；传 `business` 时 `callCount` 只给该业务量，响应带 `business` 回显。六类 key：`opportunity_recall`（商机回捞）、`loss_control`（控损）、`diagnosis`（诊断）、`new_fallback`（新兜底）、`selling_point`（旧兜底·卖点维表话术）、`raw`（兜底 `code: "2"`）。
- 两个口径分母不同：`callCount` 是 HTTP 访问次数（含本 GET），`byBusiness` 合计是主链路 `productId` 命中次数（本 GET 不计入）。一次带 N 个 `productId` 的请求，总量 +1、分业务合计 +N。
- 该 GET 自身也计入总量，但计数在 `finally` 阶段，本次返回值不含本次请求；它不产生分业务计数。
- 完整示例见 [`call_stat/Readme.md`](call_stat/Readme.md) 第 8 节。

### 请求采集与每日 AVL 回传（旁路，不改变上述响应契约）

每次进入 `POST /api/speechQryService` 编排的请求，旁路采集
`op_time, req_time, staffid, product_no, strategy_id` 五个字段；**一个请求中
`productId` 列表有 3 个 id 就写 3 条记录**，`product_no` 是入参手机号
`telnum`，`strategy_id` 是列表里的每一个 `id`。采集失败只记日志，响应不变。

每日凌晨 1 点，独立进程把**前一天的全量**采集日志导出成
`WA0636<yyyyMMdd>000000.AVL`（`yyyyMMdd` 为数据日，即前一天），无题头、
5 字段按上述顺序以 tab 分隔，`op_time` 为 `yyyy-mm-dd`、`req_time` 为
`yyyy-mm-dd HH:MM:SS`，再经 SFTP 传到 `sftp_avl2db/.env` 里现有的
`SFTP_REMOTE_PATH` 目录。存储采用**每天新建一张表**（最多 30 天）而非单表，
选型对比与待业务确认项见 [`req_log/README.md`](req_log/README.md) 第 3 节。

## 6. 请求编排（`main.py::marketAssistant`）

1. 模块级创建唯一 `IOPClient(logger=my_log)`（注入在线进程文件日志，不注入则 IOP 失败全静默）；FastAPI `lifespan` 的 startup / shutdown 分别 `await iop_client.start()` / `await iop_client.aclose()`。`start()` 会尽力预热 token 并启动后台续期任务，`aclose()` 取消该任务；预热超时不阻塞服务启动。startup 还先调 `call_stat.startup()` 建表并恢复当天已落库基数（打 INFO 日志），shutdown 在 `finally` 里调 `call_stat.flush()` 补齐不足阈值的尾部增量（`uvicorn` 的 SIGTERM 退出路径不经过 `atexit`）。
2. 请求进入编排后先旁路采集：`req_log.record_request(staffid, telnum, [one.id for one in args.productId])`，一次请求按 `productId` 拆成 N 行、一个事务写进当天 `req_log_YYYYMMDD` 表；异常只记日志，不阻断后续编排（详见第 5 节与 `req_log/README.md`）。
3. 请求内创建 `IopLabelProvider`（函数局部变量）：标签属于单个手机号，同请求最多查 1 次 IOP，任何失败降级 `{}`，不跨请求共享。
4. 循环外读三次 `dimensions.db`（各 1 次 `mode=ro`、无进程级缓存）：`load_selling_points(全部 productId)` 批量 `IN` 查 `selling_points` 得 `{product_id: SellingPointRow}`；`load_label_name_mapping()` 全表读 `label_name_mapping` 得 `{label_id: 营销助手显示名字}`（由「标签转换维表.xlsx」写出）；`load_new_fallback(全部 productId)` 一次连接读新兜底三表得 `{product_id: NewFallbackRows}`（由 `product_info_and_scripts.xlsx` 写出）。
5. 逐个 `productId`：`services.routing.need_labels(id)` 决定是否取标签（商机回捞、诊断链路、新兜底与旧兜底卖点话术都查，控损不查；诊断无静态 ID 白名单，除控损外均需标签），再调 `services.build_product_object(id, telnum, custom_label_info=..., selling_points=..., label_name_mapping=..., new_fallback=...)` 完成路由、取数与对象构造。提供者保证整请求最多查 1 次 IOP；IOP 客户端内部对「系统繁忙」等瞬时故障的有限次重试属于这一次调用内部，不增加请求级调用次数、不跨请求共享标签。
6. 按对象类型组装 `allScripts`；业务库未就绪时商机 / 控损仍按空记录出话术，诊断返回 `None` 后先由**新兜底**接手，新兜底数据不全再由**旧兜底**（卖点话术）接手。同一循环里按对象类型调 `call_stat.record_business_call(business_key_of(product_obj))`，一个 `productId` 计一次分业务量（与判定 `code` 共用同一组 `isinstance`）；该埋点是旁路，异常只记日志、不影响话术响应。

只有商机对象持有 `AuxiliaryPortrait` 组件；控损、诊断、新兜底、旧兜底、兜底都不拼画像。诊断链路用请求级 IOP 标签把三类话术里的 `#标签名&` 换成 `ITEMVALUE`；新兜底用标签求「判断条件」并替换营销话术里的 `#标签ID&`；旧兜底卖点话术不持有画像组件，但会用维表「标签ID」子集 + IOP 返回 + `label_name_mapping` 算出上一版格式的【辅助画像】字符串，并据此选标签专属话术。诊断与新兜底做话术原文的占位符替换，旧兜底不做。

## 7. 六类路由（五类业务 + 兜底，顺序不可调换）

`services/routing.py::build_product_object()` 是唯一对象工厂。

| 顺序 | 条件（`product_id`） | 数据源 | 业务对象 |
|---|---|---|---|
| 1 | `202608041615335173` / `172` / `174`（商机回捞，映射 `F09554/F09555/F09556`） | `reader.query(avl, telnum)` 单条 | `ProductInfoByOpportunityRecall` |
| 2 | `202609180955095402`（控损，映射 `F09591`） | `reader.query(avl, telnum)` 单条，命中即返回 | `ProductInfoByLossControl` |
| 3 | 诊断（由 `F09629` 动态命中，无静态 product_id 映射） | `diagnosis.build_diagnosis_record()`：8 表（7 表关联 + `F09635` 标签反查），任一环节为空返回 `None`；**场景交集为空不返回 `None`，改为取消两段输出** | `ProductInfoByDiagnosis` |
| 4 | 诊断返回 `None`（或前面均未命中） | `new_fallback_script.build_new_fallback_object()`：**新兜底**，消费 `product_info_and_scripts.xlsx` 三表原始行 + 请求级 IOP 标签，按诊断同款四段格式输出（无【痛点诊断】）；数据不全返回 `None` | `ProductInfoByNewFallback` |
| 5 | 新兜底返回 `None`（或前面均未命中） | `selling_point_script.build_selling_point_object()`：**旧兜底**，只消费 `selling_points` 一行 | `ProductInfoBySellingPoint` |
| 6 | 其余全部 | — | `ProductInfoRaw`（`code: "2"`） |

- `product_id → AVL 前缀` 的两张静态表集中在 `services/routing.py`；`reader.py` 只认 AVL 前缀，不知道产品 ID。
- 商机 / 控损命中即返回；`reader.query` 返回 `{}` 时按空记录出话术，不落到诊断 / 新兜底 / 旧兜底 / 兜底。
- 诊断的 `F09629`（`DIM_MARKET_PRODUCT_BUSINESS_ONCE`）本身即「产品ID → 策略 / 产品」映射表；诊断只认自己的 8 张表，任一查询空或有效输出全空时返回 `None`，由路由继续先问**新兜底**、再问**旧兜底**（卖点话术），诊断自己不拼维表话术。**场景交集为空不返回 `None`**：跳过 F09627 / F09630，整段取消【痛点诊断】【切入话术】（不是填「无」），【资费摘要】【营销话术】【挽留话术】照常输出，仍 `code: "0"`、不进兜底。卖点话术只消费维表一行，**维表中无该 `product_id`，或有该行但 `product_name`（产品名称）为空时**工厂返回 `None`，才落第 6 类（`code: "2"`）。边界实现见 `services/selling_point_script/logic.py::extract_selling_point_fields()`；新兜底的完整性判定见 `services/new_fallback_script/logic.py::extract_new_fallback_fields()`。
- `selling_points` / `new_fallback` 都不参与路由判定，只作为数据透传给对象工厂；诊断分支只收 `custom_label_info`，新兜底分支收三表原始行 + `custom_label_info`，旧兜底分支收 `selling_points` + `custom_label_info` + `label_name_mapping`。

## 8. 业务话术规则

| 业务 | 话术结构 | 关键规则 |
|---|---|---|
| 商机回捞 | 四段【通话总结 / 用户需求 / 已推荐政策 / 拒绝原因】HTML | 记录缺失 / 空值填「无」；末尾按需追加【辅助画像】 |
| 控损 | `strategy_name` 自定义标签转 HTML | 无记录输出「无历史话术记录」；大模块之间保留空行（`<br><br>`），如「一、客户诊断」与「二、挽留策略」 |
| 诊断 | 五段【痛点诊断 / 切入话术 / 资费摘要 / 营销话术 / 挽留话术】HTML | 空值填「无」；**【资费摘要】整段标红（标题 + 内容）**、其余四段标题标蓝（`<strong><span style="color:blue;">【标题】</span></strong>`，内容不变）、**挽留话术的拒绝原因不标蓝（只加粗）**；`F09629.BUSINESS_NAME` 仍按【】内外拆出资费名称 / 资费摘要（同时支持 ASCII `[]`），资费名称只进 record 供命中判定与日志、不再输出；只认 8 张表；**【挽留话术】只从 F09632 召回的「拒绝原因 + 挽留话术」里随机输出一条**（按配对整条抽，不拆开），痛点诊断输出全部召回的 REASON 并按首次出现去重（上游同键重复行的兜底），营销话术仍输出全部召回；**场景交集为空时整段取消【痛点诊断】【切入话术】两段（不是输出内容为空），其余三段照常输出** |
| 新兜底 | 四段【切入话术 / 资费摘要 / 营销话术 / 挽留话术】HTML | 诊断与旧兜底之间新增的一层；**输出直接复用诊断的 `build_output_script(omit=(\"痛点诊断\",))`，与诊断逐字符同格式**，唯一结构差异是不出【痛点诊断】。取数来自 `product_info_and_scripts.xlsx` 三张表：切入话术按「判断条件」+「标签ID」求值，多条命中**按表顺序取第一条**，全不命中用「无标签兜底」行；资费摘要取「最新生产数据」的「产品名称」按诊断同口径拆掉【】/[] 后的【】外文本（资费名称不输出）；营销话术解析 JSON 后把个性化主版本里的 `#标签ID&` 换成标签值、保留原文单位，任一标签值缺失整段改用「通用兜底版本话术」；挽留话术召回多行随机取一行，`拒绝原因` 作加粗前缀。`productName` 取「产品名称」。三表无该 `product_id`、四段任一为空、`生成状态 != success`、缺少「无标签兜底」行 → 继续**旧兜底** |
| 旧兜底（卖点维表话术） | 四段【辅助画像 / 切入话术 / 卖点 / 挽留话术】，空段整段不出现 | 与诊断平级的独立业务，不读诊断 8 表；**输出格式逐字符复现上一版 `ProductInfoRewrite` 的 HTML 形状，唯一差异是出口把全部换行转成 `<br>`**：段间 / 段内真实换行在 `build_output_script()` 末尾统一转 `<br>`（与商机 / 控损一致，最终不含 `\n`）、`【xxx】` 包 `<strong>`、切入 / 挽留前缀蓝色 span、卖点首段标红 + 标题加粗。db 列 → 段：「产品名称」→ 响应 `productName`；「生成话术」→【卖点】；「兜底话术」→【切入话术】/【挽留话术】；「匹配结果2」为空时仅当「兜底话术」为空且「标签0」非空才回退输出兜底组，否则不输出切入 / 挽留；「标签ID」+ IOP 返回 + `label_name_mapping` →【辅助画像】，IOP 命中「匹配结果2」里的 ID 时改用对应「标签N」话术；不做 `#标签名&` 字段替换 |

- 诊断标签替换：切入 / 营销 / 挽留三段话术里的 `#标签名&`（如 `#客运个性化运营标签34&`）统一替换——按标签名查第 8 张表 `F09635`（主键 `tag_name`）得 `tag_id`，它即 IOP 返回的 `ITEMCODE`，用该 ITEMCODE 对应的 `ITEMVALUE` 替换整个占位符；**只作用于诊断成功 record**。旧兜底卖点话术模块的原文不存在待替换字段，不收集、不替换、逐字符输出；新兜底另走 `#标签ID&`（直接是 IOP 的 ITEMCODE，不查 `F09635`），任一占位符取不到值就整段改用「通用兜底版本话术」。标签名未登记、`ITEMCODE` 不存在、`ITEMVALUE` 为 `None` 或 IOP 降级 `{}` 时诊断里的占位符原样保留。挽留段的随机选取只发生在输出拼装阶段：`retain_pairs` 仍是全量召回，标签替换对全集生效，被选中的那条一定已完成替换。
- 辅助画像：商机侧 `build_auxiliary_portrait()` 按 `标签名: <strong><span style="color:blue;">值</span></strong>; ` 逐项拼接，跳过空值，末尾加 `【辅助画像】` 前缀并 `rstrip`；卖点话术侧 `selling_point_script.build_auxiliary_portrait()` 额外套用上一版硬编码转换（显示名映射 / `0.00→无` / 加元 / 加 M / 是否 / 降档阈值标红 / 同名去重），HTML 形状一致。空输入返回空串，不追加该段。
- 标签 ID 子集来自卖点维表 `selling_points.label_id`（换行 / 竖线 / 逗号 / 分号及全角变体拆分、去空、保序去重），IOP 返回决定名称与值；维表决定「查哪些 ID」，IOP 决定「叫什么、值是多少」，`label_name_mapping` 表（由「标签转换维表.xlsx」写出）把 IOP 的 `ITEMNAME` 换成营销助手显示名。
- `productName`：诊断取 `record['business_name']` 原文（即 `F09629.BUSINESS_NAME`）；新兜底取「最新生产数据」的「产品名称」原文（【资费摘要】取按诊断同口径拆掉【】后的剩余文本）；旧兜底卖点话术取维表「产品名称」原文（不拆资费名称 / 摘要，也不进 `output_script`）。
- 不复刻离线解析，直接把 `dimensions.db` 转好的 `TEXT` 原文做格式转换。
- 库里所有话术 / 标签列只存原始文本，拆分与解析都在在线读取侧完成，不写回解析结果。

### 实现级规格索引（重建逐字符行为时按此取）

| 规格 | 落点 |
|---|---|
| 五类业务对象的 HTML 逐字模板、控损自定义标签解析栈、辅助画像拼接 | [`services/README.md` 第 9 节](services/README.md) |
| 商机回捞 12 列 / 控损 5 列的完整列名、类型与解析消费字段 | [`sftp_avl2db/README.md` 第 7 节](sftp_avl2db/README.md) |
| `sftp_avl2db/.env` 68 个键的完整键名与当前取值 | [`sftp_avl2db/README.md` 第 5 节](sftp_avl2db/README.md) |
| 诊断常量、正则、排序键、7 表关联精确调用、诊断不适用条件、卖点话术的 db 字段映射与上一版输出格式逐字符规格 | [`services/README.md` 第 6 节](services/README.md) |

## 9. 降级总表

| 触发 | 行为 |
|---|---|
| 业务库缺失 / AVL 未注册 / 查询异常 | `reader` 返回 `{}` / `[]`；商机 / 控损按空记录出话术（仍 `code: "0"`），诊断返回 `None` → 新兜底 → 旧兜底，API 不 500 |
| 分表 AVL 的 `where` 缺标量 `product_no` | 定位不到分表，返回 `[]`，不广播、不抛异常 |
| 诊断 7 表关联任一为空 / 有效输出全空 | 诊断返回 `None`；路由先问**新兜底**（诊断同款四段），新兜底数据不全才问**旧兜底**（辅助画像 / 切入 / 卖点 / 挽留），都是 `code: "0"` |
| 新兜底三表无该 `product_id` / 四段任一为空 / `生成状态 != success` / 缺「无标签兜底」行 | 新兜底返回 `None` → **继续使用旧兜底逻辑**；判定在进诊断模板之前完成，不会输出四段带「无」的话术 |
| 新兜底维表缺表 / 列漂移 / 查询异常 | `load_new_fallback()` 降级 `{}` → 新兜底整体不命中 → 旧兜底 |
| 场景交集为空 | 诊断仍返回对象（`code: "0"`），整段取消【痛点诊断】【切入话术】两段，【资费摘要】【营销话术】【挽留话术】照常输出，**不进入兜底** |
| 维表中无该 `product_id` 或产品名称为空 | 旧兜底工厂返回 `None`，落 `ProductInfoRaw`（`code: "2"`） |
| 卖点话术原文为空 /「匹配结果2」为空 | 「匹配结果2」为空时仅当「兜底话术」为空且「标签0」非空才回退「标签0」原文输出兜底组，其余情况切入 / 挽留段整段不出现、只留【卖点】；不填「无」，不回退其它「标签N」 |
| 卖点维表库缺失 / 列漂移 / 查询异常 | `dimensions` 降级 `{}`，商机辅助画像为空，卖点话术无行可用 → `code: "2"`，其余话术段照常；`label_name_mapping` 表缺失同样降级 `{}`，辅助画像直接用 IOP 原名 |
| IOP token / 标签超时、连接失败、响应异常、冷却期 | 重试退避后降级 `{}`，不阻塞其它并发请求；商机画像为空，诊断话术里的 `#标签名&` 原样保留；**卖点话术同样受影响**：无【辅助画像】段，且切入 / 挽留话术回落「兜底话术」组。降级原因（status）记进 `log/`，标签端点明确返回 token 失效时自动 invalidate + 重刷 + 重试一次，不再带病跑完整个有效期；标签端点返回「系统繁忙」等瞬时故障（`res_code=99990060` / `System is busy`、HTTP 5xx / 429、网络异常、响应结构异常）时，按 `IOP_LABELS_RETRY_*` 在**同一次业务调用内**有限次重试（默认 3 次含首次、指数退避），成功即正常出标签、全失败才降级 `{}`，`ok_empty` / 确定性业务错误不重试 |
| 调用量库写入 / 启动读取失败 | 总量保留 `_PENDING`、分业务保留 `_BUSINESS_PENDING` 下轮重试，或基数按 0 恢复，服务照常启动 |
| 分业务统计埋点异常 / 非法业务 key | 只记日志或降级计入 `raw`，不抛给 `marketAssistant`，话术响应不受影响 |
| 维表 xlsx 缺失 / 缺必需表头列 | 写入侧告警跳过本表，保留上次成功版本，下轮重试 |
| 请求采集日志落库失败 | 本次请求的 N 行不采集（只告警），不抛给 `marketAssistant`，话术响应不受影响；不补写 |
| 每日 AVL 导出 / SFTP 上传失败 | 不写 `req_log_meta` 成功标记，下轮触发或进程重启补偿重试同一数据日；已导出的本地文件可重跑覆盖 |

细目见 [`services/README.md`](services/README.md)、[`IOP/README.md`](IOP/README.md)、[`call_stat/Readme.md`](call_stat/Readme.md)、[`req_log/README.md`](req_log/README.md)、[`local_excel2db/README.md`](local_excel2db/README.md)。

## 10. 部署与运行

### 10.1 安装与镜像

本仓库只以容器形式交付：宿主只需有 docker，依赖已装在镜像层（`python:3.12-slim`，
`Dockerfile` 设 `TZ=Asia/Shanghai`、`EXPOSE 8989`、`USER 1000:1000`，默认 `CMD ["full"]`）。
平台要求见第 1 节（仅 Linux / Unix）。

```bash
docker build -t aiassistantcrm:v5.0 .     # 或 docker load -i aiassistantcrm-v50-image.tar
./run.sh                                  # 唯一启动入口，详见 how_to_run.txt
```

镜像内置 `HEALTHCHECK`：`--interval=30s --timeout=5s --start-period=60s --retries=3`，命令用 `app_config.resolve_port()` 取 `/app/.env` 的 `CRM_PORT` 后向 `127.0.0.1` 建连；端口自检与 `FASTAPI_CONFIG["port"]` 取同一份配置。

`docker-entrypoint.sh` 作为 PID 1，由镜像 `ENTRYPOINT ["sh","/app/docker-entrypoint.sh"]` 从挂载目录读取，按首参分派：`full`（默认，12 个 `python3 -m sftp_avl2db --task <AVL>` + 1 个 `python3 -m local_excel2db` + 1 个 `python3 -m req_log` + `python3 main.py`，共 15 个进程，AVL 清单与第 10.5 节一致）、`api`（只 `exec python3 main.py`）、`shell`（`exec /bin/sh`）、其它原样 `exec`（`./run.sh` 带参数的一次性任务走这里）。端口只由 `/app/.env` 的 `CRM_PORT` 决定，`run.sh` 读同一键做 `-p` 映射；脚本不再写回 `.env`，`app_config.load_config()` 仍只读 `.env`、不读系统环境变量。整目录挂载时脚本校验 `app_config.py` 与 `local_excel2db/registry.json` 存在，`local_excel2db/runtime/sqlite_db/dimensions.db` 缺失时自动执行 `python3 -m local_excel2db --once`。镜像构建时 `Dockerfile` 会用各包 `.env.example` 初始化缺失的 `.env`，凭据替换仍按 10.2 节执行。`full` 模式下 API 是主进程，脚本 `wait "$api_pid"` 等它退出即容器退出；`TERM` / `INT` 由 `trap terminate` 转发给 12 个写入进程、维表进程与每日 AVL 导出进程后收尾。

### 10.2 凭据替换（首次部署必做）

仓库随附的项目根、`IOP/`、`services/`、`call_stat/`、`req_log/` 五对 `.env` 与 `.env.example` 逐键同值；`sftp_avl2db/` 一对只差键集合：`.env` 比 `.env.example` 多 8 个可选键（`<AVL>_DROP_BEFORE_INSERT` 覆盖键，诊断 8 张表均为 `1`），68 个必需键逐键同值（其中 `F09591_BATCH_SIZE` 与 `F09633_BATCH_SIZE` 均为 `100000`）。`IOP/config.py::_SPECS` 里还内置了一份实际生效的 token 端点地址与凭据。因此直接 `cp .env.example .env` 会原样带入仓库里的明文串，必须逐项替换：

| 文件 | 要替换的键 |
|---|---|
| `sftp_avl2db/.env` 与 `.env.example` | `SFTP_HOST` / `SFTP_PORT` / `SFTP_USERNAME` / `SFTP_PASSWORD` / `SFTP_REMOTE_PATH` |
| `IOP/.env` 与 `.env.example` | `IOP_TOKEN_HOST` / `IOP_TOKEN_PORT` / `IOP_TOKEN_ID` / `IOP_TOKEN_SECRET` / `IOP_CUSTINFO_HOST` / `IOP_CUSTINFO_PORT` |
| `IOP/config.py::_SPECS` | 上表所列 6 个键对应的内置默认值；`.env` 缺文件 / 缺键 / 空值 / 写成 `<...>` 占位符时回落这些内置值 |

最后一处不能漏：`.env` 缺键、空值或写成 `<...>` 占位符时会**回落到 `_SPECS` 的内置值**（见 `IOP/README.md` 第 4 节），只改 `.env` 并不能保证生效值已换掉。生产环境不要把 `.env` 再提交进版本库。

项目根 `.env` 的 `CRM_PORT` 只控制在线服务监听端口，不含任何凭据，首次部署按需改端口即可，不参与上表的凭据替换。

**外部依赖获取口径（属外部依赖）**：上表所列 `SFTP_HOST` / `SFTP_PORT` / `SFTP_USERNAME` / `SFTP_PASSWORD` / `SFTP_REMOTE_PATH` 与 `IOP_TOKEN_HOST` / `IOP_TOKEN_PORT` / `IOP_TOKEN_ID` / `IOP_TOKEN_SECRET` / `IOP_CUSTINFO_HOST` / `IOP_CUSTINFO_PORT` 的获取渠道：<待填写：上游接口人或运维交付渠道>；责任人：<待填写：配置管理员>；缺失行为：SFTP 侧缺任一键启动时 fail-fast，IOP 侧缺文件 / 缺键 / 空值回落 `IOP/config.py::_SPECS` 内置值。
- 上游标签 ITEMCODE 字典（属外部依赖，见 `services/README.md` 第 6.3 节）：获取渠道 <待填写：上游标签字典 / 接口人>；责任人 <待填写：配置管理员>；缺失行为：维表「标签ID」子集未命中这些 ITEMCODE 时对应硬编码转换不生效，画像按 IOP 原值输出。

### 10.3 首次上线顺序

本仓库只以容器形式交付：以下命令统一经 `./run.sh` 的**带参数一次性任务分支**在容器内执行
（`docker run --rm`，共用同一份挂载代码 / `.env` / uid，不起 15 个常驻进程、不映射端口）。
依赖装在镜像层，宿主只需有 docker。完整用法见 [`how_to_run.txt`](how_to_run.txt)。

1. **先建维表库**：`./run.sh python -m local_excel2db --once`。输入是仓库根 `excels/` 已预置的三张 xlsx（`卖点维表.xlsx` / `标签转换维表.xlsx` / `product_info_and_scripts.xlsx`），确认产出 `local_excel2db/runtime/sqlite_db/dimensions.db` 且 `selling_points` 与新兜底三表都有行。实际部署时镜像已预灌该库，入口脚本也会在缺失时自动 `--once`。
2. **再灌业务库**：12 个 AVL 各跑一次带 `--date` 的单次补跑（按上游实际文件日期逐个补），产出 `sftp_avl2db/runtime/sqlite_db/{project}/{AVL}.db` 与库内 `_avl_meta` 批次水位。改过分表数（`F09591` / `F09633`）必须重灌对应 AVL 全量。 上游 AVL 数据文件（属外部依赖）：获取渠道 <待填写：上游投递目录 / 接口人>，责任人 <待填写：数据提供方>，真实文件日期 <待填写：YYYYMMDD>；未取得文件时不臆造日期，常驻进程会在文件到达后自动拉取。
3. **最后起常驻进程**：`./run.sh`（镜像 `CMD ["full"]`，`docker-entrypoint.sh` 用 `&` 起 12 个 `--task` 写入进程 + `local_excel2db` + `req_log` + `main.py`，共 15 个，见第 1 节与 §10.5）。`req_log` 进程起来后若当天已过 01:00 且前一天未导出，会先补偿一次。
4. 业务库尚未就绪也允许先起在线服务：商机 / 控损按空记录出话术（仍 `code: "0"`），诊断返回 `None` 后先由新兜底接手、数据不全再由旧兜底（卖点话术）接手，API 不会 500。

### 10.4 验收（重建成功的判定）

以下命令示例统一省略 `./run.sh` 前缀：均经一次性任务分支在容器内执行
（如 `./run.sh python -m req_log --self-check`）。标「起服务后」的冒烟脚本需先 `./run.sh` 起常驻容器。

```bash
python -m call_stat --self-check              # SELF-CHECK OK（含分业务统计断言）
python -m req_log --self-check                # SELF-CHECK OK（采集拆行 / AVL 格式 / 幂等 / 30 天清理）
python tests/check_diagnosis_offline.py      # ALL PASS（成立条件见第 11 节）
python tests/check_new_fallback.py           # ALL PASS：新兜底取数 / 格式 / 降级 / 路由顺序
python tests/check_purge_rotation.py         # ALL PASS
python tests/check_avl_freshness.py          # ALL PASS
python tests/check_drop_before_insert.py     # ALL PASS
# 起服务后：
python tests/check_param_validation.py
python tests/check_call_stat.py
python tests/check_online_api.py
```

起服务后的三个冒烟脚本只打印响应、不做自动断言：判定口径按本节「期望响应基线」逐条人工比对（非法入参恒 `res_code=1`；主链路与统计查询恒 `res_code=0`；`code` 按对象类型判定）。

期望响应基线（业务库为空时）：商机 3 个 ID 返回四段各填「无」的 HTML（`code: "0"`）；控损 `202609180955095402` 返回 `script: "无历史话术记录"`（`code: "0"`）；诊断返回 `None` 后先由新兜底接手（三表有该 `product_id` 且四段齐全、`生成状态` 为 `success`、有「无标签兜底」行时返回四段 HTML，`code: "0"`），新兜底数据不全再由旧兜底卖点话术接手——维表有该行且产品名称非空时返回与独立参照逐字符一致的 script（`code: "0"`），维表无该行或产品名称为空才 `code: "2"`；`res_code` 恒为 `0`，非法入参恒返回 HTTP 200 + `res_code: 1`。在线冒烟脚本只打印结果、结论靠人看，不是自动断言。

### 10.5 常驻进程与维护命令

一键脚本（放在项目根；镜像准备见 `how_to_run.txt`，依赖已装在镜像层，宿主只需有 docker）：

```bash
./run.sh                             # 启动 15 个常驻进程；入口脚本在 dimensions.db 缺失时先 --once 建库
docker logs -f crm5                  # 查看启动日志（15 个进程的 stdout 汇总在这里）
docker exec crm5 ps -ef | grep "python3 -m"   # 查看各常驻进程
docker stop crm5                     # 优雅停止（PID 1 的 trap 转发 TERM，让在线进程 flush 调用量）
docker restart crm5                  # 改 .env / *.py 后让新值生效，不需重新 build
docker rm -f crm5 && ./run.sh        # 改 CRM_PORT 或重建容器
```

可覆盖变量：`IMAGE` / `NAME` / `PORT` / `RUN_UID` / `RUN_GID`。启动前会自检镜像存在、
`.env` 齐全、项目根与各产物目录可写、无旧版 root 属主产物。

入口脚本用 `&` 后台化 15 个进程，**不写 PID 文件**，`log/startup/` 容器模式下为空；各组件自身日志仍在各自 `runtime/log/`。
`full` 分支的实际进程清单：

```bash
# 由 docker-entrypoint.sh 的 full 分支拉起，API 是主进程，它退出容器即退出
python3 -m sftp_avl2db --task F09554    # ×12：F09554 F09555 F09556 F09591 F09627 F09628
                                        #      F09629 F09630 F09631 F09632 F09633 F09635
python3 -m local_excel2db               # 卖点维表写入（默认 600s 轮询）
python3 -m req_log                      # 每日 01:00 导出前一天采集日志为 WA0636 AVL 并 SFTP 回传
python3 main.py                         # 在线 API（端口见项目根 .env 的 CRM_PORT）
```

带参数时 `./run.sh` 走一次性任务分支（`docker run --rm`，参数覆盖 CMD，落到入口脚本的
`*) exec "$@"`），例如 `./run.sh python -m req_log --self-check`。

常用维护命令（示例统一省略 `./run.sh` 前缀，均走一次性任务分支；
`--local-dir` 要落在 `/app` 挂载目录内，产物才会留到宿主机）：

```bash
python -m sftp_avl2db --task F09591 --date 20261110              # 单次补跑
python -m sftp_avl2db --task F09591 --date 20261110 --force-reload
python -m local_excel2db --once                                   # 只导一轮
python -m local_excel2db --once --force                          # 忽略指纹强制重导
python -m call_stat --date 2026-11-16                            # 查单日总量 + 全部分业务
python -m call_stat --date 2026-11-16 --business diagnosis       # 只看诊断业务
python -m call_stat --month 2026-11 --export                     # 导出 CSV（含业务列）
python -m call_stat --flush                                      # 落盘未达阈值增量
python -m req_log --date 20261215                                # 单次补跑导出某数据日（会连 SFTP）
python -m req_log --date 20261215 --local-dir /app/req_log/runtime/export   # 离线导出：不连 SFTP，只复制到挂载目录
python -m req_log --date 20261215 --force                         # 忽略已导出标记重跑
python -m req_log --purge                                        # 手动清理超过 30 天的天表
```

离线复跑 / 单测可注入 `--local-dir`、`--runtime-dir`、`--max-rounds`，产出隔离到临时目录；离线复跑仍会装配 `TaskLogger`，需装好 `loguru`（编程式调用 `cli.main(logger=...)` 或 `build_task(logger=InMemoryLogger())` 可注入替身）。部署时可把各包 `runtime/` 软链到独立数据盘，不要整目录覆盖包目录。改表名、列映射、主键或标签列数后须删除 `dimensions.db` 重建，并同步在线侧 `SELLING_POINTS_*` 声明。

## 11. 自检

以下命令示例统一省略 `./run.sh` 前缀，均经一次性任务分支在容器内执行；
冒烟类脚本需先 `./run.sh` 起常驻容器。

```bash
python -m call_stat --self-check                # 统计模块自检（临时库用完即删）
python -m req_log --self-check                  # 采集 / 导出模块自检（临时库用完即删，不连 SFTP）
python tests/check_diagnosis_offline.py        # 诊断端到端离线自检；缺在线依赖时第 7 段 SKIP，末尾仍打印 ALL PASS
python tests/check_new_fallback.py             # 新兜底：三表取数、四段格式、缺失回落旧兜底、六类路由顺序
python tests/check_legacy_output_parity.py    # 真实 dimensions.db 全量逐字符对照上一版；库不存在时 SKIP
python tests/check_purge_rotation.py           # 库表清理轮转自检，结论 ALL PASS
python tests/check_online_api.py               # 在线主链路冒烟（需先起服务）
python tests/check_param_validation.py         # 入参校验冒烟
python tests/check_call_stat.py                # 调用量 GET 冒烟
python tests/check_iop_direct.py 13900000000   # IOP 上游直连冒烟（打印降级 status）
python tests/check_iop_token_raw.py            # 抓 token 端点原始响应，核对 expires_in 字段/单位
python tests/check_iop_offline.py              # IOP 修复离线自检（不打真实上级）
```

`check_diagnosis_offline.py` 真正断言的是：`F09633` 建满 128 张分表、`product_no` 唯一、`SCENE`/`REASON` 分号融合按位置展开、号码不串表、按 `telnum` 精确定位且缺 `product_no` 时降级 `[]`；写入侧 / 在线侧分表口径一致；维表「标签ID」拆分与库缺失降级；商机画像端到端来自维表 → IOP；诊断 7 表关联与五段话术（新顺序 / 标题标蓝 / 资费摘要整段标红）、诊断不适用返回 `None`；平级卖点话术模块（**把上一版 `ProductInfoRewrite.output_script` 的逐字符期望固化成 `EXPECTED_LEGACY_OUTPUT`**，离线与在线两处断言相等；另用 `tests/legacy_output_reference.py` 直译上一版四个历史文件，对「有 IOP 返回 + `label_name_mapping` + 标签专属话术命中」的完整输出做 golden 逐字符比对；`tests/check_legacy_output_parity.py` 再用真实 `dimensions.db` 全量（当前 1361 个 product_id × 多组 IOP 返回 = 5121 次输出）做独立 oracle 对照，含辅助画像 896 次、不一致 0；切入 / 卖点 / 挽留的蓝 / 红 span 与加粗标题、段间 `\n`、「匹配结果2」为空不输出切入挽留、按标签选话术可选路径、降级边界与 `#标签名&` 原样保留）；业务库未就绪时商机 / 控损按空记录出话术；六类路由输出与 `code` 按对象类型判定；商机回捞与诊断链路共用请求级 IOP 标签（整请求最多 1 次）、`F09635` 按 `tag_name` 反查并把诊断三类话术里的 `#标签名&` 换成 `ITEMVALUE`（含降级保留）。

以下三条**不在任何自检脚本的断言里**，只由代码结构保证、需人工或另行验证，不要把它们算进 `ALL PASS`：`app.router.on_startup` 为空（lifespan 注册）、每请求只读 3 次 `dimensions.db`（`selling_points` + `label_name_mapping` + 新兜底三表）、请求间标签 / 画像隔离。调用量阈值落库、重启恢复、shutdown `flush()` 不丢尾部增量，以及分业务计数的落库 / 重启恢复 / `byBusiness` 响应形状，均由 `python -m call_stat --self-check` 独立断言，输出 `SELF-CHECK OK`；请求采集拆行、空工号、5 字段顺序与时间格式、`WA0636<yyyyMMdd>000000.AVL` 无题头 tab 格式、离线上传字节一致、导出幂等与 30 天天表清理，由 `python -m req_log --self-check` 独立断言（同样不连 SFTP、临时库用完即删）。

`tests/check_new_fallback.py` 单独断言新兜底：两侧表声明同步、三表取数与 `row_no` 顺序、资费摘要按诊断同口径拆【】且 `productName` 保留原文、四段格式与诊断模板逐字符一致、按表顺序取第一条命中、各种缺失判定回落旧兜底、六类路由顺序。

`ALL PASS` 有成立条件：`check_diagnosis_offline.py` 的第 1～6 段只用标准库 + 临时 SQLite，缺 `fastapi / pydantic / loguru / aiohttp / uvicorn` 任一都不会报错；第 7 段「在线路由」会打印全角括号的 `[SKIP] 未加载在线侧（{异常类型}: {异常信息}）`（异常类型随实际缺失的依赖变化，不只是 `uvicorn`），脚本末尾**仍然输出 `ALL PASS`**。因此 `ALL PASS` 只代表已执行段的断言通过；`import main` 与第 7 段的在线侧六类路由断言，必须先装齐在线依赖才会真正跑起来。`tests/README.md` 第 4 节也记录了这一跳过条件。

## 12. 文档索引

- [`requirements.txt`](requirements.txt)：运行依赖、版本下限与安装命令
- [`services/README.md`](services/README.md)：在线业务层分层、六类路由、读取配置、诊断 8 表取数与新兜底 / 旧兜底模块
- [`IOP/README.md`](IOP/README.md)：标签客户端的入口、请求链路、上游契约、配置、token 失效自愈与并发约束，以及「同样查询一次无辅助画像」的排查步骤
- [`sftp_avl2db/README.md`](sftp_avl2db/README.md)：AVL 注册、表结构、解析写入、清理轮转
- [`local_excel2db/README.md`](local_excel2db/README.md)：registry 配置、库表结构与导入流程
- [`call_stat/Readme.md`](call_stat/Readme.md)：调用量统计的存储、生命周期、GET 契约与自检
- [`req_log/README.md`](req_log/README.md)：请求采集日志的按天分表选型、字段与 AVL 导出契约、每日 01:00 调度 / SFTP 回传、配置与自检
- [`io_samples/README.md`](io_samples/README.md)：样例文件清单与离线复跑方式
- [`tests/README.md`](tests/README.md)：冒烟 / 自检脚本清单与运行方式
