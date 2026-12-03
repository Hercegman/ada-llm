"""Stage cache and run log.

A stage result is keyed by everything that can change it: the file hash, the
stage name, the stage config (model, prompt version, thresholds) and the keys
of the stages it reads from. Same key, same result, so the stage is skipped.
A new model or prompt changes the key of that stage and of every stage after
it, and only those run again. A killed run resumes at the first missing key.
"""

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def stage_key(asset_sha: str, stage: str, config: dict[str, Any], upstream: dict[str, str]) -> str:
    payload = json.dumps(
        {"asset": asset_sha, "stage": stage, "config": config, "upstream": upstream},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass
class Artifact:
    stage: str
    key: str
    data: Any
    meta: dict[str, Any]


class ArtifactStore:
    """JSON artifacts on disk: <root>/<asset>/artifacts/<stage>.<key prefix>.json"""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, asset: str, stage: str, key: str) -> Path:
        return self.root / asset / "artifacts" / f"{stage}.{key[:16]}.json"

    def get(self, asset: str, stage: str, key: str) -> Artifact | None:
        path = self._path(asset, stage, key)
        if not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("key") != key:  # a prefix collision, treat as missing
            return None
        return Artifact(stage, key, raw["data"], raw.get("meta", {}))

    def put(self, asset: str, artifact: Artifact) -> Path:
        path = self._path(asset, artifact.stage, artifact.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"stage": artifact.stage, "key": artifact.key, "meta": artifact.meta}
        body["data"] = artifact.data
        partial = path.with_suffix(".part")
        partial.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(partial, path)  # atomic: a crash never leaves half an artifact
        return path


class RunLog:
    """One JSON line per stage event: <root>/<asset>/runs.jsonl"""

    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, asset: str, stage: str, status: str, **fields: Any) -> None:
        path = self.root / asset / "runs.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "stage": stage}
        entry |= {"status": status, **fields}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def latest(self, asset: str) -> dict[str, dict[str, Any]]:
        path = self.root / asset / "runs.jsonl"
        last: dict[str, dict[str, Any]] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    entry = json.loads(line)
                    last[entry["stage"]] = entry
        return last
