"""Problem reports to the master admin in Telegram (owner's request, 2026-10-23).

One line per problem (owner, 2026-10-23: "simple, one line what's the issue"):

    🚨 JobQuest · 16:03
    ⚠️ LinkedIn search failed for 16 of 30 alerts, 2 rounds in a row

    ✅ JobQuest · 16:33
    ✅ LinkedIn search works again (was down 30 min)

Each problem has a kind. The first report of a kind goes out at once; while it
lasts it is repeated at most every REPEAT_S; when it clears, one ✅ line
follows. A problem that lasts all day sends about four messages.

Reported: alert checks failing, LinkedIn or Indeed search failing for most
alerts, LinkedIn or Indeed returning no jobs at all (a silent break, e.g. a
page-layout change), most LinkedIn job pages not loading, the judging models
down (features/send_filters.py), the database not reachable, the bot restarting
itself, and a start after an unclean stop (crash, out-of-memory kill).

The LinkedIn and Indeed problems are reported only when they last
LASTING_ROUNDS rounds in a row. Job pages are counted by
features/job_postings.py, so only LinkedIn pages count.

What the bot can't report itself (the server, the bot process or its network
down; rounds that stop finishing) needs an outside check: beat() pings the
Cloudflare Worker in watchdog/ every 5 min, which messages the owner when the
pings stop for 30 min or no round has finished for 2 h (on Alwin's personal
Cloudflare account, see CLAUDE.md). Without WATCHDOG_URL the ping is skipped.

Not reported, because the bot handles them: LinkedIn 429s and its short
job-page pauses, one bad round, memory clean-ups, planned restarts.

Messages go straight to the Bot API over HTTPS, so they work from any thread
and during a restart. Nothing here raises: a failed report is only logged.
"""
import html
import logging
import os
import threading
import time
from datetime import datetime

import requests

from features import job_postings

logger = logging.getLogger(__name__)

REPEAT_S = 6 * 3600
LASTING_ROUNDS = 2
UNREAD_PAGES_MIN = 20
_API = "https://api.telegram.org/bot{token}/sendMessage"
_CLEAN_EXIT_FILE = ".clean_exit"

_owner = [None]
_lock = threading.Lock()
_open = {}          # kind -> {"since": epoch, "last_sent": epoch}
_cycle = None       # notes collected during one alert-check round
_last_round_end = [time.time()]   # start counts as a finished round for the watchdog
_bad_rounds = {}


def setup(owner_id):
    _owner[0] = owner_id


def _send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or not _owner[0]:
        return
    try:
        resp = requests.post(_API.format(token=token), timeout=10, json={
            "chat_id": _owner[0], "text": text[:4096], "parse_mode": "HTML",
            "disable_web_page_preview": True})
        if not resp.json().get("ok"):
            logger.warning(f"Admin problem report refused: {resp.text[:200]}")
    except Exception as e:
        logger.warning(f"Admin problem report failed: {e}")


def _message(head, lines):
    return f"{head} <b>JobQuest</b> · {datetime.now().strftime('%H:%M')}\n" + "\n".join(lines)


