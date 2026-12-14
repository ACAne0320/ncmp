"""Offline evaluation from weekly counts, with unknown outcomes left unknown."""

import csv

from .experiment import ARMS, TASKS, combine_trials, complete_days, leaders, overall, valid_trial

TOTALS = ("evaluateCount", "accurateCount", "basicIntegral", "accuracyIntegral")
LABELS = {**{str(i): f"{i}星" for i in range(1, 6)}, "daily": "基础", "extra": "额外"}
CANDIDATES = ARMS


def valid_counts(report):
    return (isinstance(report, dict)
            and all(type(report.get(k)) is int and report[k] >= 0 for k in TOTALS)
            and report["accurateCount"] <= report["evaluateCount"])


def _valid_pair(pair):
    return (isinstance(pair, list) and len(pair) == 2 and all(type(x) is int for x in pair)
            and 0 <= pair[0] <= pair[1])


def valid_report(report):
    if not valid_counts(report):
        return False
    if "trial" in report:
        trial = report["trial"]
        if not valid_trial(trial) or type(report.get("tracked")) is not int:
            return False
        pairs = overall(trial)
        hits = sum(p[0] for p in pairs.values())
        size = sum(p[1] for p in pairs.values())
        if (hits > report["accurateCount"]
                or size + trial["unmatched"] + trial.get("partial", 0) > report["tracked"]
                or size - hits > report["evaluateCount"] - report["accurateCount"]):
            return False
    if "groups" not in report:
        return "replay" not in report
    groups = report["groups"]
    if not isinstance(groups, dict) or any(k not in LABELS or not _valid_pair(v) for k, v in groups.items()):
        return False
    for labels in ("12345", ("daily", "extra")):
        for i, field in enumerate(("accurateCount", "evaluateCount")):
            if sum(groups.get(key, [0, 0])[i] for key in labels) != report[field]:
                return False
    if "trial" in report:
        for key in (*pairs, *TASKS):
            hits, count = groups.get(key, [0, 0])
            sub = pairs[key] if key in ARMS else [sum(p[i] for p in trial[key].values()) for i in (0, 1)]
            if not 0 <= hits - sub[0] <= count - sub[1]:
                return False
    replay = report.get("replay", {})
    if not isinstance(replay, dict):
        return False
    for star, pair in replay.items():
        if star not in CANDIDATES or not _valid_pair(pair) or pair[1] > report["evaluateCount"]:
            return False
        hits, known = groups.get(star, [0, 0])
        if not 0 <= pair[0] - hits <= pair[1] - known:
            return False
    return True


def read_csv(file):
    """Read the private weekly export. Recompute rates from counts, never percentages."""
    reader = csv.DictReader(file, strict=True)
    fields = reader.fieldnames or []
    if len(set(fields)) != len(fields):
        raise ValueError("duplicate column")
    weeks = {}
    for row in reader:
        period, number = int(row["期"]), int(row["周"])
        week = f"{period}-{number}"
        if not (1 <= period <= 9999 and 1 <= number <= 4) or week in weeks or None in row:
            raise ValueError("invalid or duplicate week")
        report = dict(zip(TOTALS, (int(row[k]) for k in ("评定数", "精准数", "评定基础分", "评定质量分"))))
        groups = {}
        for key, label in LABELS.items():
            hit, count = label + "精准数", label + "评定数"
            if hit in row or count in row:
                groups[key] = [int(row[hit]), int(row[count])]
        if groups:
            report["groups"] = groups
        if not valid_report(report):
            raise ValueError("invalid weekly counts")
        weeks[week] = report
    return weeks


