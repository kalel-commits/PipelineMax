"""MemoryAgent's interface on DynamoDB, so history survives and is shared by all workers."""
import time
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

from agents.memory_agent import describe_match, signature


class DynamoMemory:
    def __init__(self, table):
        self.table = table

    def check_lexicon(self, issues: List[Dict[str, Any]], repo: str = "") -> Optional[str]:
        checked = set()
        for issue in issues:
            sig = signature(repo, issue.get("category", ""), issue.get("rule_id", ""))
            if sig in checked:
                continue
            checked.add(sig)
            entry = self.table.get_item(Key={"id": sig}).get("Item")
            if entry:
                return describe_match(issue, entry)
        return None

    def store_failure(self, pr_data: Dict[str, Any], issues: List[Dict[str, Any]]) -> None:
        repo = pr_data.get("repo", "")
        by_sig = {signature(repo, i.get("category", ""), i.get("rule_id", "")): i for i in issues}
        for sig, issue in by_sig.items():
            try:
                self.table.update_item(
                    Key={"id": sig},
                    UpdateExpression="ADD occurrences :one SET last_pr = :pr, last_file = :file, "
                                     "last_seen = :now, repo = :repo, rule_id = :rule",
                    # The same PR again (new push, or SQS delivering twice) must not count twice.
                    ConditionExpression="attribute_not_exists(id) OR last_pr <> :pr",
                    ExpressionAttributeValues={
                        ":one": 1, ":pr": pr_data.get("id"), ":file": issue.get("file"),
                        ":now": int(time.time()), ":repo": repo, ":rule": issue.get("rule_id"),
                    },
                )
            except ClientError as e:
                if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
