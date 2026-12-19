"""Print a JSON result on stdout. Never accept a token as a command-line argument."""
import argparse
import json
import sys

from . import APIError, Client


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "请检查参数，使用 --help 查看说明。\n")


def main():
    parser = Parser(prog="kg-agent")
    commands = parser.add_subparsers(dest="operation", required=True)
    for op, arg in (("search", "query"), ("node", "node_id"), ("related", "node_id"), ("context", "topic")):
        command = commands.add_parser(op)
        command.add_argument(arg)
        if op == "context":
            command.add_argument("--age-group")
            command.add_argument("--prefer-community-resources", action="store_true")
            command.add_argument("--limit", type=int, default=3)
        if op in ("search", "related"):
            command.add_argument("--label" if op == "search" else "--relation")
            command.add_argument("--limit", type=int, default=10)
            command.add_argument("--page-size", type=int, default=20)
    args = vars(parser.parse_args())
    op = args.pop("operation")
    try:
        with Client() as client:
            result = getattr(client, op)(**args)
            print(json.dumps(result, ensure_ascii=not sys.stdout.isatty()))
        return 0
    except APIError as exc:
        print(exc, file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main())
