"""Run: .venv\\Scripts\\python test_app.py  (no Ollama needed: the model is faked)"""

import asyncio
import json
import os
import tempfile

os.environ["SNOWLINE_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")  # before importing app

import app
from app import PARAGRAPHS, terms, top_paragraphs

# Retrieval
assert terms("How do Plants make their leaves?") == {"plant", "make", "leave"}
assert top_paragraphs("qwzx vbnm") == []
assert top_paragraphs("what is the") == []  # stopwords only

longest = max(range(len(PARAGRAPHS)), key=lambda i: len(PARAGRAPHS[i]))
got = top_paragraphs(PARAGRAPHS[longest])
assert longest + 1 in got and len(got) <= 3 and got == sorted(got), got


# Queue: first in, first out, place in line, a failed model call doesn't stop the worker.
# Outbox: every answered question is stored with synced = 0; failed ones are not.
async def fake_answer(question):
    await asyncio.sleep(0.01)
    if question == "boom":
        raise RuntimeError("model down")
    return f"echo {question}", [1]


async def queue_check():
    app.answer = fake_answer
    app.log.disabled = True  # the "boom" job logs a traceback on purpose
    app.init_db()
    jobs = [await app.ask(app.Question(question=q, device=" Asha ")) for q in ("one", "boom", "three")]
    assert [j["position"] for j in jobs] == [1, 2, 3], jobs

    worker = asyncio.create_task(app.worker())
    await asyncio.sleep(0.2)
    results = [await app.poll(j["id"]) for j in jobs]
    worker.cancel()

    assert results[0] == {"status": "done", "answer": "echo one", "paragraphs": [1]}, results
    assert results[1]["status"] == "error", results
    assert results[2]["answer"] == "echo three", results
    assert not app.JOBS, app.JOBS  # delivered jobs are dropped

    rows = [dict(r) for r in app.db().execute("SELECT * FROM outbox ORDER BY id")]
    assert [r["question"] for r in rows] == ["one", "three"], rows
    assert rows[0]["device"] == "Asha" and rows[0]["synced"] == 0, rows[0]
    assert json.loads(rows[0]["paragraphs"]) == [1] and rows[0]["asked_at"].endswith("+00:00"), rows[0]
    assert [r["question"] for r in await app.recent()] == ["three", "one"]  # newest first


asyncio.run(queue_check())
print("ok")
