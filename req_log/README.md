# req_log · 请求采集日志与每日 AVL 回传

对应需求：接口入参增加 `staffid`；接口请求时采集 5 个字段；每日凌晨 1 点把
**前一天全量**采集日志导出成 `WA0636<yyyyMMdd>000000.AVL`，通过 SFTP 传到
`sftp_avl2db/.env` 里**现有的** `SFTP_REMOTE_PATH` 目录。

配置、代码、运行时产物、说明全部锚在包内（按 `__file__` 定位，与启动 CWD 无关），
`import req_log` 零 I/O、零第三方依赖，含 I/O 的模块由 `__init__.py` 延迟导出。

```
req_log/.env            唯一配置来源（6 键）
req_log/runtime/        唯一产物目录（req_log.db / export/ / selftest/）
req_log/README.md       本文件
```

## 1. 目录分层

| 层 | 文件 | 职责 |
|---|---|---|
| 配置 | `config.py` | 读 `.env`、默认值与数值容错、冻结 `ReqLogConfig`、产物越界校验 |
| 存储 | `store.py` | 按天一张表 + 幂等元数据表；只做 I/O，不持有全局状态 |
| 采集 | `collector.py` | `record_request()`：一次请求 → N 行，一个事务；每天一次过期清理闸门 |
| 导出 | `export.py` | 全量读当天表 → 无题头 tab 分隔 AVL，原子 rename |
| 上传 | `upload.py` | 复用 `sftp_avl2db` 的 SFTP 凭据与目录；支持离线 `local_dir` |
| 调度 | `scheduler.py` | 每日 01:00、启动补偿、幂等标记、保留窗口清理 |
| 命令行 | `cli.py` / `__main__.py` | `python -m req_log`：常驻 / 单次补跑 / 清理 / 自检 |

## 2. 采集契约

`POST /api/speechQryService` 进入编排后，由 `main.py` 旁路调用
`record_request(staffid, telnum, [one.id for one in args.productId])`：

| 字段 | 类型 | 取值 |
|---|---|---|
| `op_time` | date | 请求当天 `yyyy-mm-dd` |
| `req_time` | datetime | 请求时刻 `yyyy-mm-dd HH:MM:SS` |
| `staffid` | varchar | 入参 `staffid`；不传 / `null` / `""` 统一落空串 |
| `product_no` | varchar | 入参手机号 `telnum` |
| `strategy_id` | varchar | `productId` 列表里的每一个 `id` |

**一次请求 N 个 `productId` 就写 N 行**，5 字段顺序固定（`store.FIELDS`），
同一请求共用一个 `req_time`，一次事务 `executemany` 落库。时间戳取进程本地时间
（容器由 Dockerfile 设 `TZ=Asia/Shanghai`；若把部署环境的 `TZ` 改掉，需保证容器内本地时区与上游 AVL 文件名日期口径一致）。

采集是**旁路**：异常只告警、返回 0，不阻断话术响应；不做内存缓冲（缓冲会因
强杀丢尾部），一次请求一个事务保证「全量导出」不丢已提交数据。

## 3. 存储选型：一张表还是每天新建一张表（需与业务确认）

**当前落地：每天新建一张表** —— `req_log/runtime/req_log.db` 内每天一张
`req_log_YYYYMMDD`，另有固定元数据表 `req_log_meta`（导出幂等标记）。

| 维度 | A. 一张大表 + `op_time` 索引 | B. 每天一张表（当前） |
|---|---|---|
| 导出「前一天全量」 | `WHERE op_time='2026-12-15'` 走索引范围扫，需处理跨天写入边界 | 直接 `SELECT * FROM req_log_20261215`，天然精确对齐数据日 |
| 30 天保留清理 | `DELETE WHERE op_time < cutoff`：逐行写 WAL、产生页碎片，大表上有锁与写放大 | `DROP TABLE`：O(1)、无碎片；SQLite 页进 freelist 后由后续天表复用 |
| 写入 | 固定 DDL，无需动态建表 | 每天首次写入 `CREATE TABLE IF NOT EXISTS`，代价可忽略 |
| 跨天按号码检索 / BI 关联 | 单表一次查询，天然友好 | 要 `UNION` 多张表，不适合做在线查询 |
| 表数量 / 运维 | 1 张，但体积随时间线性增长到 30 天数据 | ≤31 张，单表体积就是一天的量，易排查、易按天重跑 |

选 B 的决定性理由是本次业务的生命周期完全按「天」：每天 01:00 导出前一天
**整天的全量**、最多存 30 天、之后按天丢弃。导出不需要跨天检索，清理用
`DROP TABLE` 几乎零成本，还能让「文件名日期 = 当天表 = 数据日」三者严格一致，
避免时间精度 / 索引边界造成的漏行或重行。

**需业务确认的 3 点（确认前按上表默认值运行）**：

1. 除每日 AVL 回传外，是否需要「按号码 / 工号检索某个时间窗内的历史请求」？
   若需要且是高频在线查询，应改为 A（单表 + `op_time, product_no` 复合索引），
   导出改 `WHERE op_time = ?`，清理改分批 `DELETE` + 定期 `VACUUM`。
2. 30 天口径是「含今天在内最近 30 个自然日」还是「保留 30 个完整的历史日」？
   当前按前者（`retention_cutoff = 今天 - 29 天`）；若要后者，把
   `REQ_LOG_RETENTION_DAYS` 设 31 即可，无需改代码。
