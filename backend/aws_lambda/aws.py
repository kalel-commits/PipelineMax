"""The AWS calls both Lambda functions share. Clients are cached across warm invocations."""
import os
from functools import lru_cache

import boto3


@lru_cache
def get_parameter(env_name: str) -> str:
    """Read the SecureString whose SSM name is in environment variable ``env_name``."""
    name = os.environ[env_name]
    return boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


@lru_cache
def get_table():
    return boto3.resource("dynamodb").Table(os.environ["HISTORY_TABLE"])


@lru_cache
def _sqs():
    return boto3.client("sqs")


def send_message(body: str) -> None:
    _sqs().send_message(QueueUrl=os.environ["QUEUE_URL"], MessageBody=body)
