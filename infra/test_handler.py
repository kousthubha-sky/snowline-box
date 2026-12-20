"""Run: python infra\\test_handler.py  (no AWS needed: boto3 is faked)"""

import base64
import hashlib
import io
import json
import os
import sys
import types
from pathlib import Path

PUT_OBJECTS, ITEMS, OBJECTS = [], {}, {}  # OBJECTS: S3 key -> body


class ClientError(Exception):  # botocore's, which the handler reaches as S3.exceptions.ClientError
    def __init__(self, status):
        super().__init__(status)
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}


def put_object(**kw):
    PUT_OBJECTS.append(kw)
    OBJECTS[kw["Key"]] = kw["Body"]


def get_object(Bucket, Key, IfNoneMatch=None):
    if Key not in OBJECTS:
        raise ClientError(403)  # S3's answer for a missing key when the role can't list the bucket
    etag = f'"{hashlib.md5(OBJECTS[Key]).hexdigest()}"'
    if IfNoneMatch == etag:
        raise ClientError(304)
    return {"Body": io.BytesIO(OBJECTS[Key]), "ETag": etag}


class FakeTable:
    def batch_writer(self, overwrite_by_pkeys):
        class Writer:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def put_item(self, Item):
                ITEMS[tuple(Item[k] for k in overwrite_by_pkeys)] = Item

        return Writer()

    def scan(self, **kwargs):  # two pages, to exercise pagination
        items = list(ITEMS.values())
        if "ExclusiveStartKey" not in kwargs:
            return {"Items": items[:1], "LastEvaluatedKey": "next"} if len(items) > 1 else {"Items": items}
        return {"Items": items[1:]}


sys.modules["boto3"] = types.SimpleNamespace(
    resource=lambda name: types.SimpleNamespace(Table=lambda table_name: FakeTable()),
    client=lambda name: types.SimpleNamespace(
        put_object=put_object, get_object=get_object, exceptions=types.SimpleNamespace(ClientError=ClientError)
    ),
)
os.environ.update(TABLE_NAME="t", BUCKET_NAME="b", SYNC_SECRET="s" * 16, TEACHER_KEY="teacher1")
sys.path.insert(0, str(Path(__file__).parent / "function"))
import handler  # noqa: E402


def send(route, body=None, key=None, headers=None, b64=False) -> dict:
    """The Lambda's whole response to an HTTP API event; a str or bytes body goes as is, anything else as JSON."""
    event = {"routeKey": route, "headers": ({"x-snowline-key": key} if key else {}) | (headers or {})}
    if body is not None:
        event["body"] = body if isinstance(body, (str, bytes)) else json.dumps(body)
    if b64:
        raw = event["body"] if isinstance(event["body"], bytes) else event["body"].encode()
        event.update(body=base64.b64encode(raw).decode(), isBase64Encoded=True)
    return handler.handler(event, None)


def call(route, body=None, key=None, **kw):
    result = send(route, body, key, **kw)
    return result["statusCode"], result["body"]


def row(device, asked_at, question):
    return {"device": device, "question": question, "answer": "a", "paragraphs": [2, 4], "asked_at": asked_at}


SECRET = "s" * 16
batch = [row("Asha", "2026-12-19T10:00:00.000+00:00", "Why are leaves green?"),
         row("Ravi", "2026-12-19T10:05:00.000+00:00", "Why do leaves have stomata?")]

assert call("POST /sync", {"records": batch})[0] == 401
assert call("POST /sync", {"records": batch}, key="wrong")[0] == 401
assert call("POST /sync", {"records": []}, key=SECRET) == (200, '{"saved": 0}')  # reachability ping
assert not PUT_OBJECTS and not ITEMS
assert call("POST /sync", {"records": [{"device": "x"}]}, key=SECRET)[0] == 400
assert call("POST /sync", {"records": [batch[0]] * 51}, key=SECRET)[0] == 400
assert call("POST /sync", ["not", "an", "object"], key=SECRET)[0] == 400

assert call("POST /sync", {"records": batch}, key=SECRET) == (200, '{"saved": 2}')
assert call("POST /sync", {"records": batch}, key=SECRET)[0] == 200  # resent batch overwrites, no duplicates
assert len(ITEMS) == 2 and len(PUT_OBJECTS) == 2
assert PUT_OBJECTS[0]["Key"].startswith("batches/") and json.loads(PUT_OBJECTS[0]["Body"]) == batch

