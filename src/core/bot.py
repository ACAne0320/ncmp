import requests

from ..utils.config import Config
from ..utils.logger import Logger
from .tasks.daily import DailyTask
from .tasks.extra import ExtraTask


class MusicPartnerBot:
    def __init__(self, config: Config, logger: Logger, session: requests.Session):
        self.config = config
        self.logger = logger
        self.session = session

    def run(self) -> bool:
        try:
            # 处理基础评分任务
            daily_task = DailyTask(self.session, self.logger, self.config)
            complete, task_data = daily_task._get_daily_tasks()
            if not complete:
                daily_task._process_tasks(task_data)
            
            # 处理额外评分任务
            extra_task = ExtraTask(self.session, self.logger, self.config)
            extra_task.process_extra_tasks(task_data["id"])
            
            return True
            
        except Exception as e:
            self.logger.error(f"执行失败: {type(e).__name__}")
            return False
