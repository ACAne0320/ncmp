"""Private, account-bound progress for the active day and recent settlements."""

import hashlib
import json
import os
import re
import secrets
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .errors import TaskError, UncertainSubmission
from .evaluation import TOTALS, valid_report
from .experiment import TRIAL_TAG, combine_trials, is_trial, next_arm, valid_slots, valid_trial
from .tasks.daily import valid_id


def today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def fingerprint(salt, value):
    return hashlib.sha256(salt + str(value).encode()).hexdigest()[:32]


def legacy_ref(salt, work, score=None):
    """Older runs recorded title/artist pairs but did not reliably log work IDs."""
    names = [work.get(k) for k in ("name", "authorName")]
    if any(not isinstance(v, str) or not v.strip() or "***" in v for v in names):
        raise TaskError("无法核对旧版作品信息，停止追加评分。")
    fields = [unicodedata.normalize("NFC", v.strip()) for v in names]
    if score is not None:
        if not re.fullmatch(r"[1-5](?:\.0+)?", str(score)):
            raise TaskError("旧版基础评分缺少有效星级，停止追加评分。")
        fields.append(int(float(score)))
    return fingerprint(salt, json.dumps(fields, separators=(",", ":")))


def progress_path():
    directory = os.getenv("NCMP_STATE_DIR")
    if not directory and os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_TEMP"):
        run, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
        directory = Path(os.environ["RUNNER_TEMP"]) / f"ncmp-{run}-{attempt}"
    return Path(directory or ".ncmp") / "progress.json"


@contextmanager
def _lock(path):
    # Released by the OS even after an interrupted run.
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise TaskError("已有本地任务在执行。") from None
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise TaskError("已有本地任务在执行。") from None
        yield


