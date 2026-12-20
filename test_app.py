"""Run: .venv\\Scripts\\python test_app.py  (no Ollama or AWS needed: the model and AWS are faked)"""

import asyncio
import json
import logging
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ["SNOWLINE_DB"] = str(TMP / "test.db")  # before importing app

import app
from app import parse_chapter, terms, top_paragraphs

CH = app.CHAPTER  # content/chapter.txt
PARAGRAPHS = CH.paragraphs

# Retrieval
assert terms("How do Plants make their leaves?") == {"plant", "make", "leave"}
assert top_paragraphs("qwzx vbnm", CH) == []
assert top_paragraphs("what is the", CH) == []  # stopwords only
assert terms("Hi, what's your specialty?") == {"hi", "specialty"}  # no stray "s" matching every "cell's"
assert terms("whats the topic") == {"topic"}  # "whats" doesn't fold into the stopword "what"
assert CH.title and not any(p.startswith("#") for p in PARAGRAPHS)  # title line is not a paragraph

longest = max(range(len(PARAGRAPHS)), key=lambda i: len(PARAGRAPHS[i]))
got = top_paragraphs(PARAGRAPHS[longest], CH)
assert longest + 1 in got and len(got) <= 3 and got == sorted(got), got


# Answers: from the chapter, with its paragraphs, when it covers the question; otherwise a general answer.
CALLS, REPLIES = [], []  # (system prompt, prompt) of each model call; what the fake model says next


async def fake_model(system_prompt, prompt):
    CALLS.append((system_prompt, prompt))
    return REPLIES.pop(0)


app.ask_model = fake_model
REPLIES[:] = ["Today's chapter is about how plants make food."]  # nothing matches: one general call
assert asyncio.run(app.answer("whats the topic", CH)) == ("Today's chapter is about how plants make food.", [])
assert len(CALLS) == 1 and CALLS[0][1] == "whats the topic", CALLS
assert CH.title in CALLS[0][0] and app.first_sentence(PARAGRAPHS[2])[:120] in CALLS[0][0]  # a class question

CALLS.clear()
REPLIES[:] = ["India won it."]  # any other subject: the title only, so the model doesn't steer back to the chapter
assert asyncio.run(app.answer("qwzx vbnm", CH)) == ("India won it.", [])
assert CH.title in CALLS[0][0] and app.first_sentence(PARAGRAPHS[2])[:120] not in CALLS[0][0], CALLS

CALLS.clear()
REPLIES[:] = ["Stomata are tiny pores in a leaf."]  # covered: answered from the chapter, with its paragraphs
text, used = asyncio.run(app.answer("What are stomata?", CH))
assert text == "Stomata are tiny pores in a leaf." and used and len(CALLS) == 1, (text, used, CALLS)
assert CALLS[0][0] == app.CHAPTER_PROMPT and f"[Paragraph {used[0]}]" in CALLS[0][1]

CALLS.clear()
REPLIES[:] = [app.NOT_IN_CHAPTER, "Jan Ingenhousz showed that plants need light."]  # matched, but not covered
got = asyncio.run(app.answer("Who discovered photosynthesis?", CH))
assert got == ("Jan Ingenhousz showed that plants need light.", []), got
assert [system == app.CHAPTER_PROMPT for system, _ in CALLS] == [True, False], CALLS

REPLIES[:] = [""]
try:
    asyncio.run(app.answer("qwzx vbnm", CH))
    raise AssertionError("an empty answer was accepted")
except RuntimeError:
    pass

# Chapter format, for content/chapter.txt and for downloads: Windows line endings and a byte order mark are fine.
windows = "\ufeff# Leaves\r\n\r\nOne.\r\n\r\n\r\nTwo.\r\n"
assert parse_chapter(windows) == ("Leaves", ["One.", "Two."], [{"one"}, {"two"}])
for bad in ("", "Leaves\n\nOne.", "#Leaves\n\nOne.", "# \n\nOne.", "# Leaves\n\n  \n", f"# {'x' * 101}\n\nOne."):
    try:
        parse_chapter(bad)
        raise AssertionError(f"accepted {bad!r}")
    except ValueError:
        pass


