"""AVL 回传：复用 ``sftp_avl2db/.env`` 里现有的 SFTP 凭据与目录。

上传目录就是 ``SFTP_REMOTE_PATH``（与 12 个 AVL 拉取任务同一份配置、同一个目录），
不新增主机 / 账号 / 路径配置项。``local_dir`` 用于离线自检：把该目录当远端，
不连 SFTP，只做文件复制（与 ``sftp_avl2db/remote.py`` 的离线源风格一致）。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from sftp_avl2db.config import load_sftp_config

from .config import warn


def remote_file_path(remote_path: str, filename: str) -> str:
    return f"{str(remote_path).rstrip('/')}/{Path(filename).name}"


def upload_file(path, *, local_dir=None, ssh_client=None) -> str:
    """把本地 AVL 上传到 SFTP 现有目录，返回实际远端目录。

    - 正常：paramiko 延迟导入，``put`` 后用 ``stat`` 校验远端大小，避免半截文件。
    - 离线（给了 ``local_dir``）：复制到该目录；返回值仍是逻辑远端目录，
      便于把同一份 ``remote_path`` 记进导出标记。
    """
    cfg = load_sftp_config()
    path = Path(path)
    remote_dir = str(cfg.remote_path).rstrip("/")
    remote = remote_file_path(remote_dir, path.name)

    if local_dir is not None:
        dest = Path(local_dir) / path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        # 只复制内容：不复制 mtime / 权限，受限挂载上 utime 不一定可用。
        shutil.copyfile(path, dest)
        warn(f"离线上传（未连 SFTP）: {path} -> {dest}；逻辑远端 {remote}")
        return remote_dir

    import paramiko                              # 延迟导入：包根零第三方依赖
    ssh = ssh_client if ssh_client is not None else paramiko.SSHClient()
    own = ssh_client is None
    sftp = None
    try:
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(cfg.host, int(cfg.port), cfg.username, cfg.password)
        sftp = ssh.open_sftp()
        sftp.put(str(path), remote)
        size = sftp.stat(remote).st_size
        if size != path.stat().st_size:
            raise RuntimeError(
                f"远端文件大小不一致: {remote} 远端={size} 本地={path.stat().st_size}")
        return remote_dir
    finally:
        if sftp is not None:
            try:
                sftp.close()
            except Exception:
                pass
        if own:
            try:
                ssh.close()
            except Exception:
                pass
