"""The filter step the alert checker runs on deduped jobs right before sending.

Order: company blocklist (no network), then Jev reads the FULL posting and
answers, in one request:
- for every alert: is the job about the alert's keywords? (job_fit)
- for "Not proficient" alerts: does the posting require German?
  (german_requirement)

For every alert the same request also asks whether the job is the kind and
level of position the keywords name (job_position): "Junior AI Engineer" gets
no senior job, "Working Student AI" no regular full-time job.

For alerts whose location is "Remote", the same request also asks where the
work is done (workplace): on-site jobs are dropped unless the alert allows them.

For alerts with an experience filter the request also asks which level the
posting is written for (job_level), whatever the source: no source applies
the filter itself. Jobs the model is fairly sure are for a level the alert
didn't select are dropped.

A job is judged only on its full description and sent only after a model
has judged it (owner's rule, 2026-10-23). Jev answers; when Jev can't be
reached the identical request goes to Google's Gemini Decision
(features/gemini_decision.py), then to Cloudflare's Clef (features/clef.py).
The owner is told only when Jev and Gemini are both down (2026-12-08).
When the description can't be read, or no model answers, the job is
deferred: not sent and not recorded, so the next cycle sees it again. It is
never judged on its title alone and never sent unchecked.

Descriptions: Indeed rows carry the full text from the scrape (Indeed sits
behind Cloudflare and can't be fetched afterwards). LinkedIn search results
carry none, so the posting is fetched, which also reveals closed jobs.

Jev's answers are stored in `job_checks`, so a job that keeps showing up in
the scrape (dropped jobs are not recorded in sent_jobs) is fetched and asked
about once, across restarts too.
"""
import logging
import time

from features import clef, companies, gemini_decision, german_requirement, jev, job_fit, job_level, job_position, job_postings, job_role, job_tasks, ops_alerts, workplace

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS job_checks (
        job_link TEXT NOT NULL,
        check_key TEXT NOT NULL,
        answer TEXT NOT NULL,
        checked_at TIMESTAMP DEFAULT NOW(),
        PRIMARY KEY (job_link, check_key)
    )
