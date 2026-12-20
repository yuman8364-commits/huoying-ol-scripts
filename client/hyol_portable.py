"""Entry point for the isolated Windows runtime included in the portable ZIP."""
from pathlib import Path
import sys

from hyol_app_paths import activate_portable


def main():
    try:
        activate_portable(Path(__file__).resolve().parents[1]/'hyol_bundle')
    except PermissionError as exc:
        print('资源无法打开。请检查解压目录的读取权限、当前用户目录的写入权限，'
              '并关闭占用设置文件的程序。', exc, file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print('客户端资源无法准备。请检查磁盘空间，将原始 ZIP 完整解压到新的短路径后重试。'
              '请保留已有设置和断点。', exc, file=sys.stderr)
        return 1

    # The scheduler derives its resource paths at import time.
    from hyol_desktop import entrypoint
    return entrypoint()


if __name__ == '__main__':
    raise SystemExit(main())
