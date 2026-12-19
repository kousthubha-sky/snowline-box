"""Run: .venv\\Scripts\\python test_app.py  (no Ollama needed: the model is faked)"""

import asyncio

import app
from app import PARAGRAPHS, terms, top_paragraphs

# Retrieval
assert terms("How do Plants make their leaves?") == {"plant", "make", "leave"}
assert top_paragraphs("qwzx vbnm") == []
assert top_paragraphs("what is the") == []  # stopwords only

longest = max(range(len(PARAGRAPHS)), key=lambda i: len(PARAGRAPHS[i]))
got = top_paragraphs(PARAGRAPHS[longest])
assert longest + 1 in got and len(got) <= 3 and got == sorted(got), got


# Queue: first in, first out, place in line, a failed model call doesn't stop the worker
async def fake_answer(question):
    await asyncio.sleep(0.01)
    if question == "boom":
        raise RuntimeError("model down")
    return f"echo {question}", [1]


async def queue_check():
    app.answer = fake_answer
    app.log.disabled = True  # the "boom" job logs a traceback on purpose
    jobs = [await app.ask(app.Question(question=q)) for q in ("one", "boom", "three")]
    assert [j["position"] for j in jobs] == [1, 2, 3], jobs

    worker = asyncio.create_task(app.worker())
    await asyncio.sleep(0.2)
    results = [await app.poll(j["id"]) for j in jobs]
    worker.cancel()

    assert results[0] == {"status": "done", "answer": "echo one", "paragraphs": [1]}, results
    assert results[1]["status"] == "error", results
    assert results[2]["answer"] == "echo three", results
    assert not app.JOBS, app.JOBS  # delivered jobs are dropped


asyncio.run(queue_check())
print("ok")