def aggregate(weeks, *, archived_trial=None):
    if not weeks or not all(valid_report(report) for report in weeks.values()):
        raise ValueError("missing or invalid weekly data")
    if archived_trial is not None and (not valid_trial(archived_trial) or "partial" not in archived_trial):
        raise ValueError("invalid five-star archive")
    result = {field: sum(r[field] for r in weeks.values()) for field in TOTALS}
    result["weeks"] = len(weeks)
    total = result["evaluateCount"]
    result["accuracy"] = result["accurateCount"] / total if total else None
    groups = result["groups"] = {}
    replay = {key: [0, 0] for key in CANDIDATES}
    for report in weeks.values():
        for key, pair in report.get("groups", {}).items():
            group = groups.setdefault(key, [0, 0])
            group[0] += pair[0]
            group[1] += pair[1]
        for key, pair in replay.items():
            same = report.get("groups", {}).get(key, [0, 0])
            hits, known = report.get("replay", {}).get(key, same)
            pair[0] += hits
            pair[1] += known
    result["grouped"] = sum(report["evaluateCount"] for report in weeks.values() if "groups" in report)
    result["candidates"] = {
        key: {"hits": hits, "known": known, "unknown": total - known,
              "lower": hits / total if total else None,
              "upper": (hits + total - known) / total if total else None}
        for key, (hits, known) in replay.items()
    }
    trial = combine_trials(archived_trial, *(week.get("trial") for week in weeks.values()))
    if trial is not None:
        result["trial"] = trial
        result["trial_days"] = complete_days(trial)
        result["trial_overall"] = overall(trial)
        result["trial_rates"] = {arm: hits / count if count else None
                                 for arm, (hits, count) in result["trial_overall"].items()}
        result["trial_leaders"] = leaders(result["trial_overall"])
        result["trial_includes_archive"] = archived_trial is not None
    return result


def ratio(hits, total):
    return f"{hits}/{total}（{hits / total:.2%}）" if total else "无样本"


def format_trial(trial, title="五档随机对照"):
    pairs = overall(trial)
    best = leaders(pairs)
    lines = [title]
    if best:
        lines.append(f"纳入 {complete_days(trial)} 个完整对照日，每档 {pairs[best[0]][1]} 首。")
        label = "并列最高" if len(best) > 1 else "最高"
        stars = "、".join(f"{arm} 星" for arm in best)
        lines.append(f"当前命中率{label}　{stars} {ratio(*pairs[best[0]])}。仅供观察，不自动更改策略。")
        lines.append("星级　合计　基础　额外")
        for arm in ARMS:
            lines.append(f"{arm} 星　{ratio(*pairs[arm])}　{ratio(*trial['daily'][arm])}　"
                         f"{ratio(*trial['extra'][arm])}")
    else:
        lines.append("暂无可核对的完整对照日，不排名。")
    if trial["partial"]:
        lines.append(f"未凑齐每日五档配额的 {trial['partial']} 首未纳入排名。")
    if trial["unmatched"]:
        lines.append(f"另有 {trial['unmatched']} 首无法核对，未计入任一组。")
    return "\n".join(lines)


def format_results(result):
    total = result["evaluateCount"]
    lines = [
        f"精准判断 {ratio(result['accurateCount'], total)}",
        f"评定基础分 {result['basicIntegral']}，质量分 {result['accuracyIntegral']}",
        f"可分组样本 {result['grouped']}/{total}",
    ]
    for key, label in LABELS.items():
        if key in result["groups"]:
            lines.append(f"{label} {ratio(*result['groups'][key])}")
    if "trial" in result:
        title = "五档对照累计（含早期汇总）" if result["trial_includes_archive"] else "五档随机对照"
        lines.append(format_trial(result["trial"], title))
    elif total and result["grouped"]:
        lines.append("固定星级试算假设结算均分不变。未知样本分别按全未中和全命中计算上下界。")
        for key, item in result["candidates"].items():
            lines.append(f"固定 {key} 星，可判断 {item['known']} 首，未知 {item['unknown']} 首，"
                         f"全样本范围 {item['lower']:.2%} 至 {item['upper']:.2%}")
    return "\n".join(lines)
