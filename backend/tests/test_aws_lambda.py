"""The AWS entry points. DynamoDB is emulated by moto; SQS and GitHub are faked at the boundary."""
import base64
import hashlib
import hmac
import json

import boto3
import httpx
import pytest
from moto import mock_aws

from aws_lambda import receiver, worker
from aws_lambda.dynamo_memory import DynamoMemory
from integrations import github_client

SECRET = "s3cret"
ISSUE = {"category": "security", "rule_id": "eval_exec", "file": "a.py", "description": "d"}


def pr_event(action="opened"):
    return {
        "action": action,
        "pull_request": {"number": 7, "title": "x" * 300_000, "head": {"sha": "abc1234", "ref": "f"}},
        "repository": {"name": "r", "owner": {"login": "o"}, "private": False},
    }


def request(payload, *, event="pull_request", signature=None, b64=False):
    body = json.dumps(payload).encode()
    signature = signature or "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {
        "headers": {"x-hub-signature-256": signature, "x-github-event": event},
        "body": base64.b64encode(body).decode() if b64 else body.decode(),
        "isBase64Encoded": b64,
    }


@pytest.fixture
def queue(monkeypatch):
    sent = []
    monkeypatch.setattr(receiver, "get_parameter", lambda env: SECRET)
    monkeypatch.setattr(receiver, "send_to_queue", sent.append)
    return sent


@pytest.mark.parametrize("b64", [False, True])
def test_signed_pull_request_is_queued_with_only_what_the_worker_needs(queue, b64):
    assert receiver.handler(request(pr_event(), b64=b64), None)["statusCode"] == 202
    assert queue == [{
        "action": "opened",
        "pull_request": {"number": 7, "head": {"sha": "abc1234", "ref": "f"}},
        "repository": {"name": "r", "owner": {"login": "o"}},
    }]


@pytest.mark.parametrize("signature", ["sha256=bad", "sha256=é"])
def test_bad_signature_is_rejected(queue, signature):
    assert receiver.handler(request(pr_event(), signature=signature), None)["statusCode"] == 401
    assert queue == []


def test_missing_signature_is_rejected(queue):
    req = request(pr_event())
    del req["headers"]["x-hub-signature-256"]
    assert receiver.handler(req, None)["statusCode"] == 401
    assert queue == []


@pytest.mark.parametrize("payload, event", [(pr_event("closed"), "pull_request"), ({"zen": "hi"}, "ping")])
def test_other_events_are_acknowledged_but_not_queued(queue, payload, event):
    assert receiver.handler(request(payload, event=event), None)["statusCode"] == 200
    assert queue == []


@pytest.fixture
def table(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        yield boto3.resource("dynamodb").create_table(
            TableName="history", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
        )


def test_dynamo_history_counts_each_pr_once_and_per_repo(table):
    m = DynamoMemory(table)
    assert m.check_lexicon([ISSUE], "o/r") is None
    m.store_failure({"id": 1, "repo": "o/r"}, [ISSUE, ISSUE])
    m.store_failure({"id": 1, "repo": "o/r"}, [ISSUE])  # SQS redelivery
    assert "1 time" in m.check_lexicon([ISSUE], "o/r")
    m.store_failure({"id": 2, "repo": "o/r"}, [ISSUE])
    assert "2 time" in m.check_lexicon([ISSUE], "o/r")
    assert m.check_lexicon([ISSUE], "o/other") is None


@pytest.fixture
def github(monkeypatch, table):
    """Real GitHubClient over a fake transport. Returns the recorded state."""
    state = {"files_status": 200, "post_status": 201, "statuses": [], "comments": []}

    def respond(req):
        assert req.headers["Authorization"] == "token gh-token"
        if req.url.path.endswith("/files"):
            return httpx.Response(state["files_status"], json=[{
                "filename": "a.py", "status": "added", "additions": 1,
                "patch": "@@ -0,0 +1,1 @@\n+eval(x)"}])
        if req.method == "GET":
            return httpx.Response(200, json=[])
        kind = "statuses" if "/statuses/" in req.url.path else "comments"
        state[kind].append(json.loads(req.content))
        return httpx.Response(state["post_status"], json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(github_client.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(worker, "get_parameter", lambda env: "gh-token")
    monkeypatch.setattr(worker, "get_table", lambda: table)
    return state


def sqs_event():
    body = {"action": "opened", "pull_request": {"number": 7, "head": {"sha": "abc1234", "ref": "f"}},
            "repository": {"name": "r", "owner": {"login": "o"}}}
    return {"Records": [{"messageId": "m1", "body": json.dumps(body)}]}


def test_worker_posts_status_comment_and_history_before_returning(github, table):
    worker.handler(sqs_event(), None)
    assert [s["state"] for s in github["statuses"]] == ["pending", "failure"]
    assert "eval_exec" in github["comments"][0]["body"]
    assert table.scan()["Items"][0]["occurrences"] == 1


def test_warm_lambda_can_handle_a_second_message(github):
    worker.handler(sqs_event(), None)
    worker.handler(sqs_event(), None)
    assert github["statuses"][-1]["state"] == "failure"


def test_worker_raises_so_sqs_retries_when_github_is_down(github):
    github["files_status"] = 502
    with pytest.raises(worker.RetryableError):
        worker.handler(sqs_event(), None)


def test_worker_raises_so_sqs_retries_when_status_cannot_be_posted(github):
    github["post_status"] = 500
    with pytest.raises(worker.RetryableError):
        worker.handler(sqs_event(), None)