# Queue: first in, first out, place in line, a failed model call doesn't stop the worker.
# Outbox: every answered question is stored with synced = 0 and its chapter; failed ones are not.
async def fake_answer(question, chapter):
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
    assert rows[0]["device"] == "Asha" and rows[0]["synced"] == 0 and rows[0]["chapter"] == CH.title, rows[0]
    assert json.loads(rows[0]["paragraphs"]) == [1] and rows[0]["asked_at"].endswith("+00:00"), rows[0]
    recent = await app.recent()
    assert [r["question"] for r in recent] == ["three", "one"] and recent[0]["paragraphs"] == [1]  # newest first


# Sync: nothing is marked synced while AWS is unreachable; on reconnect rows go up in batches of 50.
async def aws_down(records):
    raise ConnectionError("no internet")


async def sync_check():
    sent = []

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
        app.save({"device": "Ravi", "question": f"q{i}", "answer": "a", "paragraphs": [], "asked_at": f"t{i}",
                  "chapter": CH})
    app.post_batch = aws_up
    await app.sync_once()
    assert [len(b) for b in sent] == [50, 12], [len(b) for b in sent]
    assert sent[0][0] == {"device": "Asha", "question": "one", "answer": "echo one", "chapter": CH.title,
                          "asked_at": sent[0][0]["asked_at"], "paragraphs": [1]}, sent[0][0]
    status = await app.sync_status()
    assert status["online"] and status["waiting"] == 0 and status["last_synced"], status
    assert status["model"] == app.MODEL_ID and status["chapter"] == CH.title, status

    await app.sync_once()
    assert sent[-1] == []  # caught up: an empty batch just checks AWS is reachable


# Chapter download: a fake GET /chapter that answers like the Lambda, from what a teacher saved.
SAVED, ASKED_WITH = {}, []  # SAVED: {"text", "etag"}; ASKED_WITH: the If-None-Match of each download


async def fake_fetch(etag):
    ASKED_WITH.append(etag)
    if not SAVED:
        return 404, None, '{"detail": "No chapter uploaded yet"}'
    if etag == SAVED["etag"]:
        return 304, etag, ""
    return 200, SAVED["etag"], SAVED["text"]


def capture_warnings():
    warnings = []
    grab = logging.Handler(logging.WARNING)
    grab.emit = lambda record: warnings.append(record.getMessage())
    app.log.disabled = False
    app.log.addHandler(grab)
    return warnings, grab


async def titled_answer(question, chapter):
    return f"{chapter.title}: {question}", [1]


VOLCANOES = "# Volcanoes\n\nMagma rises through cracks in the crust.\n\nLava is magma that reaches the surface.\n"


