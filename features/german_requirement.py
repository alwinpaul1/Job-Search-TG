"""Does a job need German? One Jev question, asked about the full posting.

Phrase matching can't answer this: "Verhandlungssicheres Deutsch. Ein Plus:
SAP-Erfahrung" has "ein Plus" right after "Deutsch" yet German is required.
On 106 hand-labelled real ads (LinkedIn + Arbeitnow, 78 German-written,
2026-10-22) Jev matched every label; ad-language detection got 93 right and
phrase rules 99.

The question spells out "German and English" (required) against "German or
English" (optional) and that the ad's own language does not count. Without
that, Jev read "with an engineering leader in German or English" as required
and Gemini and Clef guessed "required" from ads written in German. One
question for all three models since 2026-12-08, measured on 80 Personio and
86 LinkedIn jobs labelled by hand (earlier question -> this one): Jev 78 -> 79
and 86 -> 86, Gemini 76 -> 79 and 86 with this one, Clef 77 -> 78 and 83 -> 86
(Clef 2, 2026-12-22: 79 and 84). The
wording was first written for Gemini on the LinkedIn jobs, so for Jev and
Clef both sets are unseen, for Gemini only the Personio one. The one Personio
job all three still "miss" lists "Deutschkenntnisse in Wort und Schrift"
under a "Nice to have" heading: optional is the right answer there and the
hand label (required) is the mistake.

A job counts as needing German only when the posting says so. An ad written
in German that never mentions language is NOT assumed to need it (owner's
call, 2026-10-23).

send_filters asks this together with the topic question (job_fit) in one Jev
request, and only once it has the full description.
"""

REQUIRED = "required"
OPTIONAL = "optional"
NOT_STATED = "not_stated"

# Stored answers are keyed by this; change it when the question's meaning changes.
CHECK_KEY = "german2"

QUESTION = {
    "type": "choice",
    "instructions": (
        "What does this job posting state about the German language skills the applicant needs? Judge only "
        "the applicant's own German skills. Ignore mentions of Germany, German customers, the German market, "
        "German offices, or language-course benefits. 'German and English' means both are needed, so German "
        "is required; 'German or English' means either one is enough, so German is optional. The language the "
        "posting is written in does not count: a posting that never mentions language skills is not_stated, "
        "even when written in German."
    ),
    "criteria": {
        REQUIRED: {"what": "German is asked for, on its own or together with other languages, and not marked optional."},
        OPTIONAL: {"what": "German is a plus, an advantage, nice to have, ideally, or one of several languages "
                           "the applicant can choose between."},
        NOT_STATED: {"what": "The posting never mentions the applicant's German skills."},
    },
}


def verdict(answer):
    """REQUIRED, OPTIONAL or NOT_STATED from Jev's answer to QUESTION."""
    return answer["choice"]


def needs_german(verdict):
    """Skip a job only when its posting states German is required. "German is a
    plus" and postings silent about language, in any language, are sent."""
    return verdict == REQUIRED
