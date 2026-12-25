"""Writes docs/openapi.json, and lists where the written API contract and the code differ."""

import json
import re
from pathlib import Path

from app.core.config import Settings
from app.main import create_app

ROOT = Path(__file__).parents[2]
spec = create_app(Settings(retrieval_models="fake")).openapi()
(ROOT / "docs/openapi.json").write_text(json.dumps(spec, indent=1) + "\n", "utf-8", newline="\n")


def shape(path: str) -> str:
    return re.sub(r"\{\w+\}", "{}", path.split("?")[0]).removeprefix("/api/v1")


code = {(m.upper(), shape(p)) for p, methods in spec["paths"].items() for m in methods}
text = (ROOT / "docs/phase-0/06-api.md").read_text("utf-8")
written = {(m, shape(p)) for m, p in re.findall(r"`(GET|POST|PUT|PATCH|DELETE) (/[^`]*)`", text)}
print(f"{len(code)} operations")
print("only in code:", sorted(code - written))
print("only in the document:", sorted(written - code))
