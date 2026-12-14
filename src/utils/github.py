import base64
from typing import Dict

import nacl.public
import requests

from .logger import Logger


class GitHubService:
    def __init__(self, logger: Logger, token: str, repo: str):
        self.logger = logger
        self.url = f"https://api.github.com/repos/{repo}/actions/secrets"
        self.headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github+json",
        }

    def _put(self, name: str, value: str, key: dict) -> bool:
        box = nacl.public.SealedBox(nacl.public.PublicKey(base64.b64decode(key["key"])))
        payload = {
            "encrypted_value": base64.b64encode(box.encrypt(value.encode())).decode(),
            "key_id": key["key_id"],
        }
        try:
            response = requests.put(
                f"{self.url}/{name}",
                headers=self.headers,
                json=payload,
                timeout=(5, 15),
                allow_redirects=False,
            )
        except requests.RequestException:
            self.logger.error(f"写入 {name} 时无法连接 GitHub")
            return False
        if response.status_code not in (201, 204):
            self.logger.error(f"写入 {name} 失败（HTTP {response.status_code}）")
            return False
        return True

    def get_public_key(self):
        response = requests.get(
            f"{self.url}/public-key", headers=self.headers, timeout=(5, 15), allow_redirects=False
        )
        if response.status_code != 200:
            self.logger.error(f"读取 GitHub 公钥失败（HTTP {response.status_code}）")
            return None
        return response.json()

    def save_progress(self, encoded: str) -> bool:
        key = self.get_public_key()
        return key is not None and self._put("NCMP_PROGRESS", encoded, key)

    def update_cookies(self, cookies: Dict[str, str], previous: Dict[str, str]) -> bool:
        if not cookies.get("MUSIC_U") or not cookies.get("CSRF"):
            self.logger.error("拒绝写入不完整的 Cookie")
            return False
        changes = [name for name in ("MUSIC_U", "CSRF") if cookies[name] != previous.get(name)]
        if not changes:
            return True
        try:
            key = self.get_public_key()
            if key is None:
                return False
            for name in changes:
                if not self._put(name, cookies[name], key):
                    # GitHub 的两次写入不是事务。第二次失败时尽量恢复第一项。
                    if name != changes[0]:
                        first = changes[0]
                        if previous.get(first) and self._put(first, previous[first], key):
                            self.logger.warning(f"已恢复 {first} 的旧值")
                        else:
                            self.logger.error("无法恢复第一项，请检查两项 Secrets 是否来自同一次登录")
                    return False
            return True
        except (requests.RequestException, ValueError, KeyError, TypeError):
            self.logger.error("无法读取 GitHub 公钥或加密 Cookie")
            return False
