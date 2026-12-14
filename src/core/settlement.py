"""Match settled weeks against recorded acceptances, with explicit coverage checks."""

import os

from .errors import TaskError
from .evaluation import CANDIDATES, TOTALS, aggregate, format_results, valid_counts
from .partner import SECTION, matches_week
from .progress import fingerprint
from .tasks.daily import valid_id


def _week_before(current):
    p, w = map(int, current.split("-"))
    return f"{p}-{w-1}" if w > 1 else f"{p-1}-4"


def _work_key(row, salt):
    work = row.get("work") if isinstance(row, dict) else None
    if isinstance(work, dict) and valid_id(work.get("id")):
        return fingerprint(salt, work["id"])
    return None


def _replay(report, ratings, salt, groups):
    # The selected examples can overlap accurateWorks. Their "score" is not
    # necessarily the user's score. Conflicting or rounded ties stay unknown.
    means = {}
    for name in ("accurateWorks", "top3"):
        rows = report.get(name)
        if isinstance(rows, list):
            for row in rows:
                key = _work_key(row, salt)
                if key in ratings:
                    avg = row.get("avgScore")
                    if type(avg) in (float, int) and 1 <= avg <= 5:
                        means.setdefault(key, set()).add(avg)
    replay = {}
    for star in CANDIDATES:
        hits, known = groups.get(star, [0, 0])
        for key, values in means.items():
            if ratings[key][0] == int(star) or len(values) != 1:
                continue
            delta = abs(int(star) - next(iter(values)))
            if delta != 0.5:
                hits += int(delta < 0.5)
                known += 1
        replay[star] = [hits, known]
    return replay


def _linked_groups(report, ratings, salt, hits):
    """Never treat an incomplete positive-only list as a list of misses."""
    rows = report.get("accurateWorks")
    if not isinstance(rows, list) or len(rows) != hits:
        return None
    matched = set()
    for row in rows:
        key = _work_key(row, salt)
        if (key not in ratings or key in matched or type(row.get("score")) not in (int, float)
                or row["score"] != ratings[key][0]):
            return None
        matched.add(key)
    groups = {}
    for key, (score, extra) in ratings.items():
        for label in (str(score), "extra" if extra else "daily"):
            group = groups.setdefault(label, [0, 0])
            group[0] += int(key in matched)
            group[1] += 1
    return groups


def weekly_summary(progress, week, report):
    if not valid_counts(report.get("evaluation")):
        raise TaskError("周报缺少可信的结算数据。")
    data = {key: report["evaluation"][key] for key in TOTALS}
    records = [(key, row) for d in progress.days.values() if d["week"] == week
               for key, row in d["ratings"].items()]
    data["tracked"] = len(records)
    ratings = dict(records)
    if len(ratings) == len(records) == data["evaluateCount"]:
        groups = _linked_groups(report, ratings, progress.salt, data["accurateCount"])
        if groups is not None:
            data["groups"] = groups
            data["replay"] = _replay(report, ratings, progress.salt, groups)
    return data


def format_week(week, report):
    period, number = week.split("-")
    lines = [f"第 {period} 期第 {number} 周", format_results(aggregate({week: report}))]
    if "groups" not in report:
        lines.append(f"脚本记录 {report['tracked']} 首，无法完整匹配本周明细，暂不计算分组命中率。")
    return "\n".join(lines)


def update_weekly(reader, progress, current, logger, config, notifier):
    week = _week_before(current)
    if week not in progress.weeks:
        latest = reader.read("latest")
        if latest is None and reader.codes.get("latest") != "no_data":
            raise TaskError("评分已核对，但未能读取结算周次。")
        section = latest.get("sectionPeriod") if isinstance(latest, dict) else None
        match = SECTION.fullmatch(str(section))
        if not match or f"{match[2]}-{match[3]}" != week:
            logger.warning("上一周尚无可核对的结算结果，下次运行时再查。")
            return
        raw = reader.read("week", section)
        if not matches_week(raw, section):
            raise TaskError("评分已核对，但周报期号或周次不符，未保存错误数据。")
        progress.weeks[week] = weekly_summary(progress, week, raw)
        while len(progress.weeks) > 12:
            del progress.weeks[next(iter(progress.weeks))]
        progress.save()
        if os.getenv("GITHUB_ACTIONS") == "true":
            logger.info("已汇总上一周的结算数据，公开日志不展示个人统计。")
        else:
            logger.info(format_week(week, progress.weeks[week]))

    report = progress.weeks[week]
    if config.get("weekly_report") and notifier and not report.get("notified"):
        if not notifier.send_notification("网易云音乐合伙人 - 上周结算", format_week(week, report)):
            raise TaskError("评分及周报已核对，但周报邮件未发送成功。")
        report["notified"] = True
        progress.save()
