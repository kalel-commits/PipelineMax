"""SQS -> analysis -> GitHub. Raises when the verdict did not reach GitHub, so SQS
retries it and finally moves it to the dead-letter queue, which has an alarm."""
import asyncio
import json

from agents.impact_agent import ImpactAgent
from agents.risk_agent import RiskAgent
from agents.simulation_agent import SimulationAgent
from aws_lambda.aws import get_parameter, get_table
from aws_lambda.dynamo_memory import DynamoMemory
from integrations.github_checks import GitHubChecksAPI
from integrations.github_client import GitHubClient
from integrations.webhook_handler import WebhookHandler


class RetryableError(Exception):
    pass


async def _process(payload: dict) -> None:
    # Built per message: the HTTP client belongs to this event loop.
    client = GitHubClient(token=get_parameter("GITHUB_TOKEN_PARAM"))
    try:
        risk = RiskAgent(ImpactAgent(), DynamoMemory(get_table()), SimulationAgent())
        webhook = WebhookHandler(client, risk, GitHubChecksAPI(client))
        result = await webhook.handle_pr_event(payload)
        await webhook.wait_for_enrichment()  # Lambda freezes the process on return
    finally:
        await client.aclose()

    if result["verdict"] == "ERROR":
        raise RetryableError(result["reason"])
    if not result["status_posted"]:
        raise RetryableError("could not post the commit status")


def handler(event, context):
    for record in event["Records"]:  # the queue is configured with batch size 1
        asyncio.run(_process(json.loads(record["body"])))
