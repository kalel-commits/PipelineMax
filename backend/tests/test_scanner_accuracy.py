"""Regression tests for wrong verdicts: safe code blocked, dangerous code missed."""
import time

import pytest

from agents.impact_agent import ImpactAgent
from agents.memory_agent import MemoryAgent
from agents.risk_agent import RiskAgent
from agents.simulation_agent import SimulationAgent


def patch(*lines, start=1):
    return f"@@ -{start},0 +{start},{len(lines)} @@\n" + "\n".join("+" + ln for ln in lines)


def rules(filename, *lines):
    issues = SimulationAgent().analyze([{"filename": filename, "patch": patch(*lines)}])["issues"]
    return {i["rule_id"] for i in issues}


@pytest.fixture
def risk(tmp_path):
    return RiskAgent(ImpactAgent(), MemoryAgent(str(tmp_path / "lex.json")), SimulationAgent())


@pytest.mark.parametrize("filename, line", [
    ("train.py", "model.eval()"),
    ("cache.py", "client.eval(script, 1, key)"),
    ("a.js", "const m = pattern.exec(text);"),
    ("model.py", "def eval(self):"),
    ("README.md", "Never use eval() or os.system() here"),
    ("a.py", "x = 1  # never call eval() here"),
    ("a.py", 'msg = f"Hello from {name}"'),
    ("a.py", 'label = "select an item from the list" + suffix_text[0]'),
    ("a.py", 'log(f"Failed to delete from {bucket}")'),
    ("a.py", "yaml.load(text, Loader=yaml.SafeLoader)"),
    ("a.py", 'query = "SELECT * FROM users WHERE id = %s"'),
    ("a.py", 'api_key = "your-api-key-here"'),
    ("a.py", 'password = os.environ["DB_PASSWORD"]'),
])
def test_safe_code_is_not_flagged(filename, line):
    assert rules(filename, line) == set()


@pytest.mark.parametrize("filename, line, rule", [
    ("a.py", "return eval(text)", "eval_exec"),
    ("a.py", "builtins.exec(code)", "eval_exec"),
    ("a.py", "x = '# not a comment' + eval(text)", "eval_exec"),
    ("a.py", '# """; eval(text)', "eval_exec"),
    ("a.py", "    shell=True,", "shell_injection"),
    ("a.py", "subprocess.run(cmd.format(x), shell=True)", "shell_injection"),
    ("a.py", "os.popen(cmd)", "shell_injection"),
    ("a.js", "child_process.exec('ls ' + userInput)", "shell_injection"),
    ("a.py", "except: pass", "bare_except"),
    ("a.py", 'f"DELETE FROM users WHERE id = {uid}"', "sql_dynamic_query"),
    ("a.py", 'q = "SELECT * FROM t WHERE x = {}".format(x)', "sql_dynamic_query"),
    ("a.py", 'q = "SELECT * FROM t WHERE x = " + x', "sql_dynamic_query"),
    ("a.py", 'q = f"select id, name from users {clause}"', "sql_dynamic_query"),
    ("a.py", 'q = f"delete from users where id = {uid}"', "sql_dynamic_query"),
    ("a.py", 'AWS_SECRET_ACCESS_KEY = "abcd1234abcd1234abcd"', "hardcoded_secret"),
    ("a.py", 'cfg = {"password": "hunter2hunter2"}', "hardcoded_secret"),
    ("notes.md", "key is AKIAABCDEFGHIJKLMNOP", "hardcoded_secret"),
])
def test_dangerous_code_is_flagged(filename, line, rule):
    assert rule in rules(filename, line)


def test_line_numbers_refer_to_the_new_file_not_the_diff():
    p = ("@@ -10,3 +10,3 @@ def f():\n context\n-old\n+eval(a)\n context\n"
         "@@ -50,2 +50,3 @@\n context\n+eval(b)\n context\n\\ No newline at end of file")
    issues = SimulationAgent().analyze([{"filename": "a.py", "patch": p}])["issues"]
    assert [i["line"] for i in issues] == [11, 51]


