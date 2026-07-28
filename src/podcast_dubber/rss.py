from __future__ import annotations

import email.utils
import html
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from .core import WorkflowError


MAX_FEED_BYTES = 5 * 1024 * 1024
MAX_EPISODES = 250


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _children(node: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in list(node) if _local_name(child.tag) == name]


def _first_text(node: ET.Element, *names: str) -> str:
    wanted = {name.lower() for name in names}
    for child in list(node):
        if _local_name(child.tag) in wanted and child.text:
            return child.text.strip()
    return ""


def _plain_text(value: str, limit: int = 500) -> str:
    value = re.sub(r"<[^>]+>", " ", html.unescape(value or ""))
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit]


def _duration_seconds(value: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    try:
        if ":" not in value:
            return int(float(value))
        parts = [int(part) for part in value.split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except ValueError:
        return None
    return None


def _iso_date(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        parsed = None
    if parsed is not None:
        return parsed.isoformat()
    return value


def _rss_episode(item: ET.Element, base_url: str) -> dict[str, Any] | None:
    enclosure = next((node for node in _children(item, "enclosure") if node.get("url")), None)
    if enclosure is None:
        enclosure = next(
            (
                node
                for node in list(item)
                if _local_name(node.tag) == "content" and node.get("url")
                and (node.get("medium") == "audio" or str(node.get("type", "")).startswith("audio/"))
            ),
            None,
        )
    if enclosure is None:
        return None
    audio_url = urllib.parse.urljoin(base_url, str(enclosure.get("url")))
    if urllib.parse.urlparse(audio_url).scheme not in {"http", "https"}:
        return None
    duration = ""
    image = ""
    for child in list(item):
        name = _local_name(child.tag)
        if name == "duration" and child.text:
            duration = child.text
        elif name in {"image", "thumbnail"} and child.get("href"):
            image = urllib.parse.urljoin(base_url, str(child.get("href")))
        elif name == "thumbnail" and child.get("url"):
            image = urllib.parse.urljoin(base_url, str(child.get("url")))
    title = _plain_text(_first_text(item, "title"), 240) or "未命名单集"
    guid = _first_text(item, "guid", "id") or audio_url
    return {
        "id": guid[:500],
        "title": title,
        "description": _plain_text(_first_text(item, "description", "summary", "encoded")),
        "published": _iso_date(_first_text(item, "pubdate", "published", "updated")),
        "duration_seconds": _duration_seconds(duration),
        "audio_url": audio_url,
        "audio_type": str(enclosure.get("type", "")),
        "image": image,
    }


def _atom_episode(entry: ET.Element, base_url: str) -> dict[str, Any] | None:
    enclosure = next(
        (
            child
            for child in list(entry)
            if _local_name(child.tag) == "link"
            and child.get("rel") == "enclosure"
            and child.get("href")
        ),
        None,
    )
    if enclosure is None:
        return None
    audio_url = urllib.parse.urljoin(base_url, str(enclosure.get("href")))
    if urllib.parse.urlparse(audio_url).scheme not in {"http", "https"}:
        return None
    return {
        "id": (_first_text(entry, "id") or audio_url)[:500],
        "title": _plain_text(_first_text(entry, "title"), 240) or "未命名单集",
        "description": _plain_text(_first_text(entry, "summary", "content")),
        "published": _iso_date(_first_text(entry, "published", "updated")),
        "duration_seconds": None,
        "audio_url": audio_url,
        "audio_type": str(enclosure.get("type", "")),
        "image": "",
    }


def parse_feed_xml(payload: bytes, source_url: str) -> dict[str, Any]:
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise WorkflowError(f"RSS XML 无法解析：{exc}") from exc
    root_name = _local_name(root.tag)
    if root_name == "rss":
        channel = next((node for node in list(root) if _local_name(node.tag) == "channel"), root)
        title = _plain_text(_first_text(channel, "title"), 240) or "未命名播客"
        description = _plain_text(_first_text(channel, "description", "subtitle"))
        image = ""
        for child in list(channel):
            if _local_name(child.tag) == "image":
                image = str(child.get("href") or _first_text(child, "url"))
                if image:
                    image = urllib.parse.urljoin(source_url, image)
                    break
        episodes = [
            episode
            for item in _children(channel, "item")[:MAX_EPISODES]
            if (episode := _rss_episode(item, source_url)) is not None
        ]
    elif root_name == "feed":
        title = _plain_text(_first_text(root, "title"), 240) or "未命名播客"
        description = _plain_text(_first_text(root, "subtitle"))
        image = urllib.parse.urljoin(source_url, _first_text(root, "logo", "icon"))
        episodes = [
            episode
            for entry in _children(root, "entry")[:MAX_EPISODES]
            if (episode := _atom_episode(entry, source_url)) is not None
        ]
    else:
        raise WorkflowError("该地址不是可识别的 RSS 或 Atom 播客订阅")
    if not episodes:
        raise WorkflowError("订阅中没有找到可播放的音频单集")
    return {
        "url": source_url,
        "title": title,
        "description": description,
        "image": image,
        "episodes": episodes,
    }


def fetch_feed(url: str) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise WorkflowError("请输入完整的 http:// 或 https:// RSS 地址")
    request = urllib.request.Request(
        url.strip(),
        headers={
            "User-Agent": "PodcastDubber/0.2 (+local personal podcast translator)",
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read(MAX_FEED_BYTES + 1)
            final_url = response.geturl()
    except Exception as exc:
        raise WorkflowError(f"无法读取 RSS：{exc}") from exc
    if len(payload) > MAX_FEED_BYTES:
        raise WorkflowError("RSS 文件超过 5 MB 安全上限")
    return parse_feed_xml(payload, final_url)
