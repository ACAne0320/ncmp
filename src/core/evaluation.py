"""Offline evaluation from weekly counts, with unknown outcomes left unknown."""

import csv


TOTALS = ("evaluateCount", "accurateCount", "basicIntegral", "accuracyIntegral")
LABELS = {**{str(i): f"{i}星" for i in range(1, 6)}, "daily": "基础", "extra": "额外"}
CANDIDATES = ("3", "4")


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
    if "groups" not in report:
        return "replay" not in report
    groups = report["groups"]
    if not isinstance(groups, dict) or any(k not in LABELS or not _valid_pair(v) for k, v in groups.items()):
        return False
    for labels in ("12345", ("daily", "extra")):
        for i, field in enumerate(("accurateCount", "evaluateCount")):
            if sum(groups.get(key, [0, 0])[i] for key in labels) != report[field]:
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


def aggregate(weeks):
    if not weeks or not all(valid_report(report) for report in weeks.values()):
        raise ValueError("missing or invalid weekly data")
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
    return result


def ratio(hits, total):
    return f"{hits}/{total}（{hits / total:.2%}）" if total else "无样本"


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
    if total and result["grouped"]:
        lines.append("固定星级试算假设结算均分不变。未知样本分别按全未中和全命中计算上下界。")
        for key, item in result["candidates"].items():
            lines.append(f"固定 {key} 星，可判断 {item['known']} 首，未知 {item['unknown']} 首，"
                         f"全样本范围 {item['lower']:.2%} 至 {item['upper']:.2%}")
    return "\n".join(lines)
