import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from features import jev
from features.job_tasks import keyword_subject
from features.workwise import matching_titles

logger = logging.getLogger(__name__)

BATCH = 15
WORKERS = 4
MAX_CACHED = 300_000
MAX_JOBS = 1500
MAX_CHARS = 2500
KEEP_AT = 0.5

_scores = {}
_scores_lock = threading.Lock()


def _question(job):
    return {
        "type": "noul",
        "instructions": {
            "job_title": job["Title"],
            "job_description": (job["Description"] or "")[:MAX_CHARS],
            "question": "Judged from `job_title` and `job_description` in this question, does the daily work of this job "
                        "include the specific subject or role named in `subject`?",
        },
        "criteria": {
            "true": "The job does that subject or role, or a synonym, translation or specialism of it, as a real part of "
                    "its work.",
            "false": "The job is a different occupation or subject, even if it is in the same broad field, at an employer "
                     "in that field, or shares only the position type, such as working student, intern, junior or senior.",
        },
    }


def _ask(keywords, jobs):
    reply = jev.ask({"search_keywords": keywords, "subject": keyword_subject(keywords)},
                    {f"j{i}": _question(job) for i, job in enumerate(jobs)})
    if reply is None:
        return None
    try:
        return {job["Link"]: float(reply[f"j{i}"]["noul"]) for i, job in enumerate(jobs)}
    except (KeyError, TypeError, ValueError) as e:
        logger.warning(f"Unusable feed answer: {e}")
        return None


def scores(keywords, jobs):
    with _scores_lock:
        known = {j["Link"]: _scores[(keywords, j["Link"])] for j in jobs if (keywords, j["Link"]) in _scores}
    missing = [j for j in jobs if j["Link"] not in known]
    batches = [missing[i:i + BATCH] for i in range(0, len(missing), BATCH)]
    if not batches:
        return known
    down = threading.Event()

    def judge(batch):
        found = None if down.is_set() else _ask(keywords, batch)
        if found is None:
            down.set()
        return found or {}

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        fresh = {link: s for part in pool.map(judge, batches) for link, s in part.items()}
    with _scores_lock:
        if len(_scores) + len(fresh) > MAX_CACHED:
            _scores.clear()
        _scores.update({(keywords, link): s for link, s in fresh.items()})
    return {**known, **fresh}


def relevant(keywords, jobs):
    known = scores(keywords, jobs[:MAX_JOBS])
    unjudged = matching_titles(keywords, [j for j in jobs if j["Link"] not in known])
    kept = {link for link, score in known.items() if score >= KEEP_AT} | {j["Link"] for j in unjudged}
    return [j for j in jobs if j["Link"] in kept]
