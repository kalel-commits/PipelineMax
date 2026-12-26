"""Collect the Lambda code and its dependencies into infra/.build (Terraform zips it)."""
import shutil
import subprocess
import sys
from pathlib import Path

INFRA = Path(__file__).resolve().parent
BACKEND = INFRA.parent / "backend"
OUT = INFRA / ".build"

shutil.rmtree(OUT, ignore_errors=True)
# only-binary + "any" platform: fail here rather than ship a wheel built for this machine.
subprocess.run(
    [sys.executable, "-m", "pip", "install", "--quiet", "--no-compile", "--target", str(OUT),
     "--only-binary", ":all:", "--platform", "any", "--python-version", "3.13",
     "-r", str(BACKEND / "requirements-lambda.txt")],
    check=True,
)
for package in ("agents", "aws_lambda", "integrations", "utils"):
    shutil.copytree(BACKEND / package, OUT / package, ignore=shutil.ignore_patterns("__pycache__"))
print(f"Built {OUT}")
