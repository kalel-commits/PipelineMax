import re
from typing import Dict, Any

_COMMENT_MARKER = "<!-- pipelineai-guardrail -->"
_MAX_ROWS = 50  # GitHub rejects comments over 65,536 characters


def _code(text: Any) -> str:
    """PR-controlled text (filenames), made safe inside a Markdown code span and table cell."""
    return "`" + re.sub(r"[`|<>\s\\]+", " ", str(text))[:200].strip() + "`"


def format_comment(verdict: Dict[str, Any]) -> str:
    lines = [_COMMENT_MARKER, f"### PipelineAI: {verdict['verdict']}", "", verdict["reason"], ""]
    issues = sorted(verdict.get("issues", []), key=lambda i: -i["severity"])
    if issues:
        lines += ["| Severity | Rule | Location | How to fix |", "|---|---|---|---|"]
        for i in issues[:_MAX_ROWS]:
            location = _code(f"{i['file']}:{i['line']}")
            lines.append(f"| {i['severity']}/9 | {_code(i['rule_id'])} | {location} | {i['recommendation']} |")
        if len(issues) > _MAX_ROWS:
            lines.append(f"\n…and {len(issues) - _MAX_ROWS} more.")
    unscanned = verdict.get("unscanned", [])
    if unscanned:
        lines += ["", "**Not fully scanned, please review by hand:**"]
        lines += [f"- {_code(u['file'])}: {u['reason']}" for u in unscanned[:_MAX_ROWS]]
    return "\n".join(lines)


class GitHubChecksAPI:
    """Publishes a guardrail verdict as a real GitHub commit status (the check
    that gates the PR's merge button), via the shared GitHubClient."""

    def __init__(self, github_client):
        self.github_client = github_client

    async def set_pending(self, owner: str, repo: str, sha: str) -> bool:
        return await self.github_client.set_commit_status(owner, repo, sha, "pending", "Agents running...")

    async def publish_verdict(self, owner: str, repo: str, sha: str, verdict_data: Dict[str, Any]) -> bool:
        state = {"ALLOW": "success", "BLOCK": "failure"}.get(verdict_data["verdict"], "error")
        description = verdict_data["reason"]

        print(f"--- GitHub Check Run: {owner}/{repo}@{sha[:7]} ---")
        print(f"Verdict: {verdict_data['verdict']} | {description}")
        if verdict_data["verdict"] == "BLOCK":
            for detail in verdict_data.get("details", []):
                print(f"  - {detail}")
            suggestion = verdict_data.get("suggestion", {})
            if suggestion.get("summary"):
                print(f"  Suggestion ({suggestion.get('source')}): {suggestion['summary']}")
        print("-" * 40)

        return await self.github_client.set_commit_status(owner, repo, sha, state, description)

    async def publish_comment(self, owner: str, repo: str, pull_number: int, verdict: Dict[str, Any]) -> bool:
        """Explain the verdict on the PR. A clean ALLOW only updates an earlier comment."""
        return await self.github_client.upsert_comment(
            owner, repo, pull_number, _COMMENT_MARKER, format_comment(verdict),
            create=verdict["verdict"] != "ALLOW",
        )

    async def publish_error(self, owner: str, repo: str, sha: str, message: str) -> bool:
        print(f"--- GitHub Check Run ERROR: {owner}/{repo}@{sha[:7]}: {message} ---")
        return await self.github_client.set_commit_status(owner, repo, sha, "error", message[:140])
