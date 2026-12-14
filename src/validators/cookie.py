from dataclasses import dataclass
from typing import Tuple

import requests

from ..utils.config import Config
from ..utils.logger import Logger


class CookieError(Exception):
    """可安全写入日志和通知的错误，不包含原始响应或凭据。"""

    subject = "Cookie 检查失败"


class VerificationRequired(CookieError):
    subject = "网易云需要行为验证码"

    def __init__(self, action: str = "检查登录状态"):
        message = f"网易云在{action}时要求行为验证码（8821）。本次已停止，未更新 Secrets。"
        if action == "续期":
            message += "原 Cookie 在续期前验证有效，日常评分会继续使用它，暂时无需操作。"
        else:
            message += (
                "如登录已失效，请在网易云音乐网页版完成验证，"
                "再将同一会话的 MUSIC_U 和 __csrf 更新到仓库的 MUSIC_U 和 CSRF。"
            )
        super().__init__(message)


@dataclass(frozen=True, repr=False)
class CookiePair:
    music_u: str
    csrf: str

    @classmethod
    def from_config(cls, config: Config) -> "CookiePair":
        return cls(config.get("Cookie_MUSIC_U") or "", config.get("Cookie___csrf") or "")

    def apply(self, session: requests.Session) -> None:
        for name, value in (("MUSIC_U", self.music_u), ("__csrf", self.csrf)):
            if value:
                session.cookies.set(name, value, domain=".music.163.com", secure=True)

    def secrets(self) -> dict:
        return {"MUSIC_U": self.music_u, "CSRF": self.csrf}


class CookieValidator:
    def __init__(self, session: requests.Session, logger: Logger):
        self.session = session
        self.logger = logger
        self.user_id = None
        self.check_urls = {
            "user_info": "https://music.163.com/api/nuser/account/get",
            "task_data": "https://interface.music.163.com/api/music/partner/daily/task/get",
        }

    def _get(self, key: str) -> dict:
        try:
            response = self.session.get(self.check_urls[key], timeout=(5, 15), allow_redirects=False)
            data = response.json()
        except ValueError as exc:
            raise CookieError("网易云返回格式异常，请稍后重试。") from exc
        except requests.RequestException as exc:
            raise CookieError("无法完成网易云检查，请稍后重试。") from exc
        if isinstance(data, dict) and str(data.get("code")) == "8821":
            raise VerificationRequired("检查登录状态" if key == "user_info" else "检查合伙人权限")
        if response.status_code != 200:
            raise CookieError(f"网易云检查请求失败（HTTP {response.status_code}），请稍后重试。")
        if not isinstance(data, dict):
            raise CookieError("网易云返回格式异常，请稍后重试。")
        return data

    def is_logged_in(self) -> bool:
        """仅在凭据缺失或明确未登录时返回 False。网络和接口故障不能触发登录。"""
        if not self.session.cookies.get("MUSIC_U") or not self.session.cookies.get("__csrf"):
            return False

        data = self._get("user_info")
        if data.get("code") == 301:
            return False
        if data.get("code") == 200:
            if isinstance(data.get("profile"), dict) and data["profile"]:
                self.user_id = data["profile"].get("userId")
                return True
            if all(field in data and data[field] is None for field in ("account", "profile")):
                return False
        raise CookieError("网易云未返回明确的登录状态，请稍后重试。")

    def check_task_access(self):
        reply = self._get("task_data")
        if reply.get("code") != 200:
            raise CookieError("登录有效，但无法访问音乐合伙人任务，请检查账号权限或稍后重试。")
        return reply.get("data")

    def validate(self) -> Tuple[bool, str]:
        try:
            if not self.is_logged_in():
                return False, "Cookie 缺失或已失效"
            self.check_task_access()
            return True, "Cookie 有效"
        except CookieError as exc:
            return False, str(exc)
