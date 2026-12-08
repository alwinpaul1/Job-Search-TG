"""Remote alerts: does the job's own posting say where the work is done?

An alert with location "Remote" (Harry's #52, #53) gets on-site jobs from
around the world: LinkedIn treats "Remote" as a loose place name and ignores
its own remote-only filter there (checked 2026-10-23: with and without
f_WT=2, the same internships in Nanterre, Calgary, Alabama...). Of 33 jobs
those two alerts received, none was remote: 21 postings named on-site or
hybrid work, 12 said nothing.

So for alerts whose location mentions "remote", Jev reads the full posting
and answers remote / hybrid / on-site / not stated. The job is dropped when
P(a workplace the alert doesn't allow) >= DROP_AT. Allowed: remote, plus
hybrid or on-site when the alert's workplace filter includes them. A posting
that says nothing is kept, like the German rule: only a stated fact drops a job.

Remote means the employee may work fully or almost fully remote, also when
that is one option the employee can choose ("at the office or remote") and
with occasional office or customer visits. Hybrid means regular office days,
or home office / mobile working that is only said to be possible (Alwin,
2026-12-08). The first question called "remote or at the office" hybrid and
dropped those jobs: of 14 Personio postings that allow fully remote work Jev
dropped 5, Gemini 10, Clef 13.

Measured 2026-12-08, send/drop against hand labels. The wording was tuned on
57 Personio jobs and then checked on 86 LinkedIn jobs it never saw (old
question -> this one):
  Jev    at 0.6:   Personio 50 -> 55, LinkedIn 79 -> 80
  Gemini at 0.55:  Personio 47 -> 55, LinkedIn 82 -> 82 (old question at its old 0.45)
  Clef   at 0.6:   Personio 45 -> 53, LinkedIn 79 -> 78 (one on-site job at 0.52; kept
                   anyway, Clef only judges when Jev and Gemini are both down)
Gemini's cut-off was picked on the Personio jobs (0.55 best) and held on the
LinkedIn ones; at 0.45 it would drop 3 more remote Personio jobs. Two wordings
that did better on the Personio jobs failed on the LinkedIn ones and were
dropped: a sentence in the instructions saying "a choice between remote and
office is remote" (Gemini 79, Jev 70 of 86: hybrid postings became remote)
and "the posting calls the arrangement hybrid" in the hybrid option (Gemini
78). The LinkedIn jobs hold only one remote posting, so they show that
hybrid and on-site jobs are still dropped, not that remote ones are kept.
"""
import json

DROP_AT = 0.6
DROP_AT_BY_MODEL = {"gemini": 0.55}

# Stored per job (the answer doesn't depend on the alert); bump on any change of meaning.
CHECK_KEY = "workplace2"

REMOTE = "remote"
HYBRID = "hybrid"
ONSITE = "onsite"
NOT_STATED = "not_stated"
_ALL = (REMOTE, HYBRID, ONSITE, NOT_STATED)

QUESTION = {
    "type": "choice",
    "instructions": ("Where does this job posting say the work is done? Judge only what the posting states "
                     "about the employee's place of work."),
    "criteria": {
        REMOTE: {"what": "Remote: the employee may work fully or almost fully remote, from home or from anywhere in a "
                         "country or region. This includes postings that offer remote work as one of the options the "
                         "employee can choose between, and remote work with only occasional visits to an office or "
                         "to customers."},
        HYBRID: {"what": "Hybrid: regular attendance at an office or site is expected and part of the time is remote, "
                         "such as fixed office days each week or a hybrid model. Also when home office or mobile "
                         "working is only mentioned as possible, without saying it can be all of the time."},
        ONSITE: {"what": "On site: the work is done at a named office, plant, lab, site or city, with no remote option stated."},
        NOT_STATED: {"what": "The posting does not say where the work is done."},
    },
}

# The alert's workplace filter names (bot.py WORKPLACE_TYPES) -> answers they allow.
_FILTER_ALLOWS = {"Hybrid": HYBRID, "On-site": ONSITE}


def allowed_for(alert):
    """The workplaces a job may have for this alert, or None when not checked
    (the alert's location isn't remote)."""
    if "remote" not in (alert.get("location") or "").lower():
        return None
    allowed = {REMOTE, NOT_STATED}
    try:
        chosen = json.loads(alert.get("filters") or "{}").get("workplace") or {}
    except (ValueError, AttributeError):
        chosen = {}
    allowed.update(_FILTER_ALLOWS[name] for name in chosen if name in _FILTER_ALLOWS)
    return frozenset(allowed)


def encode(answer, model="jev"):
    """Stored form: 'remote=0.01,hybrid=0.02,onsite=0.95,not_stated=0.02', plus ',by=clef' or ',by=gemini'."""
    probs = answer["probabilities"]
    values = {k: float(probs[k]) for k in _ALL}
    if any(not 0.0 <= v <= 1.0 for v in values.values()):
        raise ValueError(f"probabilities {values}")
    return ",".join(f"{k}={v:.4f}" for k, v in values.items()) + ("" if model == "jev" else f",by={model}")


def wrong_place(stored, allowed):
    """True when the posting most likely puts the work somewhere the alert doesn't want."""
    fields = dict(part.split("=") for part in stored.split(","))
    drop_at = DROP_AT_BY_MODEL.get(fields.pop("by", "jev"), DROP_AT)
    return sum(float(p) for k, p in fields.items() if k not in allowed) >= drop_at
