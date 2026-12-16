"""``req_log`` 配置：唯一来源 ``req_log/.env``，唯一入口 ``load_config()``。

与项目其它包一致：只认整行 ``#`` 注释与 ``KEY=VALUE``，不支持引号、行内注释、
``${VAR}`` 插值，也不读系统环境变量；配置对象首次加载后冻结，改完重启对应进程生效。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ENV_PATH = Path(__file__).with_name(".env")
RUNTIME_DIR = Path(__file__).with_name("runtime")

_DEFAULTS = {
    "REQ_LOG_DB_FILENAME": "req_log.db",
    "REQ_LOG_EXPORT_DIRNAME": "export",
    "REQ_LOG_RETENTION_DAYS": 30,
    "REQ_LOG_EXPORT_HOUR": 1,
    "REQ_LOG_AVL_PREFIX": "WA0636",
    "REQ_LOG_SKIP_EMPTY_EXPORT": 0,
}


def warn(message: str) -> None:
    """旁路功能统一告警口：只打印、不抛异常、不阻断在线服务。"""
    print(f"WARNING:: {message}", flush=True)


def _read_env(env_path) -> dict[str, str]:
    path = Path(env_path)
    if not path.is_file():
        warn(f"未找到 {path}，req_log 全部回落内置默认值")
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key:
            values[key] = value
    return values


def _positive_int(raw, default: int, key: str) -> int:
    try:
        n = int(str(raw))
    except (TypeError, ValueError):
        return default
    if n <= 0:
        warn(f"{key} 必须为正整数，当前 {raw!r}，回落 {default}")
        return default
    return n


def _bounded_int(raw, default: int, low: int, high: int, key: str) -> int:
    try:
        n = int(str(raw))
    except (TypeError, ValueError):
        return default
    if not low <= n <= high:
        warn(f"{key} 必须是 {low}~{high} 的整数，当前 {raw!r}，回落 {default}")
        return default
    return n


def _flag(raw, default: int, key: str) -> int:
    try:
        n = int(str(raw))
    except (TypeError, ValueError):
        return default
    if n not in (0, 1):
        warn(f"{key} 只能是 0（关闭）或 1（开启），当前 {raw!r}，回落 {default}")
        return default
    return n


def _safe_component(raw, default: str, key: str) -> str:
    """产物只允许包内 runtime/ 下的纯文件名 / 纯目录名。"""
    v = str(raw or "").strip()
    p = Path(v)
    if (not v or v in (".", "..") or "/" in v or "\\" in v
            or p.is_absolute() or p.name != v):
        warn(f"{key} 只允许包内 runtime/ 下的纯名称，当前 {v!r} 非法，回落 {default!r}")
        return default
    return v


def _prefix(raw, default: str, key: str) -> str:
    """AVL 文件前缀：只允许字母 / 数字 / 下划线，避免拼出越界文件名。"""
    v = str(raw or "").strip()
    if not v or not all(c.isalnum() or c == "_" for c in v):
        warn(f"{key} 只允许字母数字下划线，当前 {v!r} 非法，回落 {default!r}")
        return default
    return v


@dataclass(frozen=True)
class ReqLogConfig:
    """不可变的运行配置。"""

    db_path: Path
    export_dir: Path
    retention_days: int
    export_hour: int
    avl_prefix: str
    skip_empty_export: int


def load_config(*, env_path=None, runtime_dir=None) -> ReqLogConfig:
    """读一次 ``.env`` 并冻结；产物一律锚在包内 ``runtime/``。"""
    v = _read_env(Path(env_path) if env_path is not None else ENV_PATH)
    root = Path(runtime_dir).resolve() if runtime_dir is not None else RUNTIME_DIR.resolve()
    base = RUNTIME_DIR.resolve()
    if root != base and base not in root.parents:
        warn(f"runtime_dir={root} 越出 {base}，回落包内 runtime/")
        root = base
    d = _DEFAULTS

    def resolve(key, parser):
        # 缺键静默回落默认值；只有显式写了非法值才告警
        return parser(v[key], d[key], key) if key in v else d[key]

    return ReqLogConfig(
        db_path=root / resolve("REQ_LOG_DB_FILENAME", _safe_component),
        export_dir=root / resolve("REQ_LOG_EXPORT_DIRNAME", _safe_component),
        retention_days=resolve("REQ_LOG_RETENTION_DAYS", _positive_int),
        export_hour=_bounded_int(v.get("REQ_LOG_EXPORT_HOUR", d["REQ_LOG_EXPORT_HOUR"]),
                                 d["REQ_LOG_EXPORT_HOUR"], 0, 23, "REQ_LOG_EXPORT_HOUR"),
        avl_prefix=resolve("REQ_LOG_AVL_PREFIX", _prefix),
        skip_empty_export=resolve("REQ_LOG_SKIP_EMPTY_EXPORT", _flag),
    )
