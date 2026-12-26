import re
from typing import List, Dict, Any

from utils.diff import added_lines
from utils.secrets import contains_secret, redact

# A SQL statement, not an English sentence that happens to say "select" or "from".
# Upper-case keywords are enough on their own; lower-case needs more SQL shape.
_SQL_RE = re.compile(
    r"(?:\bSELECT\b.*\bFROM\b|\bINSERT\s+INTO\b|\bUPDATE\s+\S+\s+SET\b|\bDELETE\s+FROM\b|\bDROP\s+TABLE\b"
    r"|(?i:\bselect\s+(?:\*|[\w.]+(?:\s*,\s*[\w.]+)*)\s+from\b|\binsert\s+into\s+\S+\s*\("
    r"|\bupdate\s+\S+\s+set\s+\S+\s*=|\bwhere\s+\S+\s*(?:=|<|>|like\b|in\b)))"
)

# f"...{x}", "...".format(x), "..." + x, "..." % x
_INTERPOLATION_RE = re.compile(r"""\bf["'][^{]*\{|["']\s*(?:\.format\(|[+%])""")


def _is_dynamic_sql(line: str) -> bool:
    # Two cheap searches; one combined pattern backtracks badly on hostile input.
    return bool(_INTERPOLATION_RE.search(line) and _SQL_RE.search(line))


# Longer lines (minified code, embedded data) are only scanned up to here and the
# file is reported as not fully scanned, which keeps regex time bounded.
MAX_LINE_CHARS = 2000

# Prose: nothing here is executed, so only the secret rule applies.
_DOC_EXTENSIONS = (".md", ".rst", ".txt", ".adoc")

# Each rule is a deterministic pattern match against the *added* lines of a diff.
# This stands in for "adversarial testing": instead of executing the PR's code
# against malformed input in a sandbox (which would mean running attacker-
# controlled code), we statically flag the code shapes that are known to fail --
# or be exploited -- under malformed/adversarial input. Same input always
# produces the same output; there is no randomness and nothing is executed.
_RULES = [
    {
        "id": "bare_except",
        "pattern": re.compile(r"^\s*except\s*:"),
        "category": "error-handling",
        "severity": 7,
        "message": "Bare 'except:' swallows all errors, including from malformed/adversarial input.",
        "recommendation": "Catch a specific exception type (e.g. `except ValueError:`) and handle or re-raise it.",
    },
    {
        "id": "eval_exec",
        "pattern": re.compile(r"(?:(?<![\w.])(?<!def )(?<!function )|\bbuiltins\.)(?:eval|exec)\s*\("),
        "category": "security",
        "severity": 9,
        "message": "Use of eval()/exec() on data that may come from an adversarial payload.",
        "recommendation": "Replace eval/exec with explicit parsing (json.loads, ast.literal_eval, or a dedicated parser).",
    },
    {
        "id": "shell_injection",
        "pattern": re.compile(r"\bos\.(?:system|popen)\s*\(|\bshell\s*=\s*True\b|\bchild_process\.exec(?:Sync)?\s*\("),
        "category": "security",
        "severity": 9,
        "message": "Shell command built with shell=True / os.system is vulnerable to command injection.",
        "recommendation": "Use subprocess.run([...], shell=False) with an argument list instead of a shell string.",
    },
    {
        "id": "sql_string_concat",
        "pattern": re.compile(r"(execute|executemany)\s*\(\s*(f[\"']|[\"'].*%s.*[\"']\s*%|[\"'].*\+)"),
        "category": "security",
        "severity": 9,
        "message": "SQL query passed to execute() is built via string formatting/concatenation (SQL injection).",
        "recommendation": "Use parameterized queries: cursor.execute(query, (param1, param2)).",
    },
    {
        # Catches the assign-then-execute pattern the inline rule above misses:
        #   q = f\"SELECT ... {user_input} ...\"; db.execute(q)
        "id": "sql_dynamic_query",
        "matches": _is_dynamic_sql,
        "category": "security",
        "severity": 8,
        "message": "SQL query string assembled with an f-string / .format / concatenation of user data.",
        "recommendation": "Build the query with placeholders and pass parameters to the driver, never interpolate.",
    },
    {
        "id": "insecure_deserialization",
        "pattern": re.compile(
            r"\b(pickle\.loads?|cPickle\.loads?|marshal\.loads|yaml\.load(?!.*Safe))\s*\(",
        ),
        "category": "security",
        "severity": 8,
        "message": "Deserializing untrusted data with pickle/marshal/yaml.load can execute arbitrary code.",
        "recommendation": "Use json, or yaml.safe_load, or a schema-validated parser for external input.",
    },
    {
        "id": "disabled_tls_verification",
        "pattern": re.compile(
            r"(verify\s*=\s*False|ssl\._create_unverified_context|check_hostname\s*=\s*False|"
            r"CERT_NONE|PYTHONHTTPSVERIFY\s*=\s*['\"]?0)",
        ),
        "category": "security",
        "severity": 7,
        "message": "TLS certificate verification is disabled — traffic can be silently MITM'd.",
        "recommendation": "Remove verify=False / unverified context; pin or trust the correct CA bundle instead.",
    },
    {
        "id": "hardcoded_secret",
        "matches": contains_secret,
        "applies_to_docs": True,
        "category": "security",
        "severity": 7,
        "message": "Possible hardcoded credential/secret assigned to a literal string.",
        "recommendation": "Load secrets from the environment or a secrets manager; never commit them.",
    },
    {
        "id": "weak_crypto",
        "pattern": re.compile(r"hashlib\.(md5|sha1)\s*\(|\bDES\b|\bRC4\b"),
        "category": "security",
        "severity": 5,
        "message": "Weak/broken hash or cipher (MD5/SHA1/DES/RC4) — unsuitable for security use.",
        "recommendation": "Use SHA-256+ for integrity and a KDF (bcrypt/argon2/scrypt/PBKDF2) for passwords.",
    },
    {
        "id": "unchecked_payload_access",
        "pattern": re.compile(r"\b(payload|data|body|request)\[[\"'][^\]]+[\"']\]"),
        "category": "reliability",
        # Advisory: low enough that any number of these cannot reach the threshold.
        "severity": 3,
        "message": "Direct key access on external input can raise KeyError under a malformed/adversarial payload.",
        "recommendation": "Use .get('key') with a default, or validate required keys before indexing.",
    },
]