3. 前一天无请求时是否仍要上传 0 行空文件？当前默认上传（保持每日文件连续，
   便于上游按日校验）；业务若要求不出空文件，把
   `REQ_LOG_SKIP_EMPTY_EXPORT` 设 1。

## 4. 导出契约

- 文件名：`{REQ_LOG_AVL_PREFIX}{yyyyMMdd}000000.AVL`，默认
  `WA063620261215000000.AVL`；**`yyyyMMdd` 是数据日（前一天）**，不是导出动作日。
  例：2026-12-16 01:00 导出 2026-12-15 的全量 → `WA063620261215000000.AVL`。
- 格式：UTF-8、**无题头**、5 字段按 `op_time, req_time, staffid, product_no,
  strategy_id` 顺序以 **tab** 分隔、每行 **LF** 结尾；空字段就是相邻两个 tab
  （不写 `NULL`、不加引号），与 `io_samples/*.AVL` 一致。
- 排序：按写入顺序（`id` 升序）。
- 落盘：先写同目录 `.tmp` 再 `os.replace` 原子改名，上传不会拿到半成品。

## 5. 上传与配置

上传不新增任何主机 / 账号 / 路径配置：直接复用
`sftp_avl2db/config.py::load_sftp_config()` 读取 `sftp_avl2db/.env` 的
`SFTP_HOST` / `SFTP_PORT` / `SFTP_USERNAME` / `SFTP_PASSWORD` /
`SFTP_REMOTE_PATH`，**目标目录就是现有的 `SFTP_REMOTE_PATH`**，文件名即导出名。
`paramiko` 在函数内延迟导入；`put` 后用 `stat` 校验远端大小与本地一致。

`load_profiles()` 是 12 个 AVL 入库任务配置的唯一入口；`load_sftp_config()`
是 5 个公共 SFTP 键的装配点，供回传侧共用，不装配 `<AVL>_*` 运行参数；
入库侧 68 键 fail-fast 校验由 `load_profiles()` 独立执行。

## 6. 调度、幂等与清理

- 常驻进程 `python -m req_log` 在本地时间每日 `REQ_LOG_EXPORT_HOUR`（默认 1）点触发，
  数据日恒为触发当天 - 1 天。
- 进程在 01:00 之后启动 / 重启 / 曾漏跑：启动时对同一数据日补偿一次。
- 成功（导出 + 上传 + 大小校验）后写 `req_log_meta` 标记；同日重复触发跳过，
  不会重复上传。`--force` 可人工重跑。上传失败不写标记，下轮 / 重启补偿重试。
- 每次成功后 DROP 掉窗口外的天表；在线进程 `collector` 也在每天首次采集时
  兜底清一次，导出进程没起时同样不会无限增长。

## 7. 配置（唯一来源 `req_log/.env`）

| 键 | 默认值 | 约束 |
|---|---|---|
| `REQ_LOG_DB_FILENAME` | `req_log.db` | 纯文件名，落在 `runtime/` |
| `REQ_LOG_EXPORT_DIRNAME` | `export` | 纯目录名，落在 `runtime/` |
| `REQ_LOG_RETENTION_DAYS` | `30` | 正整数；非数字 / ≤0 回落 30 |
| `REQ_LOG_EXPORT_HOUR` | `1` | 0~23；越界回落 1 |
| `REQ_LOG_AVL_PREFIX` | `WA0636` | 字母数字下划线 |
| `REQ_LOG_SKIP_EMPTY_EXPORT` | `0` | 0 / 1 |

缺文件告警、缺键静默回落默认值，只有显式写了非法值才告警后回落；产物路径
越出包内 `runtime/` 一律被拒并回落。改完重启对应进程生效。

## 8. CLI 与自检

```bash
python -m req_log                                     # 常驻：每日 01:00 导出 + SFTP 回传
python -m req_log --date 20261215                     # 单次补跑某数据日
python -m req_log --date 20261215 --local-dir /tmp/x  # 离线：不连 SFTP，复制到该目录
python -m req_log --date 20261215 --force             # 忽略已导出标记重跑
python -m req_log --purge                             # 手动清理超过 30 天的天表
python -m req_log --self-check                        # 离线自检，临时库用完即删
```

`--self-check` 断言：3 个 `productId` 拆成 3 行且不传 / `null` / `""` 工号都落空串、
5 字段顺序与两种时间格式、文件名 `WA063620261215000000.AVL`、无题头 5 列 tab +
LF、导出与上传字节一致、重复触发幂等、`--force` 可重跑、30 天窗口只清老表。

## 9. 降级与已知限制

- 采集库写入失败：本次请求不采集（只告警），话术响应不受影响；不会补写。
- 导出 / 上传失败：不写成功标记，下轮或重启补偿重试；`runtime/export/` 里的
  文件当天可重跑覆盖。
- 与 `call_stat` 一样取进程本地时间；容器由 `Dockerfile` 设 `TZ=Asia/Shanghai`（固化在镜像层，改 `.env` 不影响）；若把部署环境的 `TZ` 改掉，需保证容器内本地时区与上游 AVL 文件名日期口径一致，否则跨天边界与上游 AVL 文件名日期口径会偏移。
- 单库内按天 DROP + 再建表，SQLite 页会复用，文件不会无限膨胀；若长期停用后
  需要立刻回收磁盘，可对该库执行一次 `VACUUM`（不影响采集与导出语义）。
