import argparse
import os

import requests

from src.core.bot import MusicPartnerBot
from src.core.tasks.cookie_refresh import CookieRefreshTask, CookieSaveError
from src.utils.config import Config
from src.utils.logger import Logger
from src.utils.notification import NotificationService
from src.validators.cookie import CookieError, CookiePair, CookieValidator


def main(*, defer_login: bool = False, recover: bool = False) -> int:
    logger = Logger()
    notifier = None
    try:
        config = Config()
        notifier = NotificationService(config, logger)
        saved = True
        daily_data = None
        with requests.Session() as session:
            if recover:
                task = CookieRefreshTask(config, logger, notifier)
                try:
                    task.execute(session, renew=False)
                except CookieSaveError as exc:
                    # 当前会话已经通过验证。继续当天评分，最终仍报告写入失败。
                    logger.error(str(exc))
                    notifier.send_notification(f"网易云音乐合伙人 - {exc.subject}", str(exc))
                    saved = False
                user_id = task.user_id
            else:
                CookiePair.from_config(config).apply(session)
                validator = CookieValidator(session, logger)
                if not validator.is_logged_in():
                    if defer_login and os.getenv("GITHUB_OUTPUT"):
                        # 只向下一步传递布尔值，不传递凭据。
                        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                            output.write("login_required=true\n")
                        logger.info("Cookie 缺失或已失效，转交自动恢复步骤")
                        return 0
                    raise CookieError("Cookie 缺失或已失效，请更新 MUSIC_U 和 CSRF。")
                daily_data = validator.check_task_access()
                user_id = validator.user_id

            bot = MusicPartnerBot(config, logger, session, user_id=user_id, notifier=notifier,
                                  daily_data=daily_data)
            if bot.run():
                logger.info("✅ 评分执行成功")
                return 0 if saved else 1
            subject, message = "执行失败提醒", bot.failure or "评分任务失败，请检查日志。"
    except CookieError as exc:
        subject, message = exc.subject, str(exc)
    except Exception as exc:
        subject = "异常提醒"
        message = f"评分程序异常（{type(exc).__name__}），请检查配置和依赖。"

    logger.error(message)
    if notifier:
        notifier.send_notification(f"网易云音乐合伙人 - {subject}", message)
    return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--defer-login", action="store_true", help="将失效状态交给 Actions 恢复步骤")
    mode.add_argument("--recover", action="store_true", help="失效时自动登录并继续评分")
    raise SystemExit(main(**vars(parser.parse_args())))
