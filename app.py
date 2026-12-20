"""Snowline Box: an offline chapter tutor served to phones over the laptop's Wi-Fi."""

import asyncio
import itertools
import json
import logging
import os
import re
import socket
import sqlite3
import uuid
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, NamedTuple

import httpx
import ollama
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, StringConstraints
from strands import Agent
from strands.models.ollama import OllamaModel

ROOT = Path(__file__).parent
MODEL_ID = os.getenv("SNOWLINE_MODEL", "llama3.2:3b")
# Not OLLAMA_HOST: Ollama itself reads that name, often as a bind address with no scheme.
OLLAMA_URL = os.getenv("SNOWLINE_OLLAMA_HOST", "http://localhost:11434")
DB_PATH = os.getenv("SNOWLINE_DB", str(ROOT / "snowline.db"))
# Both come from `sam deploy` (see README). Without them the box just stays offline.
SYNC_URL = os.getenv("SNOWLINE_SYNC_URL", "").rstrip("/")
SYNC_SECRET = os.getenv("SNOWLINE_SYNC_SECRET", "")
SYNC_EVERY = 60  # seconds
SYNC_BATCH = 50
NOT_IN_CHAPTER = "That's not in this chapter."
CHAPTER_PROMPT = (
    "You are a friendly tutor for high school students. "
    "Answer in 2 to 4 short, clear sentences, using only the chapter text you are given. "
    "Do not use anything you know from outside that text, and don't mention paragraph numbers: the page shows them. "
    f"If the answer is not in the text, reply exactly: {NOT_IN_CHAPTER}"
)
STOPWORDS = set(
    "a about an and are as at be by can could did do does for from had has have how i if in into "
    "is it its me my of on or our should so tell than that the their them then there these they "
    "this to was we were what when where which who whom why will with would you your".split()
)
log = logging.getLogger("uvicorn.error")


def terms(text: str) -> set[str]:
    found = set()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        # ponytail: crude plural folding, swap in a real stemmer if students' wording misses paragraphs
        folded = w[:-1] if len(w) > 3 and w.endswith("s") else w
        # Single letters go: the "s" of "what's" used to match every "cell's" in the chapter.
        # Both forms are checked, so "whats" doesn't turn into "what" and match everywhere.
        if len(w) > 1 and w not in STOPWORDS and folded not in STOPWORDS:
            found.add(folded)
    return found


class Chapter(NamedTuple):
    title: str
    paragraphs: list[str]
    paragraph_terms: list[set[str]]


MAX_TITLE = 100  # the Lambda rejects outbox rows with a longer chapter title


def parse_chapter(text: str) -> Chapter:
    """A "# <title>" line, then paragraphs separated by blank lines. Raises ValueError for anything else.

    infra/function/handler.py checks teachers' uploads against the same format.
    """
    heading, _, body = text.lstrip("\ufeff").partition("\n")
    title = heading[2:].strip() if heading.startswith("# ") else ""
    if not 0 < len(title) <= MAX_TITLE:
        raise ValueError(f"the first line must be '# <chapter title>', up to {MAX_TITLE} characters")
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if not paragraphs:
        raise ValueError("there are no paragraphs after the title line")
    return Chapter(title, paragraphs, [terms(p) for p in paragraphs])


CHAPTER_FILE = ROOT / "content" / "chapter.txt"
try:
    # pull_chapter() replaces it whole when a teacher uploads a new one; each job keeps the one it was asked on.
    CHAPTER = parse_chapter(CHAPTER_FILE.read_text(encoding="utf-8"))
except ValueError as e:
    raise SystemExit(f"content/chapter.txt: {e}")


def top_paragraphs(question: str, chapter: Chapter, k: int = 3) -> list[int]:
    """1-based numbers of the k paragraphs sharing the most words with the question, in chapter order."""
    # ponytail: raw overlap count, weight words by rarity (IDF) if common words drown out the right paragraph
    q = terms(question)
    scored = [(len(q & t), n) for n, t in enumerate(chapter.paragraph_terms, 1)]
    best = sorted((s for s in scored if s[0]), key=lambda s: (-s[0], s[1]))[:k]
    return sorted(n for _, n in best)


