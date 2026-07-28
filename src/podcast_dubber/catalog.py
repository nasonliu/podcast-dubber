from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import time
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any

from .core import (
    JobPaths,
    WorkflowError,
    atomic_write_json,
    load_manifest,
    read_json,
    run_command,
)


CATALOG_FILENAME = ".podcast-dubber-feeds.json"
LIBRARY_DIRECTORY = "播客资料库"


def safe_media_name(value: str, fallback: str, limit: int = 140) -> str:
    value = unicodedata.normalize("NFC", str(value or ""))
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    return (value[:limit].rstrip(" .") or fallback)


def library_mp3_path(paths: JobPaths, manifest: dict[str, Any] | None = None) -> Path:
    manifest = manifest or load_manifest(paths)
    podcast = manifest.get("podcast") if isinstance(manifest.get("podcast"), dict) else {}
    source = manifest.get("source") if isinstance(manifest.get("source"), dict) else {}
    show_title = safe_media_name(str(podcast.get("title", "")), "未分类播客")
    episode_title = safe_media_name(str(source.get("title", "")), paths.job_id)
    return paths.root / "outputs" / LIBRARY_DIRECTORY / show_title / f"{episode_title}.mp3"


def publish_mp3_to_library(
    source_mp3: Path,
    paths: JobPaths,
    manifest: dict[str, Any] | None = None,
) -> Path:
    if not source_mp3.is_file():
        raise WorkflowError(f"找不到待归档的 MP3：{source_mp3}")
    destination = library_mp3_path(paths, manifest)
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        dir=str(destination.parent), suffix=".tmp.mp3", delete=False
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        manifest = manifest or load_manifest(paths)
        podcast = manifest.get("podcast") if isinstance(manifest.get("podcast"), dict) else {}
        source = manifest.get("source") if isinstance(manifest.get("source"), dict) else {}
        run_command(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(source_mp3),
                "-map_metadata",
                "-1",
                "-codec:a",
                "copy",
                "-metadata",
                f"title={source.get('title', paths.job_id)}",
                "-metadata",
                f"album={podcast.get('title', '未分类播客')}",
                "-metadata",
                "comment=AI-generated Mandarin voices; original voice identity not cloned",
                str(temporary),
            ]
        )
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return destination


def mp3_download_name(paths: JobPaths, manifest: dict[str, Any] | None = None) -> str:
    return library_mp3_path(paths, manifest).name


def _legacy_show_title(manifest: dict[str, Any]) -> str:
    attribution = str(manifest.get("source", {}).get("attribution", ""))
    return attribution.removeprefix("来源：").rsplit(" — ", 1)[0].strip()


def organize_existing_outputs(root: Path) -> dict[str, int]:
    root = root.resolve()
    result = {"manifests_updated": 0, "mp3_published": 0}
    work_root = root / "work"
    if not work_root.exists():
        return result
    for manifest_path in sorted(work_root.glob("*/job.json")):
        try:
            manifest = read_json(manifest_path)
            paths = JobPaths(root, str(manifest.get("job_id") or manifest_path.parent.name))
            source = manifest.get("source") if isinstance(manifest.get("source"), dict) else {}
            rss = manifest.get("rss") if isinstance(manifest.get("rss"), dict) else {}
            changed = False
            if not isinstance(manifest.get("podcast"), dict):
                manifest["podcast"] = {
                    "title": _legacy_show_title(manifest) or "未分类播客",
                    "feed_url": str(rss.get("feed_url", "")),
                    "description": "",
                    "image": "",
                }
                changed = True
            if not isinstance(manifest.get("episode"), dict):
                manifest["episode"] = {
                    "id": str(rss.get("episode_id", "")),
                    "title": str(source.get("title", paths.job_id)),
                    "published": str(rss.get("published", "")),
                    "description": "",
                    "image": "",
                    "audio_url": str(source.get("uri", "")),
                    "duration_seconds": None,
                }
                changed = True
            outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
            expected = library_mp3_path(paths, manifest)
            if paths.final_mp3.is_file() and (
                not expected.is_file() or str(outputs.get("library_mp3", "")) != str(expected)
            ):
                published = publish_mp3_to_library(paths.final_mp3, paths, manifest)
                outputs = {
                    **outputs,
                    "wav": str(paths.final_wav),
                    "mp3": str(paths.final_mp3),
                    "library_mp3": str(published),
                    "library_filename": published.name,
                }
                manifest["outputs"] = outputs
                changed = True
                result["mp3_published"] += 1
            if changed:
                atomic_write_json(paths.manifest, manifest)
                result["manifests_updated"] += 1
        except Exception:
            continue
    return result


class FeedStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.path = self.root / "work" / CATALOG_FILENAME
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._seed_from_manifests()

    @staticmethod
    def _feed_id(url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]

    def _read_records(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            value = read_json(self.path)
        except WorkflowError:
            return []
        records = value.get("feeds") if isinstance(value, dict) else None
        return [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []

    def _write_records(self, records: list[dict[str, Any]]) -> None:
        atomic_write_json(self.path, {"schema_version": 1, "feeds": records})

    def save(self, feed: dict[str, Any]) -> dict[str, Any]:
        url = str(feed.get("url", "")).strip()
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise WorkflowError("无法保存无效的 RSS 地址")
        episodes = feed.get("episodes") if isinstance(feed.get("episodes"), list) else []
        record = {
            "id": self._feed_id(url),
            "url": url,
            "title": str(feed.get("title", "")).strip() or "未命名播客",
            "description": str(feed.get("description", "")).strip(),
            "image": str(feed.get("image", "")).strip(),
            "episode_count": len(episodes),
            "last_loaded_at": time.time(),
        }
        with self._lock:
            records = [item for item in self._read_records() if str(item.get("url")) != url]
            records.append(record)
            records.sort(key=lambda item: float(item.get("last_loaded_at") or 0), reverse=True)
            self._write_records(records[:100])
        return dict(record)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            records = self._read_records()
        return sorted(
            (dict(item) for item in records),
            key=lambda item: float(item.get("last_loaded_at") or 0),
            reverse=True,
        )

    def _seed_from_manifests(self) -> None:
        work_root = self.root / "work"
        if not work_root.exists():
            return
        with self._lock:
            records = self._read_records()
            known = {str(item.get("url", "")) for item in records}
            changed = False
            for manifest_path in sorted(work_root.glob("*/job.json")):
                try:
                    manifest = read_json(manifest_path)
                    rss = manifest.get("rss") if isinstance(manifest.get("rss"), dict) else {}
                    podcast = (
                        manifest.get("podcast") if isinstance(manifest.get("podcast"), dict) else {}
                    )
                    url = str(podcast.get("feed_url") or rss.get("feed_url") or "").strip()
                    if not url or url in known:
                        continue
                    attribution = str(manifest.get("source", {}).get("attribution", ""))
                    legacy_title = attribution.removeprefix("来源：").rsplit(" — ", 1)[0].strip()
                    title = str(podcast.get("title") or legacy_title or "未命名播客")
                    records.append(
                        {
                            "id": self._feed_id(url),
                            "url": url,
                            "title": title,
                            "description": str(podcast.get("description", "")),
                            "image": str(podcast.get("image", "")),
                            "episode_count": None,
                            "last_loaded_at": manifest_path.stat().st_mtime,
                        }
                    )
                    known.add(url)
                    changed = True
                except Exception:
                    continue
            if changed:
                records.sort(key=lambda item: float(item.get("last_loaded_at") or 0), reverse=True)
                self._write_records(records[:100])
