"""Run: python infra\\test_handler.py  (no AWS needed: boto3 is faked)"""

import json
import os
import sys
import types
from pathlib import Path

PUT_OBJECTS, ITEMS = [], {}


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
    client=lambda name: types.SimpleNamespace(put_object=lambda **kw: PUT_OBJECTS.append(kw)),
)
os.environ.update(TABLE_NAME="t", BUCKET_NAME="b", SYNC_SECRET="s" * 16, TEACHER_KEY="teacher1")
sys.path.insert(0, str(Path(__file__).parent / "function"))
import handler  # noqa: E402


def call(route, body=None, key=None):
    event = {"routeKey": route, "headers": {"x-snowline-key": key} if key else {}}
    if body is not None:
        event["body"] = json.dumps(body)
    result = handler.handler(event, None)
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

assert call("GET /questions", key=SECRET)[0] == 401  # the sync secret can't read
status, body = call("GET /questions", key="teacher1")
data = json.loads(body)
assert status == 200 and data["total"] == 2, data
assert [q["device"] for q in data["questions"]] == ["Ravi", "Asha"], data  # newest first
assert data["topics"][0] == ["leaves", 2], data["topics"]

status, body = call("GET /")
assert status == 200 and "Teacher view" in body
assert call("DELETE /sync")[0] == 404

print("ok")
