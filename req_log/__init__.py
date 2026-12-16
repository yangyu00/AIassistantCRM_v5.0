"""``req_log``：请求采集日志（按天分表）+ 每日 AVL 导出 / SFTP 回传。

包内配置、包内产物、可独立调用；``import req_log`` 零 I/O、零第三方依赖，
含 I/O 的模块一律由 ``__getattr__`` 延迟导出（与 call_stat 同风格）。
"""
from .config import ENV_PATH, RUNTIME_DIR, ReqLogConfig, load_config, warn
from .store import FIELDS

_LAZY_EXPORTS = {
    # 在线侧采集门面
    "record_request": ("collector", "record_request"),
    "build_rows": ("collector", "build_rows"),
    "get_config": ("collector", "get_config"),
    "purge_expired": ("collector", "purge_expired"),
    "retention_cutoff": ("collector", "retention_cutoff"),
    # 导出 / 上传
    "export_day": ("export", "export_day"),
    "build_filename": ("export", "build_filename"),
    "format_line": ("export", "format_line"),
    "upload_file": ("upload", "upload_file"),
    # 调度
    "run_daily": ("scheduler", "run_daily"),
    "serve_forever": ("scheduler", "serve_forever"),
    "data_day_for": ("scheduler", "data_day_for"),
    "next_run": ("scheduler", "next_run"),
    # CLI
    "cli_main": ("cli", "main"),
    "build_arg_parser": ("cli", "build_arg_parser"),
}


def __getattr__(name):
    if name in _LAZY_EXPORTS:
        import importlib
        mod, attr = _LAZY_EXPORTS[name]
        return getattr(importlib.import_module("." + mod, __name__), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    "FIELDS", "ENV_PATH", "RUNTIME_DIR", "ReqLogConfig", "load_config", "warn",
    "record_request", "build_rows", "get_config", "purge_expired",
    "retention_cutoff", "export_day", "build_filename", "format_line",
    "upload_file", "run_daily", "serve_forever", "data_day_for", "next_run",
    "cli_main", "build_arg_parser",
]
