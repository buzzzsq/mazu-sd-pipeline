# -*- coding: utf-8 -*-
"""工作根目录解析：所有脚本的路径基准都从这里来。

约定
----
SD 工作根目录（下称"工作根"）指包含 `extraction/`、`volume_disambiguation/`、
`unified_graph/` 等阶段目录的那一层。

脚本不再假设自己所在的位置，一律通过命令行 `--root` 或环境变量
`MAZU_SD_ROOT` 取得工作根，再派生各自的子目录。二者都没有时直接报错，
不做任何猜测。

用法
----
    from common.cli import bootstrap
    ROOT = p('extraction')

`bootstrap()` 只会拿走 `--root` 这一个参数，其余命令行参数原样留给脚本
自己解析；`--root` 也会从 `sys.argv` 中摘掉，避免干扰脚本原有的位置参数。
"""
import argparse
import os
import sys
from pathlib import Path

ENV_VAR = "MAZU_SD_ROOT"

_HELP = ("SD 工作根目录（含 extraction / volume_disambiguation / unified_graph 等"
         "阶段目录的那一层）。也可用环境变量 %s 指定。" % ENV_VAR)


def project_root(cli_value=None, required=True):
    """解析工作根：命令行 > 环境变量 > 报错。返回绝对路径 Path。"""
    raw = cli_value or os.environ.get(ENV_VAR)
    if not raw:
        if not required:
            return None
        raise SystemExit(
            "未指定 SD 工作根目录。\n"
            "  请用 --root <路径> 指定，或设置环境变量 %s。\n"
            "  例：python %s --root /path/to/my_work_root ..."
            % (ENV_VAR, os.path.basename(sys.argv[0] or "脚本.py")))
    p = Path(raw).expanduser().resolve()
    if not p.is_dir():
        raise SystemExit("SD 工作根目录不存在或不是目录：%s" % p)
    return p


def strip_root_argv(argv=None):
    """把 --root <值> / --root=<值> 从参数列表里摘掉，返回剩余参数。"""
    src = list(sys.argv[1:] if argv is None else argv)
    out, i = [], 0
    while i < len(src):
        a = src[i]
        if a == "--root":
            i += 2
            continue
        if a.startswith("--root="):
            i += 1
            continue
        out.append(a)
        i += 1
    return out


_CACHED_ROOT = None


def bootstrap(description=""):
    """脚本入口引导：解析 --root，摘掉它，返回工作根 Path。

    同一个进程里重复调用只解析一次 —— 首次调用会把 --root 从 sys.argv 摘掉，
    再解析就取不到了，所以结果必须缓存。
    """
    global _CACHED_ROOT
    if _CACHED_ROOT is not None:
        return _CACHED_ROOT
    ap = argparse.ArgumentParser(description=description, add_help=False)
    ap.add_argument("--root", default=None, metavar="DIR", help=_HELP)
    args, _unknown = ap.parse_known_args()
    _CACHED_ROOT = project_root(args.root)
    sys.argv[1:] = strip_root_argv()
    return _CACHED_ROOT


def p(stage, cli_value=None):
    """便捷函数：直接取某个阶段目录，如 p("extraction")。"""
    return project_root(cli_value) / stage
