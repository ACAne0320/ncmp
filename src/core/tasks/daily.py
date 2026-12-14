from dataclasses import dataclass

from ..errors import TaskError


def valid_id(value):
    if type(value) is int:
        return value > 0
    return isinstance(value, str) and value.strip() not in ("", "0") and not value.startswith("-")


def checked_rows(rows, *, extra=False):
    if not isinstance(rows, list):
        raise TaskError("任务列表缺失，已停止提交。")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or type(row.get("completed")) is not bool:
            raise TaskError("任务完成状态不明确，已停止提交。")
        work = row.get("work")
        if not isinstance(work, dict) or not valid_id(work.get("id")):
            raise TaskError("作品标识缺失，已停止提交。")
        ref = str(work["id"])
        if ref in seen:
            raise TaskError("任务列表中出现重复作品，已停止提交。")
        seen.add(ref)
        if not row["completed"]:
            if not all(isinstance(work.get(key), str) for key in ("name", "authorName")):
                raise TaskError("作品信息不完整，已停止提交。")
            if extra and not valid_id(work.get("resourceId")):
                raise TaskError("额外任务缺少资源标识，已停止提交。")
    return rows


@dataclass(frozen=True)
class DailyTask:
    task_id: object
    count: int
    completed: int
    rows: list
    points: int
    extra_points: int
    extra_limit: int

    @property
    def done(self):
        return self.completed == self.count

    def confirms(self, task):
        """The server may omit the work list after completion."""
        return (self.done and self.task_id == task.task_id and self.count == task.count
                and self.points == task.points and self.extra_points == task.extra_points
                and self.extra_limit == task.extra_limit
                and (not self.rows or {str(r["work"]["id"]) for r in self.rows}
                     == {str(r["work"]["id"]) for r in task.rows}))

    @classmethod
    def read(cls, reader):
        return cls.from_data(reader.read("daily"))

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict) or not valid_id(data.get("id")):
            raise TaskError("未取得有效基础任务，请检查合伙人资格或稍后重试。")
        count, completed = data.get("count"), data.get("completedCount")
        if type(count) is not int or type(completed) is not int or not 0 <= completed <= count or not count:
            raise TaskError("基础任务数量异常，无法确认完成状态。")
        rows = checked_rows(data.get("works", []))
        if rows or completed != count:
            if len(rows) != count or sum(row["completed"] for row in rows) != completed:
                raise TaskError("基础任务明细与完成数量不符。")
        limits = data.get("dailyTaskScoreLimit", {})
        if not isinstance(limits, dict):
            raise TaskError("当日积分规则格式异常。")
        points = limits.get("dailyBasicTaskScore", data.get("integral", 8))
        extra = limits.get("dailyExtendEvaluateScore", 1)
        limit = limits.get("dailyMaxExtendEvaluateScore", 15)
        if not all(type(v) is int and v > 0 for v in (points, extra)) or type(limit) is not int or limit < 0:
            raise TaskError("当日积分规则不明确，无法核对积分。")
        return cls(data["id"], count, completed, rows, points, extra, limit // extra)