# Number of deterministic attack/failure patterns this agent evaluates.
RULE_COUNT = len(_RULES)


def _strip_python_comment(line: str) -> str:
    """Drop a trailing comment so prose about eval() isn't flagged. If the comment
    contains a quote we may really be inside a multi-line string, so keep it."""
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            comment = line[i:]
            return line if '"' in comment or "'" in comment else line[:i]
        i += 1
    return line


def _matching_rules(filename: str, line: str) -> List[Dict[str, Any]]:
    name = filename.lower()
    is_doc = name.endswith(_DOC_EXTENSIONS)
    code = _strip_python_comment(line) if name.endswith((".py", ".pyi")) else line
    matched = []
    for rule in _RULES:
        if rule.get("applies_to_docs"):
            hit = rule["matches"](line)
        elif is_doc:
            hit = False
        else:
            hit = rule["matches"](code) if "matches" in rule else rule["pattern"].search(code)
        if hit:
            matched.append(rule)
    return matched


class SimulationAgent:
    """Deterministic static scan that plays the role of 'adversarial testing':
    it looks for code shapes known to break or be exploited under malformed /
    hostile input, without executing any submitted code."""

    def analyze(self, files: List[Dict[str, Any]]) -> Dict[str, Any]:
        issues: List[Dict[str, Any]] = []
        added_lines_scanned = 0
        unscanned: List[Dict[str, str]] = []

        for f in files:
            filename = f.get("filename", "")
            patch = f.get("patch", "")
            reason = f.get("unscanned", "")

            for line_no, content in added_lines(patch):
                added_lines_scanned += 1
                if len(content) > MAX_LINE_CHARS and not filename.lower().endswith(_DOC_EXTENSIONS):
                    reason = reason or f"line {line_no} is longer than {MAX_LINE_CHARS} characters"
                    content = content[:MAX_LINE_CHARS]
                for rule in _matching_rules(filename, content):
                    issues.append(
                        {
                            "file": filename,
                            "line": line_no,
                            "category": rule["category"],
                            "severity": rule["severity"],
                            "rule_id": rule["id"],
                            "description": rule["message"],
                            "evidence": redact(content.strip()),
                            "recommendation": rule["recommendation"],
                        }
                    )

            if reason:
                unscanned.append({"file": filename, "reason": reason})

        failed = any(issue["severity"] >= 7 for issue in issues)
        return {
            "failed": failed,
            "issues": issues,
            "unscanned": unscanned,
            "rules_evaluated": RULE_COUNT,
            "added_lines_scanned": added_lines_scanned,
        }
