from .errors import TaskError
from .experiment import DAILY_SLOTS
from .partner import PartnerReader, StopReading
from .progress import Progress
from .settlement import update_weekly
from .signer import Signer
from .tasks.daily import DailyTask
from .tasks.extra import ExtraTask


def balance(reader):
    home = reader.read("home")
    if isinstance(home, dict) and isinstance(home.get("integral"), dict):
        period, week = home.get("period"), home.get("week")
        points = home["integral"].get("currentWeekIntegral")
        if (type(period) is int and 1 <= period <= 9999 and type(week) is int and 1 <= week <= 4
                and type(points) is int and points >= 0):
            return f"{period}-{week}", points
    raise TaskError("无法核对本周积分，已停止评分。")


class MusicPartnerBot:
    def __init__(self, config, logger, session, *, user_id=None, notifier=None, daily_data=None):
        self.config = config
        self.logger = logger
        self.reader = PartnerReader(session)
        self.user_id = user_id
        self.notifier = notifier
        self.daily_data = daily_data
        self.failure = None

    def run(self) -> bool:
        try:
            with Progress.open(self.user_id) as progress:
                week = self._daily(progress)
                update_weekly(self.reader, progress, week, self.logger, self.config, self.notifier)
            return True
        except TaskError as exc:
            self.failure = str(exc)
        except StopReading:
            if 8821 in self.reader.codes.values():
                self.failure = "网易云要求行为验证码（8821），本次停止。"
            else:
                self.failure = "合伙人接口不可用或访问受限，本次停止。"
        except Exception as exc:
            self.failure = f"执行失败（{type(exc).__name__}），请检查配置和进度文件。"
        return False

    def _daily(self, progress):
        task = DailyTask.from_data(self.daily_data) if self.daily_data is not None else DailyTask.read(self.reader)
        trial = self.config.get("score_five_test", False)
        if trial and not self.config.get("full_extra_tasks", True):
            raise TaskError("五档对照每天需要 15 首额外任务，请启用 FULL_EXTRA_TASKS 或关闭 SCORE_FIVE_TEST。")
        if trial and task.count > DAILY_SLOTS:
            raise TaskError("基础任务超过五档对照的每日额度，已停止评分。")
        week, before = balance(self.reader)
        progress.begin(week, before, task, trial=trial)
        progress.reconcile(task.rows, extra=False)
        if progress.initial and "prior" in progress.day:
            self.logger.info("旧版进度已与当前任务和积分核对。")
        signer = Signer(self.reader.session, task.task_id, self.logger, self.config)

        if not task.done:
            for row in task.rows:
                if not row["completed"] and not progress.submit(signer, row["work"]):
                    raise TaskError("基础评分未被受理，未执行额外任务。")
            current = DailyTask.read(self.reader)
            if not current.confirms(task):
                raise TaskError("基础任务尚未确认完成，未执行额外任务。")
            progress.day["expected"] += task.points
            progress.day["base_done"] = True
            progress.save()

        ExtraTask(self.reader, signer, progress, self.config).process(task)
        progress.check_date()
        if progress.day["expected"] > before:
            after_week, after = balance(self.reader)
            if week != after_week or after < progress.day["expected"]:
                raise TaskError("评分已受理，但本周积分增量不足或周次已变化，未重新提交。")
            if "prior" in progress.day and after == progress.day["expected"]:
                accepted = sum(entry[1] for entry in progress.day["ratings"].values())
                if accepted + len(progress.day["prior"]) == task.extra_limit:
                    self.logger.info("已确认迁移后全部剩余额度的评分回执和对应积分增量。")
        self.logger.info("基础任务、额外任务和积分已核对。")
        return week
