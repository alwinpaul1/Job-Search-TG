CHECK_PREFIX = "position1:"
DROP_AT = {"jev": 0.5, "gemini": 0.5, "clef": 0.5}
NAMED_AT = 0.8
FITS = "fits"
DIFFERENT = "different"

QUESTION = {
    "type": "choice",
    "instructions": "A job seeker set up a job alert with the search keywords in `search_keywords`. Judge only the kind "
                    "and level of the position, not the subject: is the job in `job_title` and `job_description` the "
                    "kind and level the keywords ask for? Read both the title and the description, above all the years "
                    "of experience and the responsibility the description asks for.",
    "criteria": {
        FITS: {
            "what": "The keywords name no kind of position, or the job is the kind they name or a close equivalent, or "
                    "one of several kinds they list.",
            "examples": [
                "keywords 'Accountant': any accounting job, whatever its level or contract",
                "keywords 'Working Student Logistics': a working student job, an internship or a thesis",
                "keywords 'PhD Biology': a doctoral position, or a research associate post that allows a doctorate",
                "keywords 'Junior Buyer': a job for beginners, one that asks for up to about two years of experience, or "
                "one that states no level and no years of experience",
                "keywords 'Senior Buyer': a job that asks for long experience",
            ],
        },
        DIFFERENT: {
            "what": "The keywords name a kind of position and the job is clearly another kind.",
            "examples": [
                "keywords 'Working Student Logistics': a regular job for trained or graduated staff",
                "keywords 'PhD Biology': a technician or engineer job in a company",
                "keywords 'Junior Buyer': a senior, lead or head role, or a job that asks for three or more years or "
                "for extensive experience, even when its title names no level",
                "keywords 'Senior Buyer': a job for beginners or students",
            ],
        },
    },
}


NAMED_QUESTION = {
    "type": "noul",
    "instructions": "Do the search keywords in `search_keywords` limit the search to people at a certain career stage: "
                    "students, interns, thesis writers, doctoral candidates, trainees, beginners or seniors? Judge only "
                    "the keywords.",
    "criteria": {
        "true": "They name such a stage, for example 'Working Student Logistics', 'Praktikum Einkauf', 'PhD Biology' or "
                "'Junior Buyer' or 'Senior Buyer'.",
        "false": "They only name a subject, an occupation or a job title, for example 'Accountant', 'Purchasing manager' "
                 "or 'Logistics'.",
    },
}


CLEF_QUESTION = {
    "type": "noul",
    "instructions": "Is this job the kind and level of position named in `search_keywords`? Judge by the title, the years "
                    "of experience and the responsibility in the description, not by the subject.",
}

_stages = {}


def check_key(keywords):
    return CHECK_PREFIX + " ".join((keywords or "").lower().split())


def encode(answer, model, clef_answer=None):
    probability = float(answer["probabilities"][DIFFERENT])
    if model == "clef":
        probability = (probability + 1 - float(clef_answer["noul"])) / 2
    if not 0.0 <= probability <= 1.0:
        raise ValueError(f"probability {probability}")
    return f"{probability:.4f} {model}"


def names_stage(ask, keywords):
    key = " ".join((keywords or "").lower().split())
    if key not in _stages:
        reply = ask({"search_keywords": keywords}, {"q": NAMED_QUESTION})
        if reply is None:
            return None
        _stages[key] = float(reply["q"]["noul"])
    return _stages[key] >= NAMED_AT


def wrong_position(stored):
    probability, model = stored.split()
    return float(probability) >= DROP_AT[model]
