"""Snowline Box cloud side, one Lambda behind an HTTP API.

POST /sync      laptop pushes up to 50 outbox rows: raw batch to S3, one item per row to DynamoDB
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
STOPWORDS = set(
    "about and are can could did does for from had has have how into its not our should tell than that "
    "the their them then there these they this was were what when where which who whom why will with "
    "would you your".split()
)


def respond(status: int, body, content_type: str = "application/json") -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": content_type},
        "body": body if isinstance(body, str) else json.dumps(body),
    }


def has_key(event: dict, env_name: str) -> bool:
    sent = (event.get("headers") or {}).get("x-snowline-key", "")
    return hmac.compare_digest(sent.encode(), os.environ[env_name].encode())


def valid(row) -> bool:
    return (
        isinstance(row, dict)
        and all(isinstance(row.get(k), str) and 0 < len(row[k]) <= n for k, n in LIMITS.items())
        and isinstance(row.get("paragraphs"), list)
        and all(type(p) is int for p in row["paragraphs"])
    )


def sync(event: dict) -> dict:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode()
    try:
        records = json.loads(body)["records"]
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
                item = {k: row[k] for k in (*LIMITS, "paragraphs")}
                batch.put_item(Item={**item, "synced_at": now.isoformat(timespec="seconds")})
    return respond(200, {"saved": len(records)})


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
    latest = [{k: i[k] for k in ("device", "question", "answer", "asked_at")} for i in items[:100]]
    return respond(200, {"total": len(items), "topics": words.most_common(8), "questions": latest})


def handler(event: dict, _context) -> dict:
    route = event.get("routeKey")
    if route == "GET /":
        return respond(200, PAGE, "text/html; charset=utf-8")
    if route == "POST /sync":
        return sync(event) if has_key(event, "SYNC_SECRET") else respond(401, {"detail": "Wrong sync secret"})
    if route == "GET /questions":
        return questions() if has_key(event, "TEACHER_KEY") else respond(401, {"detail": "Wrong teacher key"})
    return respond(404, {"detail": "Not found"})
