"""Inspect settled Music Partner results using an existing local session only."""

import argparse
import json
import os
import sys

import requests

from src.core.diagnostics import collect
from src.utils.config import Config
from src.utils.logger import Logger


def main():
    parser = argparse.ArgumentParser(description="仅查询合伙人数据，不执行登录、续期、评分或通知")
    parser.add_argument("--period", type=int, action="append", default=[],
                        help="按期号补查周报，最多两期。默认查询最近已结算的周报和期报")
    args = parser.parse_args()
    if os.getenv("GITHUB_ACTIONS") == "true":
        parser.error("本地报告含个人统计数据，禁止直接写入 Actions 日志。")
    if len(args.period) > 2 or any(not 1 <= n <= 9999 for n in args.period):
        parser.error("请指定至多两个有效期号。")
    try:
        with requests.Session() as session:
            report = collect(session, Config(), Logger(), args.period)
    except Exception:
        print("无法生成报告，请检查本地配置和网络。未执行登录或续期。", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report.get("error") or any(v != 200 for v in report["queries"].values())
                    or "error" in report.get("weeks", {})
                    or any("error" in w for w in report.get("weeks", {}).values())))


if __name__ == "__main__":
    sys.exit(main())
