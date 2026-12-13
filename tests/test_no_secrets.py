"""Fail if an API key ever gets committed. The repo is public."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY_PATTERNS = [
    re.compile(r"sk-or-v1-[0-9a-f]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{40,}"),
]


def tracked_files():
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        return [ROOT / f for f in out.splitlines()]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]


def test_no_api_keys_in_repo():
    offenders = []
    for path in tracked_files():
        if path.suffix in {".woff2", ".png", ".ico"} or not path.exists():
            continue
        text = path.read_text(errors="ignore")
        if any(p.search(text) for p in KEY_PATTERNS):
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, f"API key found in: {offenders}"
