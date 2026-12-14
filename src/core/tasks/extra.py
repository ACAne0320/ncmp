import time

from ..errors import TaskError
from ..experiment import EXTRA_SLOTS
from ..signer import post_action
from .daily import checked_rows


class ExtraTask:
    def __init__(self, reader, signer, progress, config):
        self.reader = reader
        self.signer = signer
        self.progress = progress
        self.config = config

    def process(self, daily):
        target = daily.extra_limit if self.config.get("full_extra_tasks", True) else min(7, daily.extra_limit)
        if self.config.get("score_five_test"):
            target = min(target, EXTRA_SLOTS)
        day = self.progress.day
        if day["extra"] >= target and not day.get("pending"):
            return
        rows = checked_rows(self.reader.read("extra"), extra=True)
        self.progress.reconcile(rows, extra=True)
        # The endpoint can replace its entire list between calls. Traverse it once.
        for row in rows:
            if day["extra"] >= target:
                break
            work = row["work"]
            if row["completed"] or not self.progress.start_extra(work):
                continue
            self._report_listen(work)
            self.progress.submit(self.signer, work, extra=True, points=daily.extra_points)
            if day["extra"] < target:
                time.sleep(self.config.get_wait_time())
        if day["extra"] < target:
            raise TaskError("额外评分未达到当日目标，已保留受理进度。")

    def _report_listen(self, work):
        response = post_action(
            self.reader.session, "https://interface.music.163.com/weapi/partner/resource/interact/report",
            {"workId": work["id"], "resourceId": work["resourceId"],
             "bizResourceId": "", "interactType": "PLAY_END"},
        )
        if str(response.get("code")) != "200":
            raise TaskError("额外任务上报失败，未继续评分。")
