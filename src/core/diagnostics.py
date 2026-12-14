"""Read-only Music Partner reports. Never persist API replies or session data."""

import hashlib
import re
from collections import Counter

from src.core.partner import SECTION, PartnerReader, StopReading, matches_week
from src.validators.cookie import CookieError, CookiePair, CookieValidator, VerificationRequired


def _object(value):
    return value if isinstance(value, dict) else {}


def _numbers(data, keys):
    """Select only bounded numeric measurements, never arbitrary response fields."""
    result = {}
    for key in keys.split():
        value = data.get(key)
        if type(value) in (int, float) and -10000 <= value <= 10000000:
            result[key] = value
    return result


def _summary(data, salt):
    summary = _numbers(data, "period week integral")
    evaluation = _object(data.get("evaluation"))
    summary["evaluation"] = _numbers(
        evaluation, "evaluateCount basicIntegral accuracyIntegral accurateCount accurateRate"
    )
    summary["otherLists"] = {
        key: len(items) for key, items in data.items()
        if isinstance(items, list) and re.fullmatch(r"[a-z][A-Za-z]{0,30}(?:Works|List|Records|Songs)", key)
        and key not in ("accurateWorks", "excellentWorks", "evaluateWorks")
    }
    for key in ("top3", "accurateWorks", "excellentWorks", "works", "records", "evaluateWorks"):
        rows = data.get(key)
        if not isinstance(rows, list):
            continue
        scores = []
        for raw in rows:
            row = _object(raw)
            work = _object(row.get("work"))
            score = _numbers(row, "score avgScore accuracy accuracyIntegral basicIntegral evaluateCount")
            if isinstance(row.get("scoreStats"), dict):
                score["scoreStats"] = _numbers(row["scoreStats"], "1 2 3 4 5")
            if isinstance(row.get("scorePercentMap"), dict):
                score["percentages"] = _numbers(row["scorePercentMap"], "1 2 3 4 5")
            if salt:
                work_id = str(work.get("id") or row.get("workId") or "")
                if re.fullmatch("[0-9]{1,20}", work_id):
                    score["ref"] = hashlib.sha256(salt + work_id.encode()).hexdigest()[:32]
            scores.append(score)
        summary[key] = {
            "count": len(scores),
            "withAverage": sum("avgScore" in score for score in scores),
            "withDistribution": sum(bool(score.get("scoreStats")) for score in scores),
        }
        if salt:
            summary[key]["items"] = scores
    return summary


def _tasks(rows):
    dimensions = Counter()
    fields = Counter()
    for item in rows:
        row = _object(item)
        work = _object(row.get("work"))
        dims = work.get("supportExtraEvaTypes") or row.get("supportExtraEvaTypes")
        if isinstance(dims, list) and all(type(i) is int and 0 <= i <= 10 for i in dims):
            dimensions[",".join(map(str, sorted(set(dims)))) or "empty"] += 1
        else:
            dimensions["unknown"] += 1
        for key in ("extraScore", "score", "userScore", "avgScore", "goodRate", "style", "lyricContent"):
            if row.get(key) or work.get(key):
                fields[key] += 1
        if row.get("completed") is True:
            fields["completed"] += 1
    return {"rows": len(rows), "completed": fields.pop("completed", 0),
            "dimensions": dict(dimensions), "nonempty": dict(fields)}


def _weeks(reader, latest, periods, salt, results):
    match = SECTION.fullmatch(str(latest.get("sectionPeriod", "")))
    if not match:
        results["error"] = "no_settled_week"
        return
    prefix, last, week = match[1], int(match[2]), int(match[3])
    targets = [(last, week)]
    for period in periods:
        if 1 <= period <= last:
            targets.extend((period, w) for w in range(week if period == last else 4, 0, -1))
    for p, w in dict.fromkeys(targets):
        section = f"{prefix}-{p}-{w}"
        data = _object(reader.read("week", section))
        if not data:
            results[f"{p}-{w}"] = {"error": "week_unavailable"}
            break
        # Never label a fallback to the latest week as a historical result.
        if not matches_week(data, section):
            results[f"{p}-{w}"] = {"error": "unexpected_week", **_numbers(data, "period week")}
            break
        results[f"{p}-{w}"] = _summary(data, salt)


def collect(session, config, logger, periods=(), *, salt=None):
    """Summarize the latest settlement and up to two requested periods, without login."""
    if len(periods) > 2 or any(type(p) is not int or not 1 <= p <= 9999 for p in periods):
        raise ValueError("invalid periods")
    reader = PartnerReader(session)
    report = {"queries": reader.codes}
    pair = CookiePair.from_config(config)
    if not pair.music_u or not pair.csrf:
        return {"error": "missing_cookie"}
    pair.apply(session)
    try:
        if not CookieValidator(session, logger).is_logged_in():
            return {"error": "expired_cookie"}
        user = _object(reader.read("user"))
        report["user"] = _numbers(user, "integral evaluateCount pickCount recCount")
        if user.get("status") in ("NORMAL", "ELIMINATED"):
            report["user"]["status"] = user["status"]
        if user.get("status") == "ELIMINATED":
            raise StopReading
        home = _object(reader.read("home"))
        report["home"] = {**_numbers(home, "period week"),
                          **_numbers(_object(home.get("integral")), "integral currentWeekIntegral")}
        latest = _object(reader.read("latest"))
        period = _object(reader.read("period"))
        if period:
            report["period"] = _summary(period, salt)
        report["weeks"] = {}
        _weeks(reader, latest, periods, salt, report["weeks"])
        daily = _object(reader.read("daily"))
        if daily:
            report["daily"] = _numbers(daily, "count completedCount integral dailyTaskScoreLimit")
            limits = _object(daily.get("dailyTaskScoreLimit"))
            if limits:
                keys = [key for key in limits if re.fullmatch(r"[a-zA-Z]{1,44}", key)
                        and re.search("score|limit|count|integral", key, re.I)]
                report["daily"]["limits"] = _numbers(limits, " ".join(keys))
            if isinstance(daily.get("works"), list):
                report["daily"].update(_tasks(daily["works"]))
        extra = reader.read("extra")
        if isinstance(extra, list):
            report["extra"] = _tasks(extra)
        rights = reader.read("rights")
        if isinstance(rights, list):
            report["rights"] = {"count": len(rights),
                                "withAverage": sum("avgScore" in _object(r) for r in rights)}
    except VerificationRequired:
        report["error"] = "verification_required"
    except CookieError:
        report["error"] = "session_check_failed"
    except StopReading:
        report["error"] = "stopped"
    return report
