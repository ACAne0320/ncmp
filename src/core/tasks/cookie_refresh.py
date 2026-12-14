import re

import requests

from ...utils.config import Config
from ...utils.logger import Logger
from ...utils.notification import NotificationService
from ...validators.cookie import CookieError, CookiePair, CookieValidator


class CookieSaveError(CookieError):
    subject = "Cookie 保存失败"


class CookieRefreshTask:
    def __init__(self, config: Config, logger: Logger, notifier: NotificationService):
        self.config = config
        self.logger = logger
        self.notifier = notifier
        self.user_id = None

    def execute(self, session: requests.Session, *, renew: bool = True) -> bool:
        """每周尝试续期。每日恢复则只在确认失效时登录，供同一次评分复用。"""
        current = CookiePair.from_config(self.config)
        current.apply(session)
        validator = CookieValidator(session, self.logger)
        logged_in = validator.is_logged_in()
        self.user_id = validator.user_id
        if logged_in:
            validator.check_task_access()
            if not renew:
                self.logger.info("现有 Cookie 仍有效，跳过登录")
                return True

        token = self.config.get("gh_token")
        repo = self.config.get("gh_repo")
        if not token or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
            if logged_in and not token:
                self.logger.info("Cookie 有效，未配置 GH_TOKEN，跳过自动续期")
                return True
            raise CookieError(
                "未配置 GH_TOKEN 或 GH_REPO，无法保存新 Cookie。"
                "请配置自动刷新，或手动更新 MUSIC_U 和 CSRF。"
            )

        # 仅在需要续期或登录时才加载登录、加密依赖。
        from ...utils.auth import AuthService
        from ...utils.github import GitHubService

        previous_id = validator.user_id
        auth = AuthService(self.logger)
        if logged_in:
            updated = auth.refresh(current)
            if updated == current:
                self.logger.info("续期接口返回成功，Cookie 值未变化，无需写入 Secrets")
                return True
        else:
            updated = auth.login(
                self.config.get("netease_phone"),
                password=self.config.get("netease_password"),
                md5_password=self.config.get("netease_md5_password"),
            )

        # 只用将要保存的两个字段复验，避免依赖登录过程中附带的其他 Cookie。
        session.cookies.clear()
        updated.apply(session)
        if not validator.is_logged_in():
            raise CookieError("新 Cookie 未通过登录验证，未更新 Secrets。")
        if previous_id is not None and previous_id != validator.user_id:
            raise CookieError("续期前后的账号不一致，已停止更新 Secrets。")
        validator.check_task_access()

        self.user_id = validator.user_id
        github = GitHubService(self.logger, token, repo)
        if not github.update_cookies(updated.secrets(), current.secrets()):
            raise CookieSaveError(
                "新 Cookie 验证通过，但写入 GitHub Secrets 失败。"
                "请检查 GH_TOKEN 的有效期、仓库 Secrets 写入权限和两项 Cookie 是否配套。"
            )
        self.logger.info("已验证新 Cookie 并更新 GitHub Secrets")
        self.notifier.send_notification(
            "网易云音乐合伙人 - Cookie 更新成功", "已验证新 Cookie 并更新 GitHub Secrets。"
        )
        return True