# think=False: reasoning models (e.g. qwen3.5) otherwise spend the whole max_tokens budget thinking and never answer.
MODEL = OllamaModel(
    OLLAMA_URL, model_id=MODEL_ID, temperature=0.2, max_tokens=200, keep_alive="30m", additional_args={"think": False}
)


def first_sentence(paragraph: str) -> str:
    return re.split(r"(?<=[.!?])\s+", paragraph, maxsplit=1)[0]


# Questions about the class itself, like "what can I ask?". Only these get the chapter's outline: with it, a small
# model steers every other general question back to the chapter instead of answering it.
# ponytail: a keyword check misses rephrasings; the phone page lists the chapter's paragraphs anyway
CLASS_WORDS = terms("topic chapter lesson class today ask learn study")


def general_prompt(chapter: Chapter, question: str) -> str:
    """For questions the chapter doesn't cover: answered from what the model knows, on any subject."""
    prompt = (
        "You are a friendly tutor for high school students. "
        "Answer every question, on any subject, in 2 to 4 short, clear sentences from what you know. "
        "Only if a question isn't suitable for school, kindly say you can't help with that. "
        f'If the student asks about today\'s class, its chapter is "{chapter.title}".'
    )
    if terms(question) & CLASS_WORDS:
        outline = "\n".join(f"- {first_sentence(p)[:120]}" for p in chapter.paragraphs)
        prompt += (
            f" Its paragraphs start like this:\n{outline}\n"
            "If the student asks what the chapter is about or what they can ask, name a few of its topics."
        )
    return prompt


async def ask_model(system_prompt: str, prompt: str) -> str:
    # A fresh agent per question, so one student's chat never leaks into the next.
    agent = Agent(model=MODEL, system_prompt=system_prompt, callback_handler=None)
    return str(await agent.invoke_async(prompt)).strip()


