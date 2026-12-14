import json
import os
import random
from typing import Any, Dict


class Config:
    def __init__(self):
        self.config_data: Dict = self._load_config()
    
    def _load_config(self) -> Dict:
        config = self._load_from_env() if self._check_env_variables() else self._load_from_file()
        # 允许临时覆盖本地试验开关，空值沿用配置文件设置。
        override = os.getenv("SCORE_FIVE_TEST", "").strip().lower()
        if override:
            if override not in ("true", "false", "1", "0", "yes", "no"):
                raise ValueError("SCORE_FIVE_TEST 必须是布尔值")
            config["score_five_test"] = override in ("true", "1", "yes")
        config.setdefault("score_five_test", False)
        config.setdefault("score", 3)
        # 两种配置来源都允许使用环境变量覆盖自动登录和 Secrets 写入凭据。
        for key in ("NETEASE_PHONE", "NETEASE_PASSWORD", "NETEASE_MD5_PASSWORD", "GH_TOKEN", "GH_REPO"):
            if os.getenv(key):
                config[key.lower()] = os.environ[key]
        return config
    
    def _check_env_variables(self) -> bool:
        # Actions 会把未设置的 Secret 传为空串。此时仍应走环境变量和恢复流程。
        return os.getenv("GITHUB_ACTIONS") == "true" or all(
            os.getenv(name) for name in ("MUSIC_U", "CSRF")
        )
    
    def _load_from_env(self) -> Dict:
        config = {}
        
        # 必需的环境变量
        config["Cookie_MUSIC_U"] = os.getenv("MUSIC_U")
        config["Cookie___csrf"] = os.getenv("CSRF")
        
        # 可选的环境变量
        config["weekly_report"] = os.getenv("WEEKLY_REPORT", "").lower() in ("1", "true", "yes")
        if notify_email := os.getenv("NOTIFY_EMAIL"):
            config["notify_email"] = notify_email
        if email_password := os.getenv("EMAIL_PASSWORD"):
            config["email_password"] = email_password
        if smtp_server := os.getenv("SMTP_SERVER"):
            config["smtp_server"] = smtp_server
        if smtp_port := os.getenv("SMTP_PORT"):
            config["smtp_port"] = int(smtp_port)
        if wait_min := os.getenv("WAIT_TIME_MIN"):
            config["wait_time_min"] = float(wait_min)
        if wait_max := os.getenv("WAIT_TIME_MAX"):
            config["wait_time_max"] = float(wait_max)
        if score := os.getenv("SCORE", "").strip():
            config["score"] = int(score)
        # Actions 把未配置的 Secret 传为空串，和省略配置一样采用默认上限。
        full = os.getenv("FULL_EXTRA_TASKS", "").strip().lower()
        config["full_extra_tasks"] = not full or full in ("1", "true", "yes")
            
        config.setdefault("wait_time_min", 15)
        config.setdefault("wait_time_max", 20)
        
        return config
    
    def _load_from_file(self) -> Dict:
        try:
            config_path = "config/setting.json"
            if not os.path.exists(config_path):
                raise FileNotFoundError(f"配置文件 {config_path} 不存在")
                
            with open(config_path, "r", encoding="utf-8") as file:
                config = json.loads(file.read())
                
            self._validate_config(config)
            return config
            
        except Exception as e:
            raise RuntimeError("无法加载 config/setting.json") from e
            
    def _validate_config(self, config: Dict) -> None:
        required_keys = ["Cookie_MUSIC_U", "Cookie___csrf"]
        for key in required_keys:
            if not config.get(key):
                raise ValueError(f"配置文件中缺少必要的配置项: {key}")
        
        # 设置默认值
        config.setdefault("wait_time_min", 15)
        config.setdefault("wait_time_max", 20)
        config.setdefault("smtp_server", "smtp.gmail.com")
        config.setdefault("smtp_port", 465)
        config.setdefault("full_extra_tasks", True)
        config.setdefault("weekly_report", False)
        switches = ("weekly_report", "full_extra_tasks", "score_five_test")
        if any(type(config.get(k, False)) is not bool for k in switches):
            raise ValueError("任务开关必须是 JSON 布尔值")

    def get(self, key: str, default: Any = None) -> Any:
        """获取配置项"""
        return self.config_data.get(key, default)

    def get_wait_time(self) -> float:
        """获取随机等待时间"""
        min_time = float(self.get("wait_time_min", 15))
        max_time = float(self.get("wait_time_max", 20))
        return random.uniform(min_time, max_time)
