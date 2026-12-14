"""Fixed read-only partner endpoints shared by diagnostics and the daily job."""

import re

import requests

from .weapi import encode


# The partner service also uses POST for queries. Keep the operation and URL fixed.
_HOST = "https://interface.music.163.com"
_QUERIES = {
    "user": "/weapi/music/partner/user/info/get",
    "home": "/weapi/music/partner/home/get",
    "latest": "/weapi/music/partner/latest/settle/period/get",
    "period": "/weapi/music/partner/period/result/get",
    "week": "/weapi/music/partner/week/result/get",
    "rights": "/weapi/music/partner/song/pick/right/get",
    "daily": "/api/music/partner/daily/task/get",
    "extra": "/api/music/partner/extra/wait/evaluate/work/list",
}
SECTION = re.compile(r"(MMD-[0-9]{13})-([1-9][0-9]{0,3})-([1-4])")
_AUTH_FAILURES = {301, 302, 401, 403, 429, 703, 8821, -460}


class StopReading(Exception):
    """No more requests are allowed in this run."""


def matches_week(data, section):
    match = SECTION.fullmatch(section)
    return (match is not None and isinstance(data, dict) and type(data.get("period")) is int
            and type(data.get("week")) is int and data["period"] == int(match[2])
            and data["week"] == int(match[3]) and data.get("sectionPeriod", section) == section)


class PartnerReader:
    def __init__(self, session):
        self.session = session
        self.codes = {}

    def read(self, query, section=None):
        path = _QUERIES[query]
        label = query
        if query == "week":
            match = SECTION.fullmatch(section or "")
            if not match:
                raise ValueError("invalid week")
            label = f"week_{match[2]}_{match[3]}"
        elif section is not None:
            raise ValueError("unexpected week")
        options = dict(headers={"Referer": "https://mp.music.163.com/"},
                       allow_redirects=False, timeout=(5, 15))
        try:
            if path.startswith("/api/"):
                response = self.session.get(_HOST + path, **options)
            else:
                csrf = self.session.cookies["__csrf"]
                params = {"csrf_token": csrf}
                if section:
                    params["period"] = section
                body = encode(params)
                response = self.session.post(_HOST + path, params={"csrf_token": csrf},
                                             data=body, **options)
            if response.status_code != 200:
                try:
                    error = response.json()
                except ValueError:
                    error = None
                if isinstance(error, dict) and str(error.get("code")) == "8821":
                    self.codes[label] = 8821
                    raise StopReading
                self.codes[label] = f"http_{response.status_code}"
                if 300 <= response.status_code < 400 or response.status_code in _AUTH_FAILURES:
                    raise StopReading
                return None
            reply = response.json()
            if not isinstance(reply, dict) or not re.fullmatch(r"-?[0-9]{1,5}", str(reply.get("code"))):
                raise ValueError
            code = self.codes[label] = int(reply["code"])
            if code in _AUTH_FAILURES:
                raise StopReading
            if code == 200 and isinstance(reply.get("data"), (dict, list)):
                return reply["data"]
            if code == 200:
                self.codes[label] = "no_data"
        except requests.RequestException:
            self.codes[label] = "network_error"
            raise StopReading from None
        except ValueError:
            self.codes[label] = "invalid_response"
        return None
