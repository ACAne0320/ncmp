import logging


class Logger:
    def __init__(self, log_level: int = logging.INFO):
        # 配置日志格式
        logging.basicConfig(
            level=log_level,
            format='%(asctime)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        # urllib3 的调试日志可能包含带 csrf_token 的完整请求 URL。
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        self.logger = logging.getLogger(__name__)

    def debug(self, message: str) -> None:
        self.logger.debug(message)

    def warning(self, message: str) -> None:
        self.logger.warning(message)

    def info(self, message: str) -> None:
        self.logger.info(message)

    def error(self, message: str) -> None:
        self.logger.error(message)

    def end(self, message: str, is_error: bool = False) -> None:
        if is_error:
            self.error(message)
        else:
            self.info(message) 