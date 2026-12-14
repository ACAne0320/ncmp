"""Transfer one private, bounded progress snapshot between GitHub Actions runs."""

import argparse
import base64
from datetime import datetime
import os
import re

import requests

from src.core.errors import TaskError
from src.core.progress import load_state, progress_path
from src.utils.github import GitHubService
from src.utils.logger import Logger

NAME = "NCMP_PROGRESS"
MAX_BYTES = 48 * 1024


def _timestamp(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError
    return stamp


def _check_snapshot(client, repo, present):
    # Repository secrets are captured when a run is queued. Concurrency alone
    # cannot protect a second, already queued run from using an older copy.
    meta = requests.get(f"{client.url}/{NAME}", headers=client.headers,
                        timeout=(5, 15), allow_redirects=False)
    if meta.status_code == 404 and not present:
        return
    if meta.status_code != 200 or not present:
        raise TaskError("无法确认进度版本，请检查 Secrets 权限或重新启动一次工作流。")
    run = os.environ["GITHUB_RUN_ID"]
    if not run.isdecimal():
        raise ValueError
    response = requests.get(
        f"https://api.github.com/repos/{repo}/actions/runs/{run}",
        headers={"Authorization": "Bearer " + os.environ["ACTIONS_READ_TOKEN"]},
        timeout=(5, 15), allow_redirects=False,
    )
    if response.status_code != 200:
        raise TaskError("无法核对排队时间，请检查 Actions 读取权限。")
    if _timestamp(meta.json()["updated_at"]) >= _timestamp(response.json()["created_at"]):
        raise TaskError("排队后私密进度已更新，拒绝使用旧副本。请新建一次运行。")


def transfer(action, logger):
    if os.getenv("GITHUB_ACTIONS") != "true":
        raise TaskError("此入口仅供 GitHub Actions 使用。")
    token = os.getenv("GH_TOKEN")
    original = os.getenv(NAME, "")
    path = progress_path()
    if not token:
        if original or any(os.getenv(k, "").strip().lower() in ("1", "true", "yes")
                           for k in ("WEEKLY_REPORT", "SCORE_FIVE_TEST")):
            raise TaskError("私密进度、周报或评分对照已启用，但缺少 GH_TOKEN。")
        logger.warning("未配置 GH_TOKEN，进度仅保留在本次运行中。")
        return
    repo = os.environ["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError
    client = GitHubService(logger, token, repo)
    if action == "restore":
        _check_snapshot(client, repo, bool(original))
        if path.exists():
            raise TaskError("运行目录已有进度，拒绝覆盖。")
        # A 404 can mean either no snapshot yet or no access to this repository.
        if not original and not client.get_public_key():
            raise TaskError("无法读取仓库公钥，未开始评分。请检查 GH_TOKEN 和仓库 Secrets 权限。")
        if original:
            payload = base64.b64decode(original, validate=True)
            load_state(payload)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as f:
                os.chmod(path, 0o600)
                f.write(payload)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("enabled=true\n")
        return
    if action != "save":
        raise ValueError
    if not path.exists():
        return
    payload = path.read_bytes()
    load_state(payload)
    encoded = base64.b64encode(payload).decode()
    if encoded == original:
        return
    if len(encoded) > MAX_BYTES:
        raise TaskError("私密进度超过单个 Secret 的容量，已保留上次进度。")
    _check_snapshot(client, repo, bool(original))
    if not client.save_progress(encoded):
        raise TaskError("保存私密进度失败，请先核对今日任务，避免重复操作。")
    logger.info("私密进度已保存。")


def main(action):
    logger = Logger()
    try:
        transfer(action, logger)
        return 0
    except TaskError as exc:
        logger.error(str(exc))
    except Exception as exc:
        logger.error(f"进度同步失败（{type(exc).__name__}），未输出进度内容。")
    return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("restore", "save"))
    raise SystemExit(main(parser.parse_args().action))