async def chapter_check():
    app.CHAPTER_FILE = TMP / "chapter.txt"  # leave content/chapter.txt alone
    app.fetch_chapter, app.answer = fake_fetch, titled_answer
    warnings, grab = capture_warnings()

    await app.pull_chapter()  # no teacher upload yet: the laptop's chapter stays
    assert app.CHAPTER is CH and not app.CHAPTER_FILE.exists()
    assert await app.chapter() == {"title": CH.title, "paragraphs": PARAGRAPHS}  # what the phone page lists

    early = await app.ask(app.Question(question="What is chlorophyll?", device="Asha"))
    SAVED.update(text=VOLCANOES, etag='"v1"')
    await app.pull_chapter()
    late = await app.ask(app.Question(question="What is lava?", device="Ravi"))
    assert app.CHAPTER.title == "Volcanoes" and len(app.CHAPTER.paragraphs) == 2, app.CHAPTER
    assert app.CHAPTER_FILE.read_text(encoding="utf-8") == VOLCANOES and app.CHAPTER_ETAG == '"v1"'
    assert list(TMP.glob("chapter.*")) == [app.CHAPTER_FILE]  # no temp file left behind
    assert (await app.sync_status())["chapter"] == "Volcanoes" and (await app.chapter())["title"] == "Volcanoes"

    # The question asked before the swap is answered on the chapter it was asked about.
    worker = asyncio.create_task(app.worker())
    await asyncio.sleep(0.05)
    worker.cancel()
    assert (await app.poll(early["id"]))["answer"] == f"{CH.title}: What is chlorophyll?"
    assert (await app.poll(late["id"]))["answer"] == "Volcanoes: What is lava?"
    rows = app.db().execute("SELECT question, chapter FROM outbox ORDER BY id DESC LIMIT 2").fetchall()
    assert [tuple(r) for r in rows] == [("What is lava?", "Volcanoes"), ("What is chlorophyll?", CH.title)]

    await app.pull_chapter()  # unchanged: AWS answers 304
    assert ASKED_WITH[-1] == '"v1"' and app.CHAPTER.title == "Volcanoes"

    # A malformed download keeps the current chapter and is logged once, not every minute.
    SAVED.update(text="No title line\n\nJust a paragraph.", etag='"v2"')
    await app.pull_chapter()
    await app.pull_chapter()
    assert app.CHAPTER.title == "Volcanoes" and app.CHAPTER_FILE.read_text(encoding="utf-8") == VOLCANOES
    assert len(warnings) == 1 and "Volcanoes" in warnings[0], warnings
    assert ASKED_WITH[-1] == '"v2"'  # the second try got a 304

    app.log.removeHandler(grab)
    app.log.disabled = True


# The running box picks up a teacher's chapter on its next online sync, and doesn't try while offline.
async def loop_check():
    async def aws_up(records):
        pass

    SAVED.update(text="# Earthquakes\n\nPlates slip along faults.\n", etag='"v3"')
    app.SYNC_EVERY, tries = 0.01, len(ASKED_WITH)
    app.post_batch = aws_down
    loop = asyncio.create_task(app.sync_loop())
    await asyncio.sleep(0.05)
    assert len(ASKED_WITH) == tries and app.CHAPTER.title == "Volcanoes"
    app.post_batch = aws_up
    await asyncio.sleep(0.05)
    loop.cancel()
    assert app.CHAPTER.title == "Earthquakes" and (await app.sync_status())["online"]

    # A chapter that can't be saved (here, into a missing folder) is logged once and doesn't make the box
    # look offline: the questions still sync.
    app.CHAPTER_FILE = TMP / "no-such-folder" / "chapter.txt"
    SAVED.update(text="# Tides\n\nThe moon pulls the sea.\n", etag='"v4"')
    warnings, grab = capture_warnings()
    loop = asyncio.create_task(app.sync_loop())
    await asyncio.sleep(0.05)  # a few rounds
    loop.cancel()
    app.log.removeHandler(grab)
    app.log.disabled = True
    assert app.CHAPTER.title == "Earthquakes" and (await app.sync_status())["online"], app.SYNC
    assert len(warnings) == 1 and "FileNotFoundError" in warnings[0], warnings


# An outbox from before chapter uploads gets the column, and its old rows sync with no chapter.
def migration_check():
    old = str(TMP / "old.db")
    with closing(sqlite3.connect(old)) as con, con:
        con.execute(
            "CREATE TABLE outbox (id INTEGER PRIMARY KEY, device TEXT NOT NULL, question TEXT NOT NULL, "
            "answer TEXT NOT NULL, paragraphs TEXT NOT NULL, asked_at TEXT NOT NULL, synced INTEGER NOT NULL DEFAULT 0)"
        )
        con.execute(
            "INSERT INTO outbox (device, question, answer, paragraphs, asked_at) VALUES ('A', 'q', 'a', '[]', 't')"
        )
    app.DB_PATH, new = old, app.DB_PATH
    app.init_db()
    app.init_db()  # a second start must not add the column again
    rows = [dict(r) for r in app.db().execute("SELECT question, chapter FROM outbox")]
    app.DB_PATH = new
    assert rows == [{"question": "q", "chapter": ""}], rows


asyncio.run(queue_check())
asyncio.run(sync_check())
asyncio.run(chapter_check())
asyncio.run(loop_check())
migration_check()
print("ok")
