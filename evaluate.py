"""Local-only scoring evaluation. No session, login or API calls."""

import argparse
import csv
import json
import os
import sys

from src.core.errors import TaskError
from src.core.evaluation import aggregate, format_results, read_csv
from src.core.progress import load_state, progress_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线汇总已结算周报，保留未知结果")
    parser.add_argument("--csv", help="本地周报汇总 CSV，默认读取本地评分进度")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出统计数据")
    args = parser.parse_args(argv)
    if os.getenv("GITHUB_ACTIONS") == "true":
        parser.error("本地评估含个人统计数据，禁止直接写入 Actions 日志。")
    try:
        archived_trial = None
        if args.csv:
            with open(args.csv, encoding="utf-8-sig", newline="") as file:
                weeks = read_csv(file)
        else:
            state = load_state(progress_path().read_bytes())
            weeks = state["weeks"]
            archived_trial = state.get("five_star_archive")
        result = aggregate(weeks, archived_trial=archived_trial)
    except (OSError, ValueError, KeyError, TypeError, TaskError, csv.Error):
        print("没有可用的已结算周报，或周次、分组计数不一致。请检查本地进度或 CSV。", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"已结算 {result['weeks']} 周")
        print(format_results(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
