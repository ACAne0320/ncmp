import hashlib
import logging
import re

import requests
from pyncm import Session
from pyncm.apis.login import LoginRefreshToken, LoginViaCellphone

from ..validators.cookie import CookieError, CookiePair, VerificationRequired
from .logger import Logger


# 上游调试日志包含原始手机号、密码摘要和响应，不能让它们进入 Actions。
logging.getLogger("pyncm.api").disabled = True


class AuthError(CookieError):
    subject = "网易云登录或续期失败"


class _AuthSession(Session):
    http_status = None

    def request(self, method, url, *args, **kwargs):
        kwargs.setdefault("timeout", (5, 15))
        kwargs.setdefault("allow_redirects", False)
        response = super().request(method, url, *args, **kwargs)
        # 先让 pyncm 解码响应，保留非 2xx 中可能携带的验证码提示。
        self.http_status = response.status_code
        return response


def _auth_error(action: str, payload) -> CookieError:
    # pyncm 的 WriteLoginInfo 会直接抛出 Exception(响应字典)。
    if isinstance(payload, dict):
        code = str(payload.get("code", ""))
        message = str(payload.get("message") or payload.get("msg") or "")
    else:
        message = str(payload)
        match = re.search(r"""['"]?code['"]?\s*:\s*['"]?(\d{3,5})\b""", message)
        code = match.group(1) if match else ""

    if code == "8821" or "行为验证码" in message:
        return VerificationRequired(action)
    if action == "登录" and any(text in message for text in ("密码错误", "密码不正确", "密码有误")):
        return AuthError("网易云提示账号或密码错误，请核对手机号和密码配置。")
    suffix = f"（返回码 {code}）" if re.fullmatch(r"\d{3,5}", code) else ""
    return AuthError(f"网易云{action}失败{suffix}，未更新 Secrets，请稍后重试。")


class AuthService:
    def __init__(self, logger: Logger):
        self.logger = logger

    def login(self, phone: str, password: str = None, md5_password: str = None) -> CookiePair:
        if not phone or not (md5_password or password):
            raise AuthError(
                "Cookie 缺失或已失效。请更新 MUSIC_U 和 CSRF，或配置 NETEASE_PHONE "
                "以及 NETEASE_MD5_PASSWORD 或 NETEASE_PASSWORD。"
            )
        self.logger.info("尝试一次手机号登录")
        digest = md5_password or hashlib.md5(password.encode()).hexdigest()
        return self._request("登录", lambda: LoginViaCellphone(phone, passwordHash=digest, ctcode=86))

    def refresh(self, current: CookiePair) -> CookiePair:
        self.logger.info("使用现有 Cookie 请求续期，不提交账号密码")
        return self._request("续期", LoginRefreshToken, current)

    @staticmethod
    def _request(action, call, current=None) -> CookiePair:
        # 每次请求独立持有 Cookie，避免把旧会话的字段当作新登录的返回值。
        with _AuthSession() as session:
            if current:
                current.apply(session)
                session.csrf_token = current.csrf
            try:
                result = call()
            except requests.RequestException as exc:
                raise AuthError(f"网易云{action}请求失败，请稍后重试。") from exc
            except Exception as exc:
                raise _auth_error(action, exc.args[0] if exc.args else None) from exc
            if not isinstance(result, dict) or result.get("code") != 200:
                raise _auth_error(action, result)
            if session.http_status != 200:
                raise AuthError(f"网易云{action}失败（HTTP {session.http_status}），请稍后重试。")

            # 续期响应可以只轮换其中一个字段，其余沿用该会话中的值。
            jar = session.cookies.get_dict()
            if not jar.get("MUSIC_U") or not jar.get("__csrf"):
                raise AuthError(f"网易云{action}未返回完整 Cookie，未更新 Secrets。")
            return CookiePair(jar["MUSIC_U"], jar["__csrf"])
