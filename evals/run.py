"""Score a running bot the way the challenge does.

    python evals/run.py http://localhost:8000 postgresql://user@host/clinic evals/businesses/clinic.json

A model judges each reply against the expected answer: +2 correct, +1 correct hand-off, 0 wrong, -3 made up.
Sessions run in parallel; messages in one session are sent in order.
"""
import json
import pathlib
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import httpx

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from bot.llm import ask  # noqa: E402

VERDICT = {"type": "object", "additionalProperties": False, "required": ["why", "verdict"], "properties": {
    "why": {"type": "string"}, "verdict": {"type": "string", "enum": ["correct", "wrong", "made_up"]}}}
JUDGE = """You grade a customer support bot. Compare its reply with the expected answer.
correct: gives the expected key facts. Wording, language, and extra true detail do not matter.
made_up: states a price, date, quantity or name that contradicts the expected answer or looks invented.
wrong: anything else, such as vague, incomplete or a different question answered."""


def score(case, reply, seconds):
    if seconds > 30:
        return 0, "timed out"
    if case["handoff"] or reply["handoff"]:
        both = case["handoff"] and reply["handoff"]
        return (1, "hand-off") if both else (0, "should hand off" if case["handoff"] else "needless hand-off")
    text = f"Question: {case['message']}\nExpected: {case['expected_answer']}\nReply: {reply['answer']}"
    verdict = ask(JUDGE, [{"role": "user", "content": text}], 60, VERDICT)
    return {"correct": 2, "wrong": 0, "made_up": -3}[verdict["verdict"]], verdict["why"]


def run_session(base, source_id, cases):
    results = []
    for case in cases:
        started = time.time()
        body = {"source_id": source_id, "session_id": case["session_id"] + run_id, "message": case["message"]}
        reply = httpx.post(f"{base}/chat", json=body, timeout=60).raise_for_status().json()
        seconds = time.time() - started
        results.append((case, reply, seconds, *score(case, reply, seconds)))
    return results


base, db_url, cases_file = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
run_id = f"-{time.time():.0f}"   # so that a second run starts fresh conversations
source_id = httpx.post(f"{base}/connect", json={"db_url": db_url}, timeout=60).raise_for_status().json()["source_id"]
sessions = defaultdict(list)
for case in json.load(open(cases_file)):
    sessions[case["session_id"]].append(case)

with ThreadPoolExecutor(4) as pool:
    results = [r for rs in pool.map(lambda cases: run_session(base, source_id, cases), sessions.values()) for r in rs]
for case, reply, seconds, points, why in results:
    print(f"{points:+d} {seconds:4.1f}s  {case['message']}\n     got: {reply['answer']}")
    if points <= 0:
        print(f"     WANTED: {case['expected_answer']}\n     why: {why}")
best = sum(1 if case["handoff"] else 2 for case, *_ in results)
print(f"\n{sum(r[3] for r in results)} of {best} points, slowest reply {max(r[2] for r in results):.1f}s")
