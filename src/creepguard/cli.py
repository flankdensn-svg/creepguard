"""CreepGuard command-line entry point."""

import argparse
import sys
from collections.abc import Sequence
from typing import NoReturn


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # Exit code 2 is reserved for UNMEASURED, including in subparsers.
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(64)


def main(argv: Sequence[str] | None = None) -> int:
    parser = ArgumentParser(
        prog="creepguard",
        description="PCB 爬电距离与电气间隙检查（M1 骨架，仅提供帮助）。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description in (
        ("doctor", "检查运行环境和原生客户端"),
        ("inspect", "读取工程并检查隔离距离"),
        ("fix", "规划开槽修复或说明拒改原因"),
        ("verify", "复验几何结果和原生 DRC 证据"),
        ("rollback", "根据回执回滚修改"),
        ("report", "生成离线 HTML 报告"),
        ("mcp", "启动 MCP 标准输入输出服务"),
    ):
        commands.add_parser(name, help=description, description=description)

    parser.parse_args(argv)
    print("UNMEASURED: not implemented yet (M1 skeleton)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
