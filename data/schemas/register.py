"""Registers the event schemas with the schema registry (ADR-0008). Idempotent.

Runs as the one-shot `schema-init` service (`make stream-up`), with the standard library only, so
it needs no image of its own. Each subject gets FULL_TRANSITIVE compatibility first: producers
and the streaming job each keep the schema they started with, so a new version must be readable
by old consumers (forward) and must read old data (backward). Registering a schema that is
already there returns its id; an incompatible change fails with HTTP 409 and the script exits 1.

    python3 register.py [registry URL, default $SCHEMA_REGISTRY_URL or http://localhost:5022]
"""

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Subject (TopicNameStrategy: <topic>-value) and the schema file registered under it.
SUBJECTS = {
    "events.user.v1-value": HERE / "events" / "user_event.avsc",
}
COMPATIBILITY = "FULL_TRANSITIVE"
CONTENT_TYPE = "application/vnd.schemaregistry.v1+json"


def call(registry: str, method: str, path: str, body: dict[str, object]) -> dict[str, object]:
    request = urllib.request.Request(
        f"{registry.rstrip('/')}{path}",
        data=json.dumps(body).encode(),
        method=method,
        headers={"Content-Type": CONTENT_TYPE},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        result: dict[str, object] = json.load(response)
        return result


def register(registry: str) -> None:
    for subject, path in SUBJECTS.items():
        schema = json.dumps(json.loads(path.read_text()))  # compact, comments are not allowed
        call(registry, "PUT", f"/config/{subject}", {"compatibility": COMPATIBILITY})
        body: dict[str, object] = {"schemaType": "AVRO", "schema": schema}
        result = call(registry, "POST", f"/subjects/{subject}/versions", body)
        print(f"{subject}: schema id {result['id']} ({path.relative_to(HERE)}, {COMPATIBILITY})")


def main() -> int:
    default = os.environ.get("SCHEMA_REGISTRY_URL", "http://localhost:5022")
    registry = sys.argv[1] if len(sys.argv) > 1 else default
    try:
        register(registry)
    except urllib.error.HTTPError as error:
        print(f"{error.url}: HTTP {error.code}: {error.read().decode()}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
