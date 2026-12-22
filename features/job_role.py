from features import job_tasks

CHECK_PREFIX = "role1:"
SAME_AT = {"jev": 0.7, "gemini": 0.85}
SAME = "same_role"

QUESTION = {'type': 'choice',
 'instructions': 'A job seeker wants only jobs whose role is exactly the one named in `role`. Read `job_title` '
                 'and the whole `job_description` and decide which role the person hired will actually have. '
                 "Judge by the main work described, not by the title alone, not by the employer's product, and "
                 'not by tools the person merely uses. Ignore seniority, contract type and language.',
 'criteria': {'same_role': {'what': 'The role is the named one, or another common name for the same role: most of '
                                    'the described work is what someone with that job title does.',
                            'examples': ["role 'Frontend Developer': a 'UI Engineer' or 'React Developer' who "
                                         'builds web interfaces',
                                         "role 'Civil Engineer': a 'Structural Engineer' who designs bridges"]},
              'other_role': {'what': 'The role is a different occupation, even if it is a neighbouring one, '
                                     'belongs to the same team, uses the same technology, or does some of the '
                                     "named role's work as one part of a wider job.",
                             'examples': ["role 'Frontend Developer': a full-stack, backend or product engineer, "
                                          'a UX designer, a web analyst',
                                          "role 'Civil Engineer': a site manager, a surveyor, a sales engineer "
                                          'for building materials']}}}


def check_key(keywords):
    return CHECK_PREFIX + " ".join((keywords or "").lower().split())


def judge(ask, keywords, title, description, model):
    reply = ask({"role": job_tasks.keyword_subject(keywords), "job_title": title, "job_description": description},
                {"q0": QUESTION})
    if reply is None:
        return None
    probability = float(reply["q0"]["probabilities"][SAME])
    if not 0.0 <= probability <= 1.0:
        raise ValueError(f"probability {probability}")
    return f"{probability:.4f} {model}"


def other_role(stored):
    probability, model = stored.split()
    return float(probability) <= SAME_AT[model]
