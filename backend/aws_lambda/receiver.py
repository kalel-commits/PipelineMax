"""API Gateway -> SQS. Verifies the webhook signature and queues the PR, nothing slower,
so GitHub always gets an answer well inside its 10-second limit."""
import base64
import json

from aws_lambda.aws import get_parameter, send_message
from utils.signature import valid_signature

_ACTIONS = {"opened", "synchronize", "reopened"}


def send_to_queue(message: dict) -> None:
    send_message(json.dumps(message))


def _reply(status: int, text: str) -> dict:
    return {"statusCode": status, "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"status": text})}


def handler(event, context):
    headers = event.get("headers") or {}  # API Gateway HTTP APIs lower-case header names
    body = event.get("body") or ""
    raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode()

    if not valid_signature(get_parameter("WEBHOOK_SECRET_PARAM"), raw, headers.get("x-hub-signature-256", "")):
        return _reply(401, "invalid signature")

    if headers.get("x-github-event") != "pull_request":
        return _reply(200, "ignored")
    payload = json.loads(raw)
    if payload.get("action") not in _ACTIONS:
        return _reply(200, "ignored")

    # A full payload can exceed the SQS message limit, so send only what is used.
    pr, repo = payload["pull_request"], payload["repository"]
    send_to_queue({
        "action": payload["action"],
        "pull_request": {"number": pr["number"], "head": {"sha": pr["head"]["sha"], "ref": pr["head"]["ref"]}},
        "repository": {"name": repo["name"], "owner": {"login": repo["owner"]["login"]}},
    })
    return _reply(202, "accepted")
