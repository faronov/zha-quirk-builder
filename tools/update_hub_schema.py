"""Update the bundled zigbee-rs-hub definition schema and its version pin.

Usage: python tools/update_hub_schema.py [REF]

REF is a branch, tag or commit of faronov/zigbee-rs-hub (default: main). The
script resolves it to a commit, downloads ``schema/zdef-v1.schema.json`` at
that commit and writes it with ``pin.json`` (repository, commit, SHA-256)
into ``src/zha_quirk_builder/hub_schema/``. Review the diff, regenerate the
golden files (``UPDATE_GOLDENS=1 pytest tests/test_hub_export.py``) and
commit both.
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

REPOSITORY = "faronov/zigbee-rs-hub"
SCHEMA_PATH = "schema/zdef-v1.schema.json"
TARGET = Path(__file__).resolve().parents[1] / "src" / "zha_quirk_builder" / "hub_schema"


def _get(url: str, accept: str | None = None) -> bytes:
    request = urllib.request.Request(url, headers={"Accept": accept} if accept else {})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def main() -> int:
    ref = sys.argv[1] if len(sys.argv) > 1 else "main"
    commit = json.loads(
        _get(
            f"https://api.github.com/repos/{REPOSITORY}/commits/{ref}",
            "application/vnd.github+json",
        )
    )["sha"]
    schema = _get(f"https://raw.githubusercontent.com/{REPOSITORY}/{commit}/{SCHEMA_PATH}")
    parsed = json.loads(schema)
    if parsed.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
        raise SystemExit("unexpected schema dialect")
    TARGET.mkdir(parents=True, exist_ok=True)
    (TARGET / "zdef-v1.schema.json").write_bytes(schema)
    pin = {
        "repository": REPOSITORY,
        "path": SCHEMA_PATH,
        "commit": commit,
        "sha256": hashlib.sha256(schema).hexdigest(),
    }
    (TARGET / "pin.json").write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")
    print(f"{SCHEMA_PATH} at {REPOSITORY}@{commit[:12]} ({len(schema)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