def _duration(seconds):
    m = max(1, int(seconds // 60))
    return f"{m} min" if m < 120 else f"{m // 60} h" + (f" {m % 60} min" if m % 60 else "")


def problem(*items):
    """Report problems, one line each: items are (kind, line). A kind already
    reported less than REPEAT_S ago is skipped."""
    lines = []
    now = time.time()
    with _lock:
        for kind, line in items:
            state = _open.get(kind)
            if state and now - state["last_sent"] < REPEAT_S:
                continue
            if state:
                state["last_sent"] = now
                line += f" (since {datetime.fromtimestamp(state['since']).strftime('%H:%M')})"
            else:
                _open[kind] = {"since": now, "last_sent": now}
            lines.append(f"⚠️ {line}")
    if lines:
        _send(_message("🚨", lines))


def resolved(*items):
    """Say reported problems are over, one line each: items are (kind, line).
    Nothing is sent for a kind that was never reported."""
    lines = []
    now = time.time()
    with _lock:
        for kind, line in items:
            state = _open.pop(kind, None)
            if state:
                lines.append(f"✅ {line} (was down {_duration(now - state['since'])})")
    if lines:
        _send(_message("✅", lines))


# --- Start and stop -------------------------------------------------------

def started():
    """Call once at startup. Reports an unclean previous stop."""
    clean = os.path.exists(_CLEAN_EXIT_FILE)
    if clean:
        try:
            os.remove(_CLEAN_EXIT_FILE)
        except OSError:
            pass
    else:
        _send(_message("🚨", ["⚠️ The bot crashed or was killed and has restarted"]))


def stopping_cleanly():
    """Call on every planned exit (systemd stop/restart, self-restart)."""
    try:
        with open(_CLEAN_EXIT_FILE, "w") as f:
            f.write(datetime.now().isoformat())
    except OSError as e:
        logger.warning(f"Could not write {_CLEAN_EXIT_FILE}: {e}")


def restarting_itself(reason):
    """The bot is about to restart itself: report it, then mark the exit as planned."""
    _send(_message("🚨", [f"⚠️ The bot is restarting itself: {html.escape(reason)}"]))
    stopping_cleanly()


# --- Alert-check round ------------------------------------------------------

def cycle_start(n_alerts):
    global _cycle
    _cycle = {"alerts": n_alerts, "failed": [], "linkedin_down": 0, "indeed_down": 0,
              "scrapes": 0, "linkedin_jobs": 0, "indeed_jobs": 0, "pages": job_postings.tally()}


def note_failed(alert_id, error):
    if _cycle is not None:
        _cycle["failed"].append((alert_id, error))


def note_board_down(board):
    if _cycle is not None:
        _cycle[f"{board}_down"] += 1


def note_scrape(linkedin_jobs, indeed_jobs):
    """One alert's scrape: how many jobs each board returned (before any filter)."""
    if _cycle is not None:
        _cycle["scrapes"] += 1
        _cycle["linkedin_jobs"] += linkedin_jobs
        _cycle["indeed_jobs"] += indeed_jobs


def _lasting(kind, bad):
    _bad_rounds[kind] = _bad_rounds.get(kind, 0) + 1 if bad else 0
    return _bad_rounds[kind] >= LASTING_ROUNDS


def _short(error):
    """A few words for an exception, e.g. 'scraping failed' or 'KeyError'."""
    if "Scrape failed on all boards" in error:
        return "scraping failed"
    name, _, text = error.partition(":")
    text = text.strip()
    return f"{name}: {text[:50]}" if text else name


def cycle_end(interrupted=False):
    """Report what went wrong in this round, and what is fixed since the last one."""
    global _cycle
    c, _cycle = _cycle, None
    if c is None or interrupted:
        return
    _last_round_end[0] = time.time()
    n = c["alerts"]
    found, cleared = [], []

    if c["failed"]:
        by_error = {}
        for aid, err in c["failed"]:
            by_error.setdefault(_short(err), []).append(f"#{aid}")
        why = "; ".join(f"{html.escape(e, quote=False)} ({', '.join(ids)})" for e, ids in by_error.items())
        found.append(("alert_failed", f"{len(c['failed'])} of {n} alerts failed: {why}"))
    else:
        cleared.append(("alert_failed", "Alert checks work again"))

    for board, name in (("linkedin", "LinkedIn"), ("indeed", "Indeed")):
        down = c[f"{board}_down"]
        failing = bool(n) and down >= max(3, n // 2)
        if _lasting(board, failing):
            found.append((board, f"{name} search failed for {down} of {n} alerts, "
                                 f"{_bad_rounds[board]} rounds in a row"))
        elif not failing:
            cleared.append((board, f"{name} search works again"))
        # No errors, yet nothing at all from the board: its pages probably changed.
        empty = not failing and c["scrapes"] >= 5 and c[f"{board}_jobs"] == 0
        if _lasting(f"{board}_empty", empty):
            found.append((f"{board}_empty", f"{name} search found no jobs for any alert, "
                                            f"{_bad_rounds[f'{board}_empty']} rounds in a row. "
                                            f"Its page may have changed"))
        elif c[f"{board}_jobs"]:
            cleared.append((f"{board}_empty", f"{name} search finds jobs again"))

    pages = job_postings.tally()
    asked = pages["asked"] - c["pages"]["asked"]
    unread = pages["unread"] - c["pages"]["unread"]
    if asked:
        blocked = unread >= UNREAD_PAGES_MIN and unread > asked - unread
        if _lasting("postings", blocked):
            found.append(("postings", f"LinkedIn job pages did not load, {_bad_rounds['postings']} rounds in a row. "
                                      f"{unread} jobs wait"))
        elif not blocked:
            cleared.append(("postings", "LinkedIn job pages load again"))

    if found:
        problem(*found)
    if cleared:
        resolved(*cleared)


# --- Heartbeat --------------------------------------------------------------

def beat(get_conn, return_conn):
    """Every few minutes: check the database, then tell the outside watchdog
    the bot is alive and when it last finished a round."""
    db_ok = True
    try:
        conn = get_conn()
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            conn.rollback()
        finally:
            return_conn(conn)
    except Exception as e:
        db_ok = False
        problem(("db", f"The database is not reachable ({type(e).__name__})"))
    if db_ok:
        resolved(("db", "The database works again"))

    url = os.environ.get("WATCHDOG_URL", "").strip()
    secret = os.environ.get("WATCHDOG_SECRET", "").strip()
    if not url or not secret:
        return
    try:
        requests.post(url.rstrip("/") + "/beat", timeout=10,
                      headers={"Authorization": f"Bearer {secret}"},
                      json={"round_end": int(_last_round_end[0]), "db_ok": db_ok})
    except Exception as e:
        logger.warning(f"Watchdog ping failed: {e}")
