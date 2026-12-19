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
assert terms("Hi, what's your specialty?") == {"hi", "specialty"}  # no stray "s" matching every "cell's"
assert app.CHAPTER_TITLE and not any(p.startswith("#") for p in PARAGRAPHS)  # title line is not a paragraph
# Off-topic: no paragraph matches, so the model is never called and the reply names the chapter.
assert asyncio.run(app.answer("qwzx vbnm")) == (app.OFF_TOPIC, [])
assert app.CHAPTER_TITLE in app.OFF_TOPIC and app.OFF_TOPIC.startswith(app.NOT_IN_CHAPTER)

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


# Sync: nothing is marked synced while AWS is unreachable; on reconnect rows go up in batches of 50.
async def sync_check():
    sent = []

    async def aws_down(records):
        raise ConnectionError("no internet")

    async def aws_up(records):
        sent.append(records)

    app.post_batch = aws_down
    try:
        await app.sync_once()
        raise AssertionError("sync should fail while offline")
    except ConnectionError:
        pass
    assert (await app.sync_status())["waiting"] == 2

    for i in range(60):
        app.save({"device": "Ravi", "question": f"q{i}", "answer": "a", "paragraphs": [], "asked_at": f"t{i}"})
    app.post_batch = aws_up
    await app.sync_once()
    assert [len(b) for b in sent] == [50, 12], [len(b) for b in sent]
    assert sent[0][0] == {"device": "Asha", "question": "one", "answer": "echo one",
                          "asked_at": sent[0][0]["asked_at"], "paragraphs": [1]}, sent[0][0]
    status = await app.sync_status()
    assert status["online"] and status["waiting"] == 0 and status["last_synced"], status
    assert status["model"] == app.MODEL_ID and status["chapter"] == app.CHAPTER_TITLE, status

    await app.sync_once()
    assert sent[-1] == []  # caught up: an empty batch just checks AWS is reachable


asyncio.run(queue_check())
asyncio.run(sync_check())
print("ok")