# Each row names its chapter; rows from boxes older than chapter uploads (the batch above) have none.
magma = row("Mira", "2026-12-19T10:10:00.000+00:00", "What is magma?") | {"chapter": "Volcanoes"}
assert call("POST /sync", {"records": [magma | {"chapter": "x" * 101}]}, key=SECRET)[0] == 400
assert call("POST /sync", {"records": [magma | {"chapter": 7}]}, key=SECRET)[0] == 400
assert call("POST /sync", {"records": [magma]}, key=SECRET) == (200, '{"saved": 1}')
assert ITEMS[("Mira", magma["asked_at"])]["chapter"] == "Volcanoes"
assert call("POST /sync", {"records": batch}, key=SECRET, b64=True)[0] == 200  # API Gateway may base64 a body

assert call("GET /questions", key=SECRET)[0] == 401  # the sync secret can't read
status, body = call("GET /questions", key="teacher1")
data = json.loads(body)
assert status == 200 and data["total"] == 3, data
assert [q["device"] for q in data["questions"]] == ["Mira", "Ravi", "Asha"], data  # newest first
assert [q["chapter"] for q in data["questions"]] == ["Volcanoes", "", ""], data
assert data["questions"][0]["paragraphs"] == [2, 4], data  # none would mean a general answer
assert data["topics"][0] == ["leaves", 2], data["topics"]

# Today's chapter: only the teacher key replaces it; the box (sync secret) and the teacher page read it.
VOLCANOES = "# Volcanoes\n\nMagma rises through cracks in the crust.\n\nLava is magma that reaches the surface.\n"
assert call("GET /chapter", key=SECRET)[0] == 404  # nothing uploaded yet
assert call("GET /chapter")[0] == 401
assert call("PUT /chapter", VOLCANOES)[0] == 401
assert call("PUT /chapter", VOLCANOES, key=SECRET)[0] == 401  # the sync secret can't write
for bad, why in [
    ("Volcanoes\n\nMagma.", "first line"),
    ("#Volcanoes\n\nMagma.", "first line"),
    (f"# {'x' * 101}\n\nMagma.", "first line"),
    ("# Volcanoes", "paragraphs"),
    ("# Big\n\n" + "x" * 100_000, "too long"),
]:
    status, body = call("PUT /chapter", bad, key="teacher1")
    assert status == 400 and why in json.loads(body)["detail"], (bad[:20], body)
assert call("PUT /chapter", b"# T\n\n\xff", key="teacher1", b64=True)[0] == 400  # not UTF-8
assert "chapter.txt" not in OBJECTS

# Pasted from Windows: the byte order mark, \r\n and blank lines around it are cleaned up before storing.
windows = "\ufeff\r\n" + VOLCANOES.replace("\n", "\r\n") + "\r\n"
status, body = call("PUT /chapter", windows, key="teacher1")
assert (status, json.loads(body)) == (200, {"title": "Volcanoes", "paragraphs": 2}), body
assert OBJECTS["chapter.txt"] == VOLCANOES.encode() and PUT_OBJECTS[-1]["ContentType"].startswith("text/plain")

got = send("GET /chapter", key=SECRET)
etag = got["headers"]["etag"]
assert (got["statusCode"], got["body"]) == (200, VOLCANOES) and etag, got
assert got["headers"]["content-type"].startswith("text/plain"), got
assert send("GET /chapter", key=SECRET, headers={"if-none-match": etag})["statusCode"] == 304  # unchanged
assert call("GET /chapter", key="teacher1") == (200, VOLCANOES)  # what the teacher page shows as live

assert call("PUT /chapter", "# Earthquakes\n\nPlates slip along faults.", key="teacher1", b64=True)[0] == 200
got = send("GET /chapter", key=SECRET, headers={"if-none-match": etag})  # the box's old ETag
assert got["body"] == "# Earthquakes\n\nPlates slip along faults.\n" and got["headers"]["etag"] != etag, got

status, body = call("GET /")
assert status == 200 and "Teacher view" in body
assert call("DELETE /sync")[0] == 404

print("ok")