"""

# LinkedIn fetches per alert per cycle. At 1.5 s spacing that is about 40 s.
# Jobs past the cap are deferred and fetched in a later cycle.
MAX_FETCHES = 25
MAX_JUDGED = 60
# Answers older than this are deleted; the checker stops seeing a job long before.
_KEEP_DAYS = 14
MAX_UNREAD_LOGGED = 10
_PRUNE_EVERY_S = 6 * 3600
_MODELS_BACK = ("models", "A model is judging jobs again")
# Stored for a closed LinkedIn posting, so it isn't fetched again.
_CLOSED_KEY = "closed"
_last_prune = [0.0]


def _stored(cursor, link, keys):
    cursor.execute(
        "SELECT check_key, answer FROM job_checks WHERE job_link = %s AND check_key = ANY(%s)",
        (link, list(keys)),
    )
    return {row["check_key"]: row["answer"] for row in cursor.fetchall()}


def _store(cursor, link, answers):
    for key, value in answers.items():
        cursor.execute(
            """INSERT INTO job_checks (job_link, check_key, answer) VALUES (%s, %s, %s)
               ON CONFLICT (job_link, check_key) DO UPDATE
               SET answer = EXCLUDED.answer, checked_at = NOW()""",
            (link, key, value),
        )


def _prune(cursor):
    if time.monotonic() - _last_prune[0] < _PRUNE_EVERY_S:
        return
    _last_prune[0] = time.monotonic()
    cursor.execute(
        "DELETE FROM job_checks WHERE checked_at < NOW() - make_interval(days => %s)",
        (_KEEP_DAYS,),
    )


def _description(job, fetch_budget):
    """Return (full description or None if not readable now, closed)."""
    if not job_postings.linkedin_job_id(job["Link"]):
        # Indeed: the scrape's text, or nothing (it can't be fetched afterwards).
        return job.get("Description") or None, False
    # LinkedIn: always the posting page, the full text plus open/closed, even
    # when the JobQuest fallback scrape brought some description along.
    posting = job_postings.peek(job["Link"])
    if posting is None:
        if fetch_budget[0] <= 0:
            return None, False
        fetch_budget[0] -= 1
        posting = job_postings.fetch(job["Link"])
    if posting.status == job_postings.CLOSED:
        return None, True
    if posting.status != job_postings.OPEN or not posting.description:
        return None, False   # blocked, rate-limited or empty page: try next cycle
    return posting.description, False


def _read(reply, missing, model):
    """Stored values from a model's reply, or None if the reply isn't usable."""
    try:
        fresh = {}
        for i, key in enumerate(missing):
            answer = reply[f"q{i}"]
            if key == german_requirement.CHECK_KEY:
                verdict = german_requirement.verdict(answer)
                if verdict not in (german_requirement.REQUIRED, german_requirement.OPTIONAL,
                                   german_requirement.NOT_STATED):
                    raise ValueError(f"unknown German answer {verdict!r}")
                fresh[key] = verdict
            elif key == workplace.CHECK_KEY:
                fresh[key] = workplace.encode(answer, model)
            elif key == job_level.CHECK_KEY:
                fresh[key] = job_level.encode(answer)
            elif key.startswith(job_position.CHECK_PREFIX):
                fresh[key] = job_position.encode(answer, model)
            else:
                p = job_fit.unrelated_probability(answer)
                if not 0.0 <= p <= 1.0:
                    raise ValueError(f"probability {p}")
                fresh[key] = job_fit.encode(answer, model)
        return fresh
    except (KeyError, TypeError, ValueError) as e:
        logger.warning(f"Unusable model answer: {e}")
        return None


MODELS = (("jev", jev), ("gemini", gemini_decision), ("clef", clef))
_JEV_BACK = ("jev", "Jev or Gemini is judging jobs again")


def _ask_clef(state, ask):
    state = {**state, "subject": job_tasks.keyword_subject(state["search_keywords"])}
    position = {name: job_position.CLEF_QUESTION for name, q in ask.items() if q is job_position.QUESTION}
    others = {name: q for name, q in ask.items() if name not in position}
    answers = {}
    if others:
        reply = clef.ask(state, others)
        if reply is None:
            return None
        answers.update(reply)
    if position:
        reply = clef.ask(state, position)
        if reply is None:
            return None
        answers.update(reply)
    return answers


def _judge(state, missing):
    """Ask Jev, else Gemini, else Clef. Returns (stored values, model name), or (None, None)."""
    # Question names are only for code; the models never see them.
    ask = {f"q{i}": q for i, q in enumerate(missing.values())}
    for name, model in MODELS:
        reply = _ask_clef(state, ask) if model is clef else model.ask(state, ask)
        fresh = _read(reply, missing, name) if reply is not None else None
        if fresh is not None:
            return fresh, name
        if reply is not None:
            model.last_error = "unusable answer"
    return None, None


# Verdicts of Check.job(). Every one except SEND is also a key in apply()'s stats.
SEND = "send"
UNCHECKED = ("no_description", "models_down", "waiting")   # couldn't be judged right now


class Check:
    """Judges jobs one at a time against one set of questions. Alert checks
    (apply) and live searches (features/search_pages.py) share it, so both
    read the full description, ask the same questions and reuse the same
    stored answers."""

    def __init__(self, keywords, *, no_german=False, workplaces=None, levels=None, exact_role=False, max_fetches=MAX_FETCHES, max_judged=None):
        self.keywords = keywords
        self.fit_key = job_fit.check_key(keywords)
        self.position_key = job_position.check_key(keywords)
        self.questions = {self.fit_key: job_fit.QUESTION, self.position_key: job_position.QUESTION}
        if no_german:
            self.questions[german_requirement.CHECK_KEY] = german_requirement.QUESTION
        if workplaces is not None:
            self.questions[workplace.CHECK_KEY] = workplace.QUESTION
        self.no_german = no_german
        self.workplaces = workplaces
        self.levels = levels
        self.exact_role = exact_role
        self.budget = [max_fetches]
        self.max_judged = max_judged
        self.judged = 0
        self.models_down = False   # once every model failed, the rest of this run waits too
        self.by_gemini = 0
        self.by_clef = 0

    def job(self, cursor, job):
        """SEND, or why not: off_topic, needs_german, wrong_place, wrong_level, wrong_position, closed,
        no_description, models_down or waiting (the last three: not judged yet)."""
        link = job["Link"]
        questions = self.questions
        check_level = self.levels is not None
        if check_level:
            questions = {**questions, job_level.CHECK_KEY: job_level.QUESTION}
        answers = _stored(cursor, link, [*questions, _CLOSED_KEY])
        if _CLOSED_KEY in answers:
            return "closed"
        if self.fit_key in answers and job_fit.off_topic(answers[self.fit_key]):
            logger.info(f"Off-topic for '{self.keywords}' (P={answers[self.fit_key]}): {job.get('Title', '')[:80]}")
            return "off_topic"
        missing = {k: q for k, q in questions.items() if k not in answers}

        if missing and self.models_down:
            return "models_down"
        if missing and self.max_judged is not None and self.judged >= self.max_judged:
            return "waiting"
        if missing:
            description, closed = _description(job, self.budget)
            if closed:
                _store(cursor, link, {_CLOSED_KEY: "1"})
                return "closed"
            if description is None:
                return "no_description"
            state = {"search_keywords": self.keywords, "job_title": job.get("Title", ""),
                     "job_description": description}
            self.judged += 1
            fresh, model = _judge(state, missing)
            if fresh is None:
                self.models_down = True
                ops_alerts.problem(("models", f"Jev, Gemini and Clef are down, new jobs are on hold. "
                                              f"Jev: {jev.last_error}. Gemini: {gemini_decision.last_error}. "
                                              f"Clef: {clef.last_error}"))
                return "models_down"
            if model == "clef":
                self.by_clef += 1
                ops_alerts.problem(("jev", f"Jev and Gemini are down, Clef is judging jobs. "
                                           f"Jev: {jev.last_error}. Gemini: {gemini_decision.last_error}"))
                ops_alerts.resolved(_MODELS_BACK)
            else:
                self.by_gemini += model == "gemini"
                ops_alerts.resolved(_JEV_BACK, _MODELS_BACK)
            _store(cursor, link, fresh)
            answers.update(fresh)

        if job_fit.off_topic(answers[self.fit_key]):
            logger.info(f"Off-topic for '{self.keywords}' (P={answers[self.fit_key]}): {job.get('Title', '')[:80]}")
            return "off_topic"
        stage = self._names_stage()
        if stage is None:
            return "models_down"
        if stage and job_position.wrong_position(answers[self.position_key]):
            logger.info(f"Wrong position for '{self.keywords}' (P={answers[self.position_key]}): {job.get('Title', '')[:80]}")
            return "wrong_position"
        if check_level and job_level.wrong_level(answers[job_level.CHECK_KEY], self.levels):
            logger.info(f"Wrong level for '{self.keywords}' ({answers[job_level.CHECK_KEY]}): {job.get('Title', '')[:80]}")
            return "wrong_level"
        if self.exact_role:
            verdict = self._role(cursor, job, answers[self.fit_key])
            if verdict is not None:
                return verdict
        elif answers[self.fit_key].split()[0] == "related":
            verdict = self._duties(cursor, job)
            if verdict is not None:
                return verdict
        if self.no_german and german_requirement.needs_german(answers[german_requirement.CHECK_KEY]):
            return "needs_german"
        if self.workplaces is not None and workplace.wrong_place(answers[workplace.CHECK_KEY], self.workplaces):
            logger.info(f"Not remote for '{self.keywords}' ({answers[workplace.CHECK_KEY]}): {job.get('Title', '')[:80]}")
            return "wrong_place"
        return SEND

    def _names_stage(self):
        for name, model in MODELS:
            try:
                stage = job_position.names_stage(model.ask, self.keywords, name)
            except (KeyError, TypeError, ValueError) as e:
                logger.warning(f"Unusable keyword answer from {name}: {e}")
                continue
            if stage is not None:
                return stage
        return None

    def _role(self, cursor, job, fit):
        title = job.get("Title", "")
        if fit.split()[0] != "match":
            logger.info(f"Not the exact role for '{self.keywords}' ({fit}): {title[:80]}")
            return "other_role"
        link = job["Link"]
        key = job_role.check_key(self.keywords)
        stored = _stored(cursor, link, [key]).get(key)
        if stored is None:
            if self.models_down:
                return "models_down"
            description, closed = _description(job, self.budget)
            if closed:
                _store(cursor, link, {_CLOSED_KEY: "1"})
                return "closed"
            if description is None:
                return "no_description"
            for name, model in MODELS[:2]:
                try:
                    stored = job_role.judge(model.ask, self.keywords, title, description, name)
                except (KeyError, TypeError, ValueError) as e:
                    logger.warning(f"Unusable role answer from {name}: {e}")
                if stored is not None:
                    break
            if stored is None:
                return "models_down"
            _store(cursor, link, {key: stored})
        if job_role.other_role(stored):
            logger.info(f"Not the exact role for '{self.keywords}' ({stored}): {title[:80]}")
            return "other_role"
        return None

    def _duties(self, cursor, job):
        link = job["Link"]
        key = job_tasks.check_key(self.keywords)
        stored = _stored(cursor, link, [key]).get(key)
        if stored is None:
            if self.models_down:
                return "models_down"
            description, closed = _description(job, self.budget)
            if closed:
                _store(cursor, link, {_CLOSED_KEY: "1"})
                return "closed"
            if description is None:
                return "no_description"
            if not job_tasks.lines_of(description):
                stored = job_tasks.NONE
            else:
                for name, model in MODELS[:2]:
                    try:
                        found = job_tasks.judge(model.ask, self.keywords, job.get("Title", ""),
                                                job.get("Company", ""), description)
                    except (KeyError, TypeError, ValueError) as e:
                        logger.warning(f"Unusable duty answer from {name}: {e}")
                        found = None
                    if found is not None:
                        break
                if found is not None:
                    stored = job_tasks.encode(found[1], name)
                else:
                    try:
                        stored = job_tasks.judge_whole(clef.ask, self.keywords, job.get("Title", ""), description)
                    except (KeyError, TypeError, ValueError) as e:
                        logger.warning(f"Unusable duty answer from clef: {e}")
                    if stored is None:
                        return "models_down"
            _store(cursor, link, {key: stored})
        if job_tasks.mention_only(stored):
            logger.info(f"Mention-only for '{self.keywords}' ({stored}): {job.get('Title', '')[:80]}")
            return "off_topic"
        return None


def apply(jobs, *, cursor, keywords, blocked, no_german, workplaces=None, levels=None, exact_role=False):
    """Return (to_send, stats). `blocked` is a set of company keys; `workplaces`
    the allowed workplaces for a remote alert (workplace.allowed_for), else None;
    `levels` the experience levels the alert selected (job_level.allowed_for), else None."""
    stats = {"blocked": 0, "off_topic": 0, "needs_german": 0, "wrong_place": 0, "wrong_level": 0, "wrong_position": 0, "other_role": 0, "closed": 0,
             "no_description": 0, "models_down": 0, "waiting": 0, "by_gemini": 0, "by_clef": 0}
    kept, stats["blocked"] = companies.drop_blocked(jobs, blocked)
    _prune(cursor)

    check = Check(keywords, no_german=no_german, workplaces=workplaces, levels=levels, exact_role=exact_role, max_judged=MAX_JUDGED)
    to_send = []
    unread = []
    for job in kept:
        verdict = check.job(cursor, job)
        if verdict == SEND:
            to_send.append(job)
        else:
            stats[verdict] += 1
            if verdict == "no_description":
                unread.append(job["Link"])
    if unread:
        logger.info(f"No description for '{keywords}', {len(unread)} waiting: {' '.join(unread[:MAX_UNREAD_LOGGED])}")
    stats["by_gemini"] = check.by_gemini
    stats["by_clef"] = check.by_clef
    return to_send, stats
