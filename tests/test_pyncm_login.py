"""手动登录诊断。只有直接运行此脚本时才提交一次真实登录请求。"""

import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.auth import AuthService
from src.utils.config import Config
from src.utils.logger import Logger
from src.validators.cookie import CookieError


def main() -> int:
    logger = Logger()
    try:
        config = Config()
        AuthService(logger).login(
            config.get("netease_phone"),
            password=config.get("netease_password"),
            md5_password=config.get("netease_md5_password"),
        )
    except CookieError as exc:
        logger.error(str(exc))
        return 1
    except Exception as exc:
        logger.error(f"登录测试异常（{type(exc).__name__}）")
        return 1
    logger.info("登录成功，已获取两项 Cookie。测试未写入 Secrets。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