def _ref(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{32}", value))


def _count(value):
    return type(value) is int and value >= 0


def _rating(pair):
    # Two fields for ordinary scores. The old 3/4 trial stored the integer 4.
    if not (isinstance(pair, list) and len(pair) in (2, 3) and type(pair[0]) is int
            and 1 <= pair[0] <= 5 and type(pair[1]) is bool):
        return False
    return (len(pair) == 2 or is_trial(pair)
            or (type(pair[2]) is int and pair[2] == 4 and pair[0] in (3, 4)))


def _unique_refs(items):
    return isinstance(items, list) and all(_ref(k) for k in items) and len(set(items)) == len(items)


def _valid_import(data):
    """A one-day migration requires evidence for every prior rating, never a bare count."""
    fields = {"version", "salt", "date", "week", "expected", "base", "prior", "rules"}
    if set(data) != fields:
        return False
    rules = data["rules"]
    return (
        _ref(data["salt"]) and date.fromisoformat(data["date"]).isoformat() == data["date"]
        and re.fullmatch(r"[1-9]\d{0,3}-[1-4]", data["week"])
        and _unique_refs(data["base"]) and len(data["base"]) > 0 and _unique_refs(data["prior"])
        and isinstance(rules, list) and len(rules) == 3 and all(_count(v) and v > 0 for v in rules)
        and len(data["prior"]) <= rules[2] and _count(data["expected"])
        and data["expected"] >= rules[0] + rules[1] * len(data["prior"])
    )


def _valid_day(day):
    fields = {"week", "task", "expected", "base_done", "ratings", "observed", "extra"}
    optional = {"pending", "credit_uncertain", "attempted", "prior"}
    if not isinstance(day, dict) or not fields <= day.keys() <= fields | optional:
        return False
    pending = day.get("pending")
    ratings, observed = day["ratings"], day["observed"]
    return (
        _ref(day["task"]) and re.fullmatch(r"[1-9]\d{0,3}-[1-4]", day["week"])
        and _count(day["expected"]) and _count(day["extra"]) and type(day["base_done"]) is bool
        and type(day.get("credit_uncertain", False)) is bool
        and _unique_refs(observed) and len(observed) <= day["extra"]
        and _unique_refs(day.get("attempted", []))
        and _unique_refs(day.get("prior", [])) and len(day.get("prior", [])) <= day["extra"]
        and isinstance(ratings, dict) and all(
            _ref(k) and _rating(pair) and (not pair[1] or k in observed) for k, pair in ratings.items())
        and ("pending" not in day or (isinstance(pending, list) and len(pending) in (3, 4)
             and _ref(pending[0]) and pending[0] not in ratings and _rating(pending[1:])))
        and valid_slots(list(ratings.values()) + ([pending[1:]] if pending else []))
    )


def load_state(content):
    try:
        data = json.loads(content)
        if isinstance(data, dict) and data.get("version") == "legacy-day" and _valid_import(data):
            return data
        required = {"version", "salt", "owner", "days", "weeks"}
        if not (isinstance(data, dict) and required <= data.keys() <= required | {"trial_archive", "five_star_archive"}
                and ("trial_archive" not in data or (valid_trial(data["trial_archive"])
                     and "partial" not in data["trial_archive"]))
                and ("five_star_archive" not in data or (valid_trial(data["five_star_archive"])
                     and "partial" in data["five_star_archive"]))
                and type(data["version"]) is int and data["version"] == 1
                and _ref(data["salt"]) and _ref(data["owner"])
                and isinstance(data["days"], dict) and len(data["days"]) <= 14
                and isinstance(data["weeks"], dict) and len(data["weeks"]) <= 12):
            raise ValueError
        for key, day in data["days"].items():
            if date.fromisoformat(key).isoformat() != key or not _valid_day(day):
                raise ValueError
        for key, week in data["weeks"].items():
            if not (re.fullmatch(r"[1-9]\d{0,3}-[1-4]", key) and valid_report(week)
                    and week.keys() <= set(TOTALS) | {"groups", "replay", "tracked", "notified", "trial"}
                    and _count(week["tracked"]) and type(week.get("notified", False)) is bool
                    and ("groups" not in week or week["tracked"] == week["evaluateCount"])):
                raise ValueError
        return data
    except (KeyError, ValueError, TypeError):
        raise TaskError("进度文件已损坏，为防止重复评分，本次停止。") from None


class Progress:
    def __init__(self, path, account, data):
        self.path = path
        self.date = today()
        if not valid_id(account):
            raise TaskError("账号标识缺失，无法隔离评分进度。")
        self.initial = data if data and data["version"] == "legacy-day" else None
        if self.initial and self.initial["date"] > self.date.isoformat():
            raise TaskError("旧版进度日期晚于当前北京时间，未执行任务。")
        if data is None or self.initial:
            salt = bytes.fromhex(self.initial["salt"]) if self.initial else secrets.token_bytes(16)
            data = {"version": 1, "salt": salt.hex(), "owner": fingerprint(salt, account),
                    "days": {}, "weeks": {}}
        self.salt = bytes.fromhex(data["salt"])
        if data["owner"] != fingerprint(self.salt, account):
            raise TaskError("登录账号与进度不一致，请检查账号，或为不同账号使用独立进度目录。")
        self.data = data
        self.days = data["days"]
        self.weeks = data["weeks"]
        # Two full weeks cover the previous settlement even at the end of this week.
        cutoff = (self.date - timedelta(days=13)).isoformat()
        for key in list(self.days):
            if key > self.date.isoformat():
                raise TaskError("进度日期晚于当前北京时间，请检查系统时钟。")
            if key < cutoff:
                del self.days[key]
            elif key != self.date.isoformat():
                self.days[key].pop("attempted", None)
                self.days[key].pop("prior", None)
        self.day = self.days.get(self.date.isoformat())

    @classmethod
    @contextmanager
    def open(cls, account):
        path = progress_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _lock(path.with_suffix(".lock")):
            data = load_state(path.read_bytes()) if path.exists() else None
            yield cls(path, account, data)

    def save(self):
        payload = json.dumps(self.data, separators=(",", ":"), allow_nan=False).encode()
        tmp = tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False)
        try:
            with tmp:
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, self.path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def remember_week(self, week, report):
        self.weeks[week] = report
        while len(self.weeks) > 12:
            oldest = min(self.weeks, key=lambda w: tuple(map(int, w.split("-"))))
            trial = self.weeks.pop(oldest).get("trial")
            if trial is not None and "partial" in trial:
                self.data["five_star_archive"] = combine_trials(self.data.get("five_star_archive"), trial)

    def trial_totals(self):
        return combine_trials(self.data.get("five_star_archive"), *(r.get("trial") for r in self.weeks.values()))

    def check_date(self):
        if today() != self.date:
            raise TaskError("已跨过北京时间零点，停止使用昨日任务。")

    def ref(self, work):
        return fingerprint(self.salt, work["id"])

    def _import_day(self, week, points, daily):
        initial = self.initial
        if (not daily.done or not daily.rows or any(row.get("score") is None for row in daily.rows)
                or initial["week"] != week or initial["expected"] != points
                or initial["rules"] != [daily.points, daily.extra_points, daily.extra_limit]
                or sorted(initial["base"]) != sorted(
                    legacy_ref(self.salt, row["work"], row.get("score")) for row in daily.rows)):
            raise TaskError("旧版进度与当前任务、积分或计分规则不符，未追加评分。")
        return {
            "ratings": {self.ref(row["work"]): [int(float(row["score"])), False] for row in daily.rows},
            "prior": initial["prior"], "extra": len(initial["prior"]),
        }

    def _prior_works(self, week, trial):
        """Do not assign a returning work to a second arm after a date change."""
        refs = set()
        for day in self.days.values():
            if day is self.day or day["week"] != week:
                continue
            refs.update(key for key, row in day["ratings"].items() if trial or len(row) == 3)
            if trial:
                refs.update(day["observed"])
            pending = day.get("pending")
            if pending and (trial or len(pending) == 4):
                refs.add(pending[0])
        return refs

    def begin(self, week, points, daily, *, trial=False):
        self.check_date()
        self.prior_works = self._prior_works(week, trial)
        if any(not row["completed"] and self.ref(row["work"]) in self.prior_works for row in daily.rows):
            raise TaskError("基础列表包含本周已评或待确认的作品，未重复提交。")
        if trial:
            # This also protects manually completed daily rows in the extra list.
            self.prior_works.update(self.ref(row["work"]) for row in daily.rows if row["completed"])
        task = fingerprint(self.salt, f"{daily.task_id}:{daily.count}:{daily.points}:"
                                      f"{daily.extra_points}:{daily.extra_limit}")
        if self.day is None:
            initial = {}
            if self.initial and self.initial["date"] == self.date.isoformat():
                initial = self._import_day(week, points, daily)
            elif daily.done and daily.extra_limit:
                raise TaskError("基础任务已完成，但没有可信的当日进度，未追加额外评分。")
            self.day = self.days[self.date.isoformat()] = {
                "week": week, "task": task, "expected": points, "base_done": daily.done,
                "ratings": {}, "observed": [], "extra": 0, **initial,
            }
            self.save()
        elif self.day["week"] != week:
            raise TaskError("日内结算周次变更，停止评分并保留进度。")
        if self.day["task"] != task or (self.day["base_done"] and not daily.done):
            raise TaskError("基础任务标识或完成状态发生变化，未重复提交。")
        if self.day.get("credit_uncertain"):
            raise TaskError("此前的额外评分回执未确认积分，本日暂停后续提交。")
        # An interruption can occur after the final POST but before the caller
        # records the resulting credit. Require both balance and row evidence.
        required = self.day["expected"]
        if daily.done and not self.day["base_done"]:
            required += daily.points
        pending = self.day.get("pending")
        if pending and pending[2]:
            required += daily.extra_points
        if points < required:
            raise TaskError("上次受理的积分尚未完全到账，未重新提交。")
        self.day["base_done"] = daily.done
        self.start_balance = points
        # Reconcile an uncertain extra before advancing the balance, otherwise
        # an interrupted second run would require the same point twice.
        if not pending or not pending[2]:
            self.day["expected"] = points

    def reconcile(self, rows, *, extra):
        """Only positive evidence can resolve an interrupted submission."""
        pending = self.day.get("pending")
        if not extra and not self.day["base_done"]:
            accepted = {key for key, row in self.day["ratings"].items() if not row[1]}
            if not accepted.issubset(self.ref(row["work"]) for row in rows):
                raise TaskError("已受理作品从基础任务中消失，停止提交。")
        for row in rows:
            ref = self.ref(row["work"])
            if row["completed"]:
                if (extra and "prior" in self.day and ref not in self.day["ratings"]
                        and not (pending and pending[0] == ref)
                        and legacy_ref(self.salt, row["work"]) not in self.day["prior"]):
                    raise TaskError("额外任务出现旧进度之外的已完成作品，未追加评分。")
                if pending and pending[0] == ref and pending[2] == extra:
                    if type(row.get("score")) in (int, float) and row["score"] == pending[1]:
                        self.day["ratings"][ref] = pending[1:]
                    if extra:
                        self.day["extra"] += 1
                        self.day["expected"] = self.start_balance
                    del self.day["pending"]
                    pending = None
                if extra and ref not in self.day["observed"]:
                    self.day["observed"].append(ref)
            elif not extra and ref in self.day["ratings"]:
                raise TaskError("已受理的基础评分尚未同步，未重复提交。")
        if pending and pending[2] == extra:
            raise TaskError("上次提交结果仍不明确，暂停本日后续评分。")
        if extra:
            self.day["extra"] = max(self.day["extra"], len(self.day["observed"]))
        self.save()

    def start_extra(self, work):
        """Reserve before the first side effect, even if its response is lost."""
        self.check_date()
        ref = self.ref(work)
        attempted = self.day.setdefault("attempted", [])
        if ref in self.prior_works or ref in attempted or ref in self.day["ratings"] or ref in self.day["observed"]:
            return False
        if "prior" in self.day and legacy_ref(self.salt, work) in self.day["prior"]:
            return False
        attempted.append(ref)
        self.save()
        return True

    def submit(self, signer, work, *, extra=False, points=0):
        ref = self.ref(work)
        if ref in self.day["ratings"] or self.day.get("pending"):
            raise TaskError("存在重复作品或未确认的提交，已停止评分。")

        def choose_arm(is_extra):
            return next_arm(self.salt, self.date.isoformat(), self.day["ratings"], is_extra)

        def mark(score, trial):
            self.check_date()
            self.day["pending"] = [ref, score, extra]
            if trial:
                self.day["pending"].append(TRIAL_TAG)
            self.save()

        try:
            receipt = signer.sign(work, is_extra=extra, before_send=mark, choose_arm=choose_arm)
        except UncertainSubmission:
            raise  # Keep the durable marker. Never retry an ambiguous write.
        except TaskError:
            self.day.pop("pending", None)
            self.save()
            raise
        pending = self.day.pop("pending")
        if receipt.accepted:
            self.day["ratings"][ref] = pending[1:]
            if extra:
                self.day["observed"].append(ref)
                self.day["extra"] += 1
                self.day["expected"] += points
                if receipt.points != points:
                    self.day["credit_uncertain"] = True
            self.day["extra"] = max(self.day["extra"], receipt.extra_count or 0)
        self.save()
        if receipt.accepted and extra and receipt.points != points:
            raise TaskError("额外评分已受理，但回执积分缺失或与规则不符，未重复提交。")
        return receipt.accepted
