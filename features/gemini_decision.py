import json
import logging
import os
import time

import requests

logger = logging.getLogger(__name__)

last_error = ""

MODEL = "gemini-decision-1"
_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"


def _key():
    return os.environ.get("GEMINI_API_KEY", "").strip()


def _fail(reason):
    global last_error
    last_error = reason


def _option(value):
    if not isinstance(value, dict):
        return str(value)
    text = value.get("what", "")
    if value.get("examples"):
        text += " Examples: " + "; ".join(value["examples"]) + "."
    if value.get("not_for"):
        text += " Not for: " + value["not_for"]
    return text.strip()


def _question(question):
    out = {"type": question["type"], "instructions": question["instructions"]}
    criteria = question.get("criteria")
    if criteria and question["type"] == "noul":
        out["criteria"] = {"true_description": _option(criteria["true"]),
                           "false_description": _option(criteria["false"])}
    elif criteria:
        out["criteria"] = {name: _option(value) for name, value in criteria.items()}
    return out


def _flat(state):
    flat = {}
    for key, value in state.items():
        if isinstance(value, list):
            flat.update({f"{key}[{i}]": item for i, item in enumerate(value)})
        else:
            flat[key] = value
    return flat


def request_body(state, questions):
    return {"model": MODEL, "input": json.dumps(_flat(state), ensure_ascii=False, indent=1),
            "questions": {name: _question(q) for name, q in questions.items()}}


def _wait(resp, attempt):
    try:
        return min(float(resp.headers.get("Retry-After", "")), 30.0)
    except ValueError:
        return 5.0 * 2 ** attempt


def ask(state, questions):
    key = _key()
    if not key:
        _fail("no API key set")
        return None
    body = request_body(state, questions)
    for attempt in range(3):
        try:
            resp = requests.post(_URL, json=body, timeout=60,
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
        except requests.RequestException as e:
            logger.warning(f"Gemini request failed: {e}")
            _fail("not reachable")
            return None
        if resp.status_code in (429, 500, 502, 503, 504):
            time.sleep(_wait(resp, attempt))
            continue
        if resp.status_code != 200:
            logger.warning(f"Gemini answered {resp.status_code}: {resp.text[:200]}")
            _fail("API key rejected" if resp.status_code in (401, 403) else f"HTTP {resp.status_code}")
            return None
        try:
            return resp.json()["answers"]
        except (ValueError, KeyError, TypeError) as e:
            logger.warning(f"Gemini reply unreadable: {e}")
            _fail("unreadable reply")
            return None
    logger.warning("Gemini busy three times in a row")
    _fail("busy")
    return None


if __name__ == "__main__":
    from dotenv import load_dotenv

    from features import german_requirement, job_fit, job_tasks, workplace

    load_dotenv()
    body = request_body({"lines": ["a", "b"], "job_title": "x"},
                        {"g": german_requirement.QUESTION, "d0": job_tasks.questions(1)["d0"]})
    assert '"lines[1]": "b"' in body["input"]
    assert body["questions"]["g"]["instructions"] == german_requirement.QUESTION["instructions"]
    assert set(body["questions"]["d0"]["criteria"]) == {"true_description", "false_description"}
    posting = ("Werkstudent Social Media (m/w/d)\nDeine Aufgaben: Du planst und erstellst Instagram- und TikTok-"
               "Posts.\nDein Profil: Studium, sehr gute Deutsch- und Englischkenntnisse.\nArbeitsort: Berlin, "
               "2 Tage pro Woche im Homeoffice.")
    reply = ask({"search_keywords": "Social Media", "job_title": "Werkstudent Social Media", "job_description": posting},
                {"q0": job_fit.QUESTION, "q1": german_requirement.QUESTION, "q2": workplace.QUESTION})
    assert reply is not None, f"Gemini unavailable: {last_error}"
    assert job_fit.top_answer(reply["q0"]) == "match", reply["q0"]
    assert german_requirement.verdict(reply["q1"]) == german_requirement.REQUIRED, reply["q1"]
    assert job_fit.top_answer(reply["q2"]) == workplace.HYBRID, reply["q2"]
    print("gemini_decision self-check OK")
