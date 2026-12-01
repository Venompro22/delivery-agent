"""🧪 Test setup: a fake world (passwords + temporary files) so tests never touch real data."""
import os
import sys

import pytest

os.environ["DASHBOARD_PASSWORD"] = "owner-pass"
os.environ["SKIP_AUTO_RETRAIN"] = "1"
os.environ.pop("COOKIE_SECURE", None)
os.environ.pop("DATABASE_URL", None)     # tests always use temporary SQLite, never Neon
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fileapp                      # noqa: E402
from store import OrderStore        # noqa: E402
from users import UserStore         # noqa: E402
from limiter import LoginLimiter    # noqa: E402
from audit import AuditLog          # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A fresh browser + empty temporary data for every test."""
    fileapp.store = OrderStore(str(tmp_path / "orders.json"))
    monkeypatch.setattr(fileapp, "SESSION_VERSION_PATH", str(tmp_path / ".session_version"))
    monkeypatch.setattr(fileapp, "FEEDBACK_PATH", str(tmp_path / "feedback.jsonl"))
    monkeypatch.setattr(fileapp.time, "sleep", lambda seconds: None)
    fileapp.users = UserStore(str(tmp_path / "test.db"))
    fileapp.limiter = LoginLimiter(str(tmp_path / "test.db"))
    fileapp.audit = AuditLog(str(tmp_path / "test.db"))
    # 2FA and alerts point at temp paths too, so a real setup on this machine
    # never changes what the tests see.
    monkeypatch.setattr(fileapp, "TWOFA_PATH", str(tmp_path / ".owner_2fa"))
    monkeypatch.setattr(fileapp, "PANIC_PATH", str(tmp_path / ".panic_mode"))
    import alerts
    monkeypatch.setattr(alerts, "ALERT_LOG", str(tmp_path / "alerts.log"))
    return fileapp.app.test_client()


def login(c, password):
    return c.post("/login", data={"password": password})


def login_driver(c, phone="13900139000", password="driver-pass-42"):
    """Log in as an approved driver account (created the first time)."""
    if not fileapp.users.by_phone(phone):
        u = fileapp.users.create(phone, "Test Driver", password)
        fileapp.users.set_status(u["id"], "approved")
    return c.post("/login", data={"phone": phone, "password": password})


@pytest.fixture(autouse=True)
def _isolate_logs(tmp_path, monkeypatch):
    """Every test writes its security log and alerts to temp files, never to the real ones."""
    import alerts
    monkeypatch.setattr(fileapp, "audit", AuditLog(str(tmp_path / "audit.db")))
    monkeypatch.setattr(alerts, "ALERT_LOG", str(tmp_path / "alerts.log"))


# ---------- The clock: "today" tests never depend on the hour they run at ----------
import datetime as _dt   # noqa: E402
import time as _time     # noqa: E402

_REAL_TIME, _REAL_LOCALTIME = _time.time, _time.localtime
_REAL_STRFTIME, _REAL_CTIME = _time.strftime, _time.ctime


class _FakeDateTime(_dt.datetime):
    """datetime whose now() follows the faked time.time() (the app does `from datetime import datetime`)."""
    @classmethod
    def now(cls, tz=None):
        return _dt.datetime.fromtimestamp(_time.time(), tz)


def set_clock(monkeypatch, hour: int, minute: int = 0) -> float:
    """Make it HH:MM today (shop time) for the app and the test, still ticking from there (a frozen clock
    would hang anything that waits). Covers time.time, localtime / strftime / ctime without a time,
    and datetime.now in every app module. Returns the new "now"."""
    lt = _REAL_LOCALTIME()
    target = _time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, minute, 0, 0, 0, -1))
    offset = target - _REAL_TIME()

    def fake_time():
        return _REAL_TIME() + offset
    monkeypatch.setattr(_time, "time", fake_time)
    monkeypatch.setattr(_time, "localtime", lambda secs=None: _REAL_LOCALTIME(fake_time() if secs is None else secs))
    monkeypatch.setattr(_time, "strftime",
                        lambda fmt, t=None: _REAL_STRFTIME(fmt, _time.localtime() if t is None else t))
    monkeypatch.setattr(_time, "ctime", lambda secs=None: _REAL_CTIME(fake_time() if secs is None else secs))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for mod in list(sys.modules.values()):           # the app's own modules only
        if getattr(mod, "datetime", None) is _dt.datetime and (getattr(mod, "__file__", "") or "").startswith(root):
            monkeypatch.setattr(mod, "datetime", _FakeDateTime)
    return target


@pytest.fixture(autouse=True)
def _test_clock(monkeypatch):
    """TEST_CLOCK=HH:MM runs the whole suite as if it were that time today (e.g. 00:05: proves
    nothing depends on the hour). Unset: the real clock."""
    hhmm = os.environ.get("TEST_CLOCK", "")
    if hhmm:
        h, m = hhmm.split(":")
        set_clock(monkeypatch, int(h), int(m))


@pytest.fixture
def midday(monkeypatch):
    """12:00 today: GPS points laid "15 min ago" and orders "delivered this morning" are always today."""
    return set_clock(monkeypatch, 12)


# ---------- Timing assertions that never flake ----------
def perf_budget_s() -> float:
    """The time budget of a timing test: PERF_BUDGET_MS (default 50 ms; CI sets more, its runners are slower)."""
    return float(os.environ.get("PERF_BUDGET_MS", "50")) / 1000


def best_of(fn, runs: int = 5, setup=None) -> float:
    """Seconds of the fastest of `runs` calls after one untimed warm-up call. The minimum is what the
    code costs; slower runs are the machine doing something else (a busy laptop, a shared CI runner).
    setup() runs before every call, untimed (e.g. to rebuild the state the call consumes)."""
    if setup:
        setup()
    fn()                                              # warm-up: imports, caches, first table touches
    best = float("inf")
    for _ in range(runs):
        if setup:
            setup()
        t = _time.perf_counter()
        fn()
        best = min(best, _time.perf_counter() - t)
    return best
