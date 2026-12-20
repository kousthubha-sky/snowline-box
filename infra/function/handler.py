"""Snowline Box cloud side, one Lambda behind an HTTP API.

POST /sync      laptop pushes up to 50 outbox rows: raw batch to S3, one item per row to DynamoDB
GET /chapter    laptop downloads today's chapter (ETag, so an unchanged chapter is a bodyless 304)
PUT /chapter    teacher replaces today's chapter: checked, then stored in S3
GET /questions  teacher data: latest 100 questions and the most asked words
GET /           teacher page
"""

import base64
import hmac
import json
import os
import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import boto3

TABLE = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
S3 = boto3.client("s3")
BUCKET = os.environ["BUCKET_NAME"]
PAGE = (Path(__file__).parent / "teacher.html").read_text(encoding="utf-8")
MAX_BATCH = 50
LIMITS = {"device": 30, "question": 500, "answer": 4000, "asked_at": 40}  # max lengths of the text fields
CHAPTER_KEY = "chapter.txt"  # the one key the Lambda may read back, see template.yaml
MAX_CHAPTER = 100_000  # bytes of UTF-8; the sample chapter is about 11,000
MAX_TITLE = 100
STOPWORDS = set(
    "about and are can could did does for from had has have how into its not our should tell than that "
    "the their them then there these they this was were what when where which who whom why will with "
    "would you your".split()
)


def respond(status: int, body, content_type: str = "application/json", **headers) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": content_type, **headers},
        "body": body if isinstance(body, str) else json.dumps(body),
    }


def has_key(event: dict, env_name: str) -> bool:
    sent = (event.get("headers") or {}).get("x-snowline-key", "")
    return hmac.compare_digest(sent.encode(), os.environ[env_name].encode())


def body_text(event: dict) -> str:
    body = event.get("body") or ""
    return base64.b64decode(body).decode() if event.get("isBase64Encoded") else body


def valid(row) -> bool:
    return (
        isinstance(row, dict)
        and all(isinstance(row.get(k), str) and 0 < len(row[k]) <= n for k, n in LIMITS.items())
        and isinstance(row.get("paragraphs"), list)
        and all(type(p) is int for p in row["paragraphs"])
        # The chapter's title. Optional: boxes from before chapter uploads don't send it.
        and isinstance(row.get("chapter", ""), str)
        and len(row.get("chapter", "")) <= MAX_TITLE
    )


def sync(event: dict) -> dict:
    try:
        records = json.loads(body_text(event))["records"]
    except (ValueError, KeyError, TypeError):
        return respond(400, {"detail": 'Expected {"records": [...]}'})
    if not isinstance(records, list) or len(records) > MAX_BATCH or not all(map(valid, records)):
        return respond(400, {"detail": f"records must be a list of up to {MAX_BATCH} outbox rows"})
    if records:  # an empty batch is the laptop checking it can reach us
        now = datetime.now(timezone.utc)
        S3.put_object(
            Bucket=BUCKET,
            Key=f"batches/{now:%Y/%m/%d/%H%M%S}-{uuid.uuid4().hex[:8]}.json",
            Body=json.dumps(records).encode(),
            ContentType="application/json",
        )
        # device + asked_at is the key, so a batch the laptop resends just overwrites itself.
        with TABLE.batch_writer(overwrite_by_pkeys=["device", "asked_at"]) as batch:
            for row in records:
                item = {k: row[k] for k in (*LIMITS, "paragraphs")} | {"chapter": row.get("chapter", "")}
                batch.put_item(Item={**item, "synced_at": now.isoformat(timespec="seconds")})
    return respond(200, {"saved": len(records)})