async def answer(question: str, chapter: Chapter) -> tuple[str, list[int]]:
    """The answer and the paragraphs it came from. No paragraphs means a general answer, not from the chapter."""
    used = top_paragraphs(question, chapter)
    if used:
        context = "\n\n".join(f"[Paragraph {n}] {chapter.paragraphs[n - 1]}" for n in used)
        text = await ask_model(CHAPTER_PROMPT, f"Chapter text:\n{context}\n\nQuestion: {question}")
        if text and "not in this chapter" not in text.lower():
            return text, used
    # The chapter doesn't cover it, so a second call answers in general; the phone page labels it as such.
    text = await ask_model(general_prompt(chapter, question), question)
    if not text:
        raise RuntimeError("The model gave an empty answer")
    return text, []


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with closing(db()) as con, con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY,
                device TEXT NOT NULL,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                paragraphs TEXT NOT NULL,          -- JSON list of paragraph numbers
                asked_at TEXT NOT NULL,            -- UTC, ISO 8601
                synced INTEGER NOT NULL DEFAULT 0, -- set to 1 once AWS has it
                chapter TEXT NOT NULL DEFAULT ''   -- title of the chapter it was asked on
            )"""
        )
        # snowline.db files from before chapter uploads lack the column; their rows sync with no chapter.
        if "chapter" not in {c["name"] for c in con.execute("PRAGMA table_info(outbox)")}:
            con.execute("ALTER TABLE outbox ADD COLUMN chapter TEXT NOT NULL DEFAULT ''")


def save(job: dict):
    with closing(db()) as con, con:
        con.execute(
            "INSERT INTO outbox (device, question, answer, paragraphs, asked_at, chapter) VALUES (?, ?, ?, ?, ?, ?)",
            (job["device"], job["question"], job["answer"], json.dumps(job["paragraphs"]), job["asked_at"],
             job["chapter"].title),
        )


# One worker drains the queue, so the laptop runs one model call at a time.
QUEUE: asyncio.Queue[str] = asyncio.Queue()
JOBS: dict[str, dict] = {}
SEQ = itertools.count(1)
started = 0  # seq of the job the worker picked up last; a queued job's place in line is seq - started


async def worker():
    global started
    while True:
        job = JOBS[await QUEUE.get()]
        started = job["seq"]
        job["status"] = "thinking"
        try:
            job["answer"], job["paragraphs"] = await answer(job["question"], job["chapter"])
            save(job)
            job["status"] = "done"
        except Exception:
            log.exception("Answering or saving failed")
            job["status"] = "error"


def view(job: dict) -> dict:
    status = job["status"]
    if status == "queued":
        return {"status": status, "position": job["seq"] - started}
    if status == "done":
        return {"status": status, "answer": job["answer"], "paragraphs": job["paragraphs"]}
    if status == "error":
        return {"status": status, "detail": "The tutor isn't answering right now. Ask the teacher to check Ollama."}
    return {"status": status}


SYNC = {"online": False, "last_synced": None, "error": None}


async def post_batch(records: list[dict]):
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(f"{SYNC_URL}/sync", json={"records": records}, headers={"x-snowline-key": SYNC_SECRET})
        r.raise_for_status()


async def sync_once():
    """Push unsynced outbox rows to AWS in batches until caught up. Raises if AWS can't be reached."""
    while True:
        with closing(db()) as con:
            rows = con.execute(
                "SELECT id, device, question, answer, paragraphs, asked_at, chapter FROM outbox "
                "WHERE synced = 0 ORDER BY id LIMIT ?",
                (SYNC_BATCH,),
            ).fetchall()
        # An empty batch still goes out: it tells us whether AWS is reachable.
        records = [
            {k: r[k] for k in ("device", "question", "answer", "asked_at", "chapter")}
            | {"paragraphs": json.loads(r["paragraphs"])}
            for r in rows
        ]
        await post_batch(records)
        with closing(db()) as con, con:
            con.executemany("UPDATE outbox SET synced = 1 WHERE id = ?", [(r["id"],) for r in rows])
        if SYNC["error"]:
            log.info("Sync to AWS is working again")
        SYNC.update(online=True, error=None, last_synced=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if len(rows) < SYNC_BATCH:
            return


CHAPTER_ETAG = None  # of the last chapter download, good or bad; sent back so AWS answers 304 until it changes


async def fetch_chapter(etag: str | None) -> tuple[int, str | None, str]:
    """Status, ETag and text of GET /chapter: 304 while etag is current, 404 until a teacher uploads one."""
    headers = {"x-snowline-key": SYNC_SECRET} | ({"if-none-match": etag} if etag else {})
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(f"{SYNC_URL}/chapter", headers=headers)
    if r.status_code not in (200, 304, 404):
        r.raise_for_status()
    return r.status_code, r.headers.get("etag"), r.text


async def pull_chapter():
    """Swap in the teacher's chapter from AWS if it changed, without a restart."""
    global CHAPTER, CHAPTER_ETAG
    status, etag, text = await fetch_chapter(CHAPTER_ETAG)
    if status != 200:
        return
    try:
        new = parse_chapter(text)
    except ValueError as e:
        CHAPTER_ETAG = etag  # so AWS answers 304 and this logs once, until the teacher saves again
        log.warning('Kept the chapter "%s": the one from AWS is malformed, %s', CHAPTER.title, e)
        return
    if new != CHAPTER:  # equal after a restart, when the laptop already has it
        tmp = CHAPTER_FILE.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, CHAPTER_FILE)  # atomic: a crash leaves the old file or the new one, never half
        CHAPTER = new  # questions already queued still hold the old one
        log.info('New chapter from AWS: "%s" (%s paragraphs)', new.title, len(new.paragraphs))
    CHAPTER_ETAG = etag


