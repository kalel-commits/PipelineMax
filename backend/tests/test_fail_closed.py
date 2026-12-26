"""Anything we could not scan must not be reported as ALLOW, and developers must
be able to see on the PR why they were blocked. GitHub is faked at the HTTP layer."""
import asyncio
import json

import httpx
import pytest

from agents.impact_agent import ImpactAgent
from agents.memory_agent import MemoryAgent
from agents.risk_agent import RiskAgent
from agents.simulation_agent import SimulationAgent
from integrations.github_checks import GitHubChecksAPI
from integrations.github_client import GitHubClient
from integrations.webhook_handler import WebhookHandler

BAD = "os.system(user_input)"


def patch(*lines):
    return f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + ln for ln in lines)


def entry(name, *lines):
    return {"filename": name, "patch": patch(*lines), "status": "added", "additions": len(lines), "deletions": 0}


class FakeGitHub:
    def __init__(self, files, comments=(), fail_posts=False):
        self.files, self.comments = files, [dict(c) for c in comments]
        self.statuses, self.fail_posts = [], fail_posts

    def __call__(self, req):
        path = req.url.path
        if path.endswith("/files"):
            page = int(req.url.params["page"])
            return httpx.Response(200, json=self.files[(page - 1) * 100:page * 100])
        if self.fail_posts and req.method != "GET":
            return httpx.Response(403, json={})
        if "/statuses/" in path:
            self.statuses.append(json.loads(req.content))
            return httpx.Response(201, json={})
        if path.endswith("/issues/1/comments") and req.method == "GET":
            return httpx.Response(200, json=self.comments)
        if path.endswith("/issues/1/comments"):
            self.comments.append({"id": len(self.comments) + 1, "body": json.loads(req.content)["body"]})
            return httpx.Response(201, json={})
        if "/issues/comments/" in path and req.method == "PATCH":
            cid = int(path.rsplit("/", 1)[1])
            next(c for c in self.comments if c["id"] == cid)["body"] = json.loads(req.content)["body"]
            return httpx.Response(200, json={})
        raise AssertionError(f"unexpected {req.method} {path}")


async def run(tmp_path, gh):
    client = GitHubClient(token="t")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(gh))
    risk = RiskAgent(ImpactAgent(), MemoryAgent(str(tmp_path / "l.json")), SimulationAgent())
    handler = WebhookHandler(client, risk, GitHubChecksAPI(client))
    result = await handler.handle_pr_event({
        "action": "opened",
        "pull_request": {"number": 1, "head": {"sha": "abc1234", "ref": "f"}},
        "repository": {"name": "r", "owner": {"login": "o"}},
    })
    await handler.wait_for_enrichment()
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("files", [
    [entry("a.py", *["x = 1  # filler"] * 500, BAD)],
    [entry(f"f{i}.py", "x = 1") for i in range(150)] + [entry("z.py", BAD)],
    [entry("build/deploy.py", BAD)],
    [entry("vendor/lib.py", BAD)],
    [entry("node_modules/x/index.py", BAD)],
], ids=["late in file", "151st file", "build dir", "vendor dir", "node_modules"])
async def test_dangerous_code_blocks_wherever_it_is(tmp_path, files):
    gh = FakeGitHub(files)
    assert (await run(tmp_path, gh))["verdict"] == "BLOCK"
    assert gh.statuses[-1]["state"] == "failure"


@pytest.mark.asyncio
@pytest.mark.parametrize("files", [
    [{"filename": "big.py", "status": "modified", "additions": 9000, "deletions": 0}],
    [entry("a.py", "x = 1\n+" * 60000)],
    [entry("min.js", "a" * 5000)],
    [entry(f"f{i}.py", "x = 1") for i in range(301)],
], ids=["GitHub omitted diff", "huge diff", "very long line", "too many files"])
async def test_unscanned_code_needs_review_instead_of_allow(tmp_path, files):
    gh = FakeGitHub(files)
    assert (await run(tmp_path, gh))["verdict"] == "REVIEW"
    assert gh.statuses[-1]["state"] == "error"
    assert "Not fully scanned" in gh.comments[-1]["body"]


@pytest.mark.asyncio
async def test_known_danger_still_blocks_when_another_file_is_unscanned(tmp_path):
    gh = FakeGitHub([entry("a.py", BAD), {"filename": "big.py", "status": "modified", "additions": 9000, "deletions": 0}])
    assert (await run(tmp_path, gh))["verdict"] == "BLOCK"


@pytest.mark.asyncio
async def test_rename_without_changes_is_allowed_without_a_comment(tmp_path):
    gh = FakeGitHub([{"filename": "b.py", "status": "renamed", "additions": 0, "deletions": 0}])
    assert (await run(tmp_path, gh))["verdict"] == "ALLOW"
    assert gh.statuses[-1]["state"] == "success"
    assert gh.comments == []


@pytest.mark.asyncio
async def test_block_comment_says_where_and_how_to_fix(tmp_path):
    gh = FakeGitHub([entry("svc/a.py", "x = 1", BAD)])
    await run(tmp_path, gh)
    body = gh.comments[0]["body"]
    assert "svc/a.py:2" in body
    assert "shell_injection" in body
    assert "shell=False" in body


@pytest.mark.asyncio
async def test_second_push_updates_the_same_comment(tmp_path):
    gh = FakeGitHub([entry("a.py", BAD)], comments=[{"id": 1, "body": "human comment"}])
    await run(tmp_path, gh)
    gh.files = [entry("a.py", "x = 1")]
    await run(tmp_path, gh)
    assert len(gh.comments) == 2
    assert gh.comments[0]["body"] == "human comment"
    assert "ALLOW" in gh.comments[1]["body"]
    assert "shell_injection" not in gh.comments[1]["body"]


@pytest.mark.asyncio
async def test_filename_cannot_inject_markdown_into_the_comment(tmp_path):
    gh = FakeGitHub([entry("a`|\n@someone <img>.py", BAD)])
    await run(tmp_path, gh)
    row = next(ln for ln in gh.comments[0]["body"].splitlines() if "shell_injection" in ln)
    assert row.count("|") == 5
    assert row.count("`") == 4


@pytest.mark.asyncio
async def test_result_reports_when_the_status_could_not_be_posted(tmp_path):
    gh = FakeGitHub([entry("a.py", BAD)], fail_posts=True)
    assert (await run(tmp_path, gh))["status_posted"] is False


@pytest.mark.asyncio
async def test_slow_comment_does_not_delay_the_verdict(tmp_path):
    release = asyncio.Event()

    class SlowComments(GitHubChecksAPI):
        async def publish_comment(self, *args):
            await release.wait()

    client = GitHubClient(token="t")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(FakeGitHub([entry("a.py", BAD)])))
    risk = RiskAgent(ImpactAgent(), MemoryAgent(str(tmp_path / "l.json")), SimulationAgent())
    handler = WebhookHandler(client, risk, SlowComments(client))
    payload = {"pull_request": {"number": 1, "head": {"sha": "abc1234", "ref": "f"}},
               "repository": {"name": "r", "owner": {"login": "o"}}}
    result = await asyncio.wait_for(handler.handle_pr_event(payload), timeout=2)
    assert result["verdict"] == "BLOCK"
    release.set()
    await handler.wait_for_enrichment()