def test_added_line_starting_with_plus_plus_is_scanned():
    assert "eval_exec" in rules("a.js", "++i; eval(x)")


def test_form_feed_cannot_hide_code_from_the_scanner():
    assert "eval_exec" in rules("a.py", "x = 1\x0ceval(y)")


def test_secret_value_never_appears_in_evidence():
    p = patch('password = "hunter2hunter2"')
    issue = SimulationAgent().analyze([{"filename": "a.py", "patch": p}])["issues"][0]
    assert "hunter2" not in issue["evidence"]


def test_hardcoded_secret_blocks(risk):
    f = [{"filename": "a.py", "patch": patch('AWS_SECRET_ACCESS_KEY = "abcd1234abcd1234abcd"')}]
    assert risk.decide({"files": f})["verdict"] == "BLOCK"


def test_reliability_findings_alone_never_block(risk):
    f = [{"filename": "config.py", "patch": patch(*[f'x{i} = data["k{i}"]' for i in range(9)])}]
    assert risk.decide({"files": f})["verdict"] == "ALLOW"


def test_history_does_not_change_the_score(risk):
    pr = {"id": 2, "repo": "o/r", "files": [{"filename": "auth.py", "patch": patch('a = data["x"]')}]}
    before = risk.decide(pr)
    risk.memory.store_failure({"id": 1, "repo": "o/r"}, before["issues"])
    after = risk.decide(pr)
    assert after["historical_match"] is not None
    assert (after["verdict"], after["risk_score"]) == (before["verdict"], before["risk_score"])


def test_history_is_separate_per_repo(tmp_path):
    m = MemoryAgent(str(tmp_path / "lex.json"))
    issue = {"category": "security", "rule_id": "eval_exec", "file": "a.py"}
    m.store_failure({"id": 1, "repo": "o/one"}, [issue])
    assert m.check_lexicon([issue], "o/one") is not None
    assert m.check_lexicon([issue], "o/two") is None


def test_pushing_again_to_the_same_pr_is_counted_once(tmp_path):
    m = MemoryAgent(str(tmp_path / "lex.json"))
    issue = {"category": "security", "rule_id": "eval_exec", "file": "a.py"}
    m.store_failure({"id": 1, "repo": "o/r"}, [issue, issue])
    m.store_failure({"id": 1, "repo": "o/r"}, [issue])
    assert "1 time" in m.check_lexicon([issue], "o/r")


@pytest.mark.parametrize("unit", ['"SELECT ', '"SELECT FROM ', "f'{", "password ", 'execute("+', "a_"])
def test_hostile_long_lines_do_not_stall_the_scanner(unit):
    line = (unit * 1000)[:1000]
    t0 = time.perf_counter()
    SimulationAgent().analyze([{"filename": "a.py", "patch": patch(line)}])
    assert time.perf_counter() - t0 < 1.0


@pytest.mark.asyncio
async def test_secrets_are_redacted_before_reaching_the_llm(tmp_path):
    sent = {}

    class Recorder:
        async def suggest_fix(self, issues, diff):
            sent["text"] = repr(issues) + diff
            return {"source": "openai", "summary": "", "fixes": []}

    agent = RiskAgent(ImpactAgent(), MemoryAgent(str(tmp_path / "l.json")), SimulationAgent(), Recorder())
    p = patch('password = "hunter2hunter2"', "-----BEGIN RSA PRIVATE KEY-----", "MIIEabc123", "-----END RSA PRIVATE KEY-----")
    await agent.evaluate_pr({"id": 1, "files": [{"filename": "a.py", "patch": p}]})
    assert "password" in sent["text"]
    assert "hunter2" not in sent["text"]
    assert "MIIEabc123" not in sent["text"]