def check_chapter(text: str) -> tuple[str, int]:
    """Title and paragraph count of a chapter file: a "# <title>" line, then paragraphs split by blank lines.

    Same format the box parses in app.py; raises ValueError with what the teacher should fix.
    """
    if len(text.encode()) > MAX_CHAPTER:
        raise ValueError(f"The chapter is too long: keep it under {MAX_CHAPTER // 1000} KB of text.")
    heading, _, body = text.partition("\n")
    title = heading[2:].strip() if heading.startswith("# ") else ""
    if not 0 < len(title) <= MAX_TITLE:
        raise ValueError(f"The first line must be # and a space, then the title (up to {MAX_TITLE} characters).")
    paragraphs = sum(1 for p in re.split(r"\n\s*\n", body) if p.strip())
    if not paragraphs:
        raise ValueError("Add the chapter's paragraphs after the title line, with a blank line between them.")
    return title, paragraphs


def put_chapter(event: dict) -> dict:
    try:
        # Windows files can start with a byte order mark and end lines with \r\n; store plain text.
        text = body_text(event).lstrip("\ufeff").replace("\r\n", "\n").strip() + "\n"
        title, paragraphs = check_chapter(text)
    except ValueError as e:  # includes text that isn't UTF-8
        return respond(400, {"detail": str(e)})
    S3.put_object(Bucket=BUCKET, Key=CHAPTER_KEY, Body=text.encode(), ContentType="text/plain; charset=utf-8")
    return respond(200, {"title": title, "paragraphs": paragraphs})


def get_chapter(event: dict) -> dict:
    etag = (event.get("headers") or {}).get("if-none-match")
    try:
        obj = S3.get_object(Bucket=BUCKET, Key=CHAPTER_KEY, **({"IfNoneMatch": etag} if etag else {}))
    except S3.exceptions.ClientError as e:
        status = e.response["ResponseMetadata"]["HTTPStatusCode"]
        if status == 304:
            return {"statusCode": 304, "headers": {"etag": etag}, "body": ""}
        # ponytail: the role may GetObject this one key but not list the bucket, so a missing key is a 403;
        # a broken grant would also read as "none yet" on the teacher page. Grant s3:ListBucket to tell them apart.
        if status in (403, 404):
            return respond(404, {"detail": "No chapter uploaded yet"})
        raise
    return respond(200, obj["Body"].read().decode(), "text/plain; charset=utf-8", etag=obj["ETag"])


def questions() -> dict:
    # ponytail: full Scan, fine for a classroom's thousands of rows; add a GSI keyed on asked_at past that
    items, kwargs = [], {}
    while True:
        page = TABLE.scan(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    items.sort(key=lambda i: i["asked_at"], reverse=True)
    words = Counter(
        w
        for i in items
        for w in set(re.findall(r"[a-z]+", i["question"].lower()))
        if len(w) > 2 and w not in STOPWORDS
    )
    latest = [
        {k: i[k] for k in ("device", "question", "answer", "asked_at")}
        # No paragraphs means a general answer, not from the chapter. DynamoDB hands numbers back as Decimal.
        | {"chapter": i.get("chapter", ""), "paragraphs": [int(p) for p in i["paragraphs"]]}
        for i in items[:100]
    ]
    return respond(200, {"total": len(items), "topics": words.most_common(8), "questions": latest})


def handler(event: dict, _context) -> dict:
    route = event.get("routeKey")
    teacher = has_key(event, "TEACHER_KEY")
    if route == "GET /":
        return respond(200, PAGE, "text/html; charset=utf-8")
    if route == "POST /sync":
        return sync(event) if has_key(event, "SYNC_SECRET") else respond(401, {"detail": "Wrong sync secret"})
    if route == "GET /chapter":  # the box downloads it, and the teacher page shows what is live
        return get_chapter(event) if teacher or has_key(event, "SYNC_SECRET") else respond(401, {"detail": "Wrong key"})
    if route == "PUT /chapter":
        return put_chapter(event) if teacher else respond(401, {"detail": "Wrong teacher key"})
    if route == "GET /questions":
        return questions() if teacher else respond(401, {"detail": "Wrong teacher key"})
    return respond(404, {"detail": "Not found"})
