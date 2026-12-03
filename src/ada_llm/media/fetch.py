"""Download media and reference subtitles, with a license manifest per item.

Layout under the media directory:
    <id>/media.<ext>        the file, as published
    <id>/subs.<lang>.srt    official subtitles, when the source lists them
    <id>/transcript.<lang>.txt  reference text of what is spoken, when listed
    <id>/license.json       source, license, attribution, sha256, fetch time
A second run skips files whose sha256 still matches the manifest.
"""

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

import httpx2 as httpx

from ada_llm.media.sources import MediaSource
from ada_llm.media.wikitext import to_plain


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _download(client: httpx.Client, url: str, target: Path) -> None:
    partial = target.with_suffix(target.suffix + ".part")
    with client.stream("GET", url) as response:
        response.raise_for_status()
        with partial.open("wb") as handle:
            for block in response.iter_bytes(1 << 20):
                handle.write(block)
    partial.replace(target)


def media_path(root: Path, source: MediaSource) -> Path:
    suffix = PurePosixPath(urlparse(source.media_url).path).suffix or ".bin"
    return root / source.id / f"media{suffix}"


def fetch_source(
    source: MediaSource, root: Path, *, user_agent: str, timeout_s: float = 60.0
) -> dict:
    folder = root / source.id
    folder.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "license.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    target = media_path(root, source)
    headers = {"User-Agent": user_agent}
    with httpx.Client(
        headers=headers, follow_redirects=True, timeout=httpx.Timeout(timeout_s)
    ) as client:
        if not (target.exists() and manifest.get("sha256") == sha256_file(target)):
            _download(client, source.media_url, target)
        for language, url in source.subtitles.items():
            subs = folder / f"subs.{language}.srt"
            if not subs.exists():
                _download(client, url, subs)
        for language, urls in source.transcripts.items():
            reference = folder / f"transcript.{language}.txt"
            if not reference.exists():
                parts = []
                for url in urls:
                    response = client.get(url)
                    response.raise_for_status()
                    parts.append(to_plain(response.text))
                reference.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    manifest = {
        **asdict(source),
        "file": target.name,
        "bytes": target.stat().st_size,
        "sha256": sha256_file(target),
        "fetched_at": manifest.get("fetched_at") or datetime.now(UTC).isoformat(),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    return manifest