async def sync_loop():
    pull_error = None
    while True:
        try:
            await sync_once()
        except Exception as e:
            reason = f"{type(e).__name__}: {e}"
            if reason != SYNC["error"]:  # once per new problem, not every minute
                log.warning("Sync to AWS failed, will retry every %ss. %s", SYNC_EVERY, reason)
            SYNC.update(online=False, error=reason)
        else:
            # Logged on its own: a chapter problem, such as a full disk, doesn't make the box look offline.
            try:
                await pull_chapter()
                pull_error = None
            except Exception as e:
                if f"{type(e).__name__}: {e}" != pull_error:
                    pull_error = f"{type(e).__name__}: {e}"
                    log.warning("Couldn't update the chapter, will retry every %ss. %s", SYNC_EVERY, pull_error)
        await asyncio.sleep(SYNC_EVERY)


@asynccontextmanager
async def lifespan(_):
    init_db()
    tasks = [asyncio.create_task(worker())]
    if SYNC_URL and SYNC_SECRET:
        tasks.append(asyncio.create_task(sync_loop()))
    else:
        log.info("AWS sync is off: set SNOWLINE_SYNC_URL and SNOWLINE_SYNC_SECRET to turn it on")
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title="Snowline Box", lifespan=lifespan)


class Question(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    device: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]  # kid's nickname


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.post("/ask")
async def ask(body: Question):
    job_id = uuid.uuid4().hex
    JOBS[job_id] = {
        "seq": next(SEQ),
        "status": "queued",
        "question": body.question,
        "device": body.device,
        "asked_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "chapter": CHAPTER,  # answered on this one even if a new chapter arrives while it waits
    }
    QUEUE.put_nowait(job_id)
    return {"id": job_id, **view(JOBS[job_id])}


@app.get("/ask/{job_id}")
async def poll(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, "That question got lost. Please ask again.")
    if job["status"] in ("done", "error"):
        # ponytail: a job whose phone never comes back stays in memory until restart; fine for one classroom
        del JOBS[job_id]
    return view(job)


@app.get("/recent")
async def recent():
    with closing(db()) as con:
        rows = con.execute(
            "SELECT device, question, answer, paragraphs, asked_at FROM outbox ORDER BY id DESC LIMIT 10"
        ).fetchall()
    return [dict(r) | {"paragraphs": json.loads(r["paragraphs"])} for r in rows]


@app.get("/chapter")
async def chapter():
    """Today's chapter for the phone page, so students can see what it covers and read a cited paragraph."""
    return {"title": CHAPTER.title, "paragraphs": CHAPTER.paragraphs}


@app.get("/status")
async def sync_status():
    with closing(db()) as con:
        waiting = con.execute("SELECT COUNT(*) FROM outbox WHERE synced = 0").fetchone()[0]
    return {
        "online": SYNC["online"], "last_synced": SYNC["last_synced"], "waiting": waiting,
        "model": MODEL_ID, "chapter": CHAPTER.title,
    }


@app.get("/health")
async def health():
    try:
        listed = await ollama.AsyncClient(host=OLLAMA_URL).list()
    except Exception as e:
        raise HTTPException(503, f"Ollama is not reachable at {OLLAMA_URL}") from e
    pulled = any(m.model in (MODEL_ID, f"{MODEL_ID}:latest") for m in listed.models)
    return {"ollama": "reachable", "model": MODEL_ID, "model_pulled": pulled, "paragraphs": len(CHAPTER.paragraphs)}


def lan_ips() -> list[str]:
    found = {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    return sorted(ip for ip in found if not ip.startswith("127."))


if __name__ == "__main__":
    import uvicorn

    print(f'Snowline Box: {MODEL_ID} at {OLLAMA_URL}, chapter "{CHAPTER.title}" ({len(CHAPTER.paragraphs)} paragraphs)')
    ips = lan_ips()
    for ip in ips:
        print(f"  On a phone on the same Wi-Fi, open  http://{ip}:8000")
    if not ips:
        print("  No network found. Turn on Mobile hotspot, then restart this.")
    uvicorn.run(app, host="0.0.0.0", port=8000)
