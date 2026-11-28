"""Verify generated Python in a fresh, isolated Azure Dynamic Session."""

from __future__ import annotations

import json
import os
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from pheasant.security.entra import managed_identity_token
from pheasant_harness.common import HarnessError

_RESOURCE = "https://dynamicsessions.io"
_API_VERSION = "2025-10-02-preview"
_RUNNER = """
import json
import os
import pathlib
import subprocess
import sys
import tempfile

# The child reports unittest's structured counts to a private file.
checker = '''
import io, json, sys, unittest
suite = unittest.defaultTestLoader.discover(".", pattern="test_*.py")
stream = io.StringIO()
result = unittest.TextTestRunner(stream=stream).run(suite)
with open(sys.argv[1], "w", encoding="utf-8") as report:
    json.dump({
        "tests": result.testsRun,
        "passed": result.testsRun - len(result.skipped) - len(result.failures)
                  - len(result.errors) - len(result.expectedFailures)
                  - len(result.unexpectedSuccesses),
        "success": result.wasSuccessful(),
        "report": stream.getvalue()[-4000:],
    }, report)
'''
with tempfile.TemporaryDirectory(dir="/mnt/data") as work, tempfile.TemporaryDirectory() as scratch:
    for file in files:
        path = pathlib.Path(work, file["name"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(file["content"].encode("utf-8"))
    receipt = pathlib.Path(scratch, "result.json")
    try:
        process = subprocess.run(
            [sys.executable, "-B", "-c", checker, str(receipt)],
            cwd=work,
            env={"PATH": os.defpath, "LANG": "C.UTF-8"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        if process.returncode == 0 and receipt.exists():
            result = json.loads(receipt.read_text("utf-8"))
        else:
            result = {
                "success": False,
                "report": "The Python test process did not finish normally.",
            }
    except subprocess.TimeoutExpired:
        result = {"success": False, "report": "The Python tests exceeded 30 seconds."}
    print("PHEASANT_TEST_RESULT=" + json.dumps(result))
"""


def endpoint() -> str | None:
    raw = os.environ.get("PHEASANT_HARNESS_PYTHON_SESSION_ENDPOINT", "").rstrip("/")
    parsed = urlsplit(raw)
    if (
        parsed.scheme == "https"
        and parsed.hostname
        and parsed.hostname.endswith(".dynamicsessions.io")
        and parsed.netloc == parsed.hostname
        and parsed.path.startswith("/subscriptions/")
        and not parsed.query
        and not parsed.fragment
    ):
        return raw
    return None


def test(files: list[dict[str, str]]) -> dict:
    modules = [PurePosixPath(file["name"]) for file in files if file["name"].endswith(".py")]
    root_tests = {p for p in modules if len(p.parts) == 1 and p.name.startswith("test_")}
    if not root_tests or not set(modules) - root_tests:
        return {"success": False, "report": "Supply Python source and a root test_*.py suite."}
    pool = endpoint()
    if not pool:
        raise HarnessError("The Python sandbox is unavailable.")
    try:
        return _execute(pool, files)
    except httpx.HTTPStatusError as exc:
        raise HarnessError(f"The Python sandbox returned HTTP {exc.response.status_code}.") from exc
    except (httpx.HTTPError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        raise HarnessError(
            f"The Python sandbox could not verify this candidate ({type(exc).__name__})."
        ) from exc


def _execute(pool: str, files: list[dict[str, str]]) -> dict:
    token = managed_identity_token(
        _RESOURCE, os.environ.get("PHEASANT_HARNESS_PYTHON_SESSION_CLIENT_ID")
    )
    code = f"files = {ascii(files)}\n{_RUNNER}"
    response = httpx.post(
        f"{pool}/executions",
        params={"api-version": _API_VERSION, "identifier": uuid4().hex},
        headers={"Authorization": f"Bearer {token}"},
        json={
            "codeInputType": "Inline",
            "executionType": "Synchronous",
            "code": code,
        },
        timeout=httpx.Timeout(100, connect=10),
        follow_redirects=False,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("status") != "Succeeded":
        raise HarnessError("The Python sandbox execution did not complete.")
    execution = payload["result"]
    marker = "PHEASANT_TEST_RESULT="
    stdout = execution.get("stdout") or ""
    result = next(
        (line[len(marker) :] for line in stdout.splitlines() if line.startswith(marker)), ""
    )
    if not result:
        raise HarnessError("The Python sandbox returned no test result.")
    record = json.loads(result)
    if not isinstance(record, dict):
        raise HarnessError("The Python sandbox returned an invalid test result.")
    passed = record.get("passed", 0)
    return {
        "success": record.get("success") is True and type(passed) is int and passed > 0,
        "tests": record.get("tests", 0),
        "passed": passed,
        "report": str(record.get("report", ""))[-4000:],
    }
