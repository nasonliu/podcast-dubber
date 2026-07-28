from __future__ import annotations

import copy
import hashlib
import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .core import WorkflowError


APPLE_CHART_HOST = "rss.marketingtools.apple.com"
APPLE_LOOKUP_HOST = "itunes.apple.com"
PODCAST_INDEX_HOST = "api.podcastindex.org"
ALLOWED_DISCOVERY_HOSTS = {APPLE_CHART_HOST, APPLE_LOOKUP_HOST, PODCAST_INDEX_HOST}
DISCOVERY_COUNTRIES = {"us": "美国", "gb": "英国", "ca": "加拿大", "au": "澳大利亚"}
MAX_DISCOVERY_BYTES = 2 * 1024 * 1024
TOP_TTL_SECONDS = 6 * 60 * 60
SEARCH_TTL_SECONDS = 10 * 60


class DiscoveryError(WorkflowError):
    """An upstream podcast discovery service could not be reached or parsed."""


def _clean_text(value: Any, limit: int) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(str(value or "")))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _http_url(value: Any) -> str:
    url = str(value or "").strip()
    if not url or len(url) > 2048:
        return ""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        return ""
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))


def _canonical_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(value)
    host = str(parsed.hostname or "").lower()
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((parsed.scheme.lower(), host + port, path, parsed.query, ""))


def _genres(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    output: list[str] = []
    for item in value:
        name = item.get("name") if isinstance(item, dict) else item
        cleaned = _clean_text(name, 80)
        if cleaned and cleaned not in output and cleaned.lower() != "podcasts":
            output.append(cleaned)
    return output[:6]


def _stable_id(source: str, source_id: Any, feed_url: str) -> str:
    raw = _clean_text(source_id, 160)
    if not raw:
        raw = hashlib.sha256(feed_url.encode("utf-8")).hexdigest()[:20]
    return f"{source.lower().replace(' ', '-')}-{raw}"


def _read_json(url: str) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or str(parsed.hostname or "").lower() not in ALLOWED_DISCOVERY_HOSTS
        or parsed.username
        or parsed.password
    ):
        raise DiscoveryError("节目发现服务地址不受信任")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "PodcastDubber/0.3 (+local personal podcast translator)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            final = urllib.parse.urlsplit(response.geturl())
            if final.scheme != "https" or str(final.hostname or "").lower() not in ALLOWED_DISCOVERY_HOSTS:
                raise DiscoveryError("节目发现服务发生了不安全的跳转")
            payload = response.read(MAX_DISCOVERY_BYTES + 1)
    except DiscoveryError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise DiscoveryError("节目发现服务请求过于频繁，请稍后重试") from exc
        raise DiscoveryError(f"节目发现服务暂时不可用（HTTP {exc.code}）") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise DiscoveryError("无法连接节目发现服务，请检查网络后重试") from exc
    if len(payload) > MAX_DISCOVERY_BYTES:
        raise DiscoveryError("节目发现服务返回的数据超过安全上限")
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DiscoveryError("节目发现服务返回了无效数据") from exc
    if not isinstance(value, dict):
        raise DiscoveryError("节目发现服务返回的数据结构不正确")
    return value


class DiscoveryService:
    def __init__(
        self,
        fetch_json: Callable[[str], dict[str, Any]] | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self._fetch_json = fetch_json or _read_json
        self._clock = clock or time.time
        self._cache: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
        self._lock = threading.RLock()

    def _cached(
        self,
        key: tuple[Any, ...],
        ttl: int,
        loader: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            cached = self._cache.get(key)
            if cached and cached[0] > now:
                result = copy.deepcopy(cached[1])
                result["cached"] = True
                return result
            value = loader()
            value["fetched_at"] = int(now)
            value["expires_at"] = int(now + ttl)
            self._cache[key] = (now + ttl, copy.deepcopy(value))
            result = copy.deepcopy(value)
            result["cached"] = False
            return result

    @staticmethod
    def _country(value: str) -> str:
        country = value.strip().lower() or "us"
        if country not in DISCOVERY_COUNTRIES:
            raise WorkflowError("热门榜地区只支持美国、英国、加拿大或澳大利亚")
        return country

    @staticmethod
    def _limit(value: Any, maximum: int = 25) -> int:
        try:
            limit = int(value)
        except (TypeError, ValueError) as exc:
            raise WorkflowError("节目数量必须是整数") from exc
        if not 1 <= limit <= maximum:
            raise WorkflowError(f"节目数量必须在 1 到 {maximum} 之间")
        return limit

    def top(self, country: str = "us", limit: Any = 25) -> dict[str, Any]:
        country = self._country(country)
        limit = self._limit(limit)
        return self._cached(
            ("top", country, limit),
            TOP_TTL_SECONDS,
            lambda: self._load_top(country, limit),
        )

    def _load_top(self, country: str, limit: int) -> dict[str, Any]:
        chart_url = f"https://{APPLE_CHART_HOST}/api/v2/{country}/podcasts/top/25/podcasts.json"
        chart = self._fetch_json(chart_url)
        feed = chart.get("feed")
        items = feed.get("results") if isinstance(feed, dict) else None
        if not isinstance(items, list):
            raise DiscoveryError("Apple 热门榜返回的数据结构不正确")
        chart_items = [item for item in items if isinstance(item, dict)][:25]
        identifiers = [str(item.get("id", "")) for item in chart_items if str(item.get("id", "")).isdigit()]
        lookup: dict[str, dict[str, Any]] = {}
        if identifiers:
            query = urllib.parse.urlencode(
                {"id": ",".join(identifiers), "entity": "podcast", "country": country},
                safe=",",
            )
            detail = self._fetch_json(f"https://{APPLE_LOOKUP_HOST}/lookup?{query}")
            results = detail.get("results")
            if not isinstance(results, list):
                raise DiscoveryError("Apple 节目详情返回的数据结构不正确")
            lookup = {
                str(item.get("collectionId") or item.get("trackId")): item
                for item in results
                if isinstance(item, dict)
            }
        normalized: list[dict[str, Any]] = []
        for rank, item in enumerate(chart_items, 1):
            identifier = str(item.get("id", ""))
            detail = lookup.get(identifier, {})
            merged = {**item, **detail}
            show = self._normalize_show(merged, "Apple Podcasts", identifier, rank)
            if show:
                normalized.append(show)
        return {
            "source": "Apple Podcasts",
            "region": country,
            "region_name": DISCOVERY_COUNTRIES[country],
            "items": self._deduplicate(normalized)[:limit],
        }

    def search(self, query: str, limit: Any = 20, country: str = "us") -> dict[str, Any]:
        normalized_query = re.sub(r"\s+", " ", query).strip()
        if not 2 <= len(normalized_query) <= 100:
            raise WorkflowError("搜索词需要 2 到 100 个字符")
        limit = self._limit(limit, 30)
        country = self._country(country)
        key_query = normalized_query.casefold()
        return self._cached(
            ("search", key_query, country, limit),
            SEARCH_TTL_SECONDS,
            lambda: self._load_search(normalized_query, country, limit),
        )

    def _load_search(self, query: str, country: str, limit: int) -> dict[str, Any]:
        source = "Podcast Index"
        params = urllib.parse.urlencode({"term": query})
        try:
            payload = self._fetch_json(f"https://{PODCAST_INDEX_HOST}/search?{params}")
        except DiscoveryError:
            source = "Apple Podcasts"
            params = urllib.parse.urlencode(
                {"term": query, "country": country, "media": "podcast", "entity": "podcast", "limit": limit}
            )
            payload = self._fetch_json(f"https://{APPLE_LOOKUP_HOST}/search?{params}")
        results = payload.get("results")
        if not isinstance(results, list):
            raise DiscoveryError("节目搜索返回的数据结构不正确")
        normalized: list[dict[str, Any]] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            identifier = item.get("collectionId") or item.get("trackId") or item.get("id")
            show = self._normalize_show(item, source, identifier, None)
            if show:
                normalized.append(show)
        return {
            "source": source,
            "query": query,
            "region": country,
            "items": self._deduplicate(normalized)[:limit],
        }

    @staticmethod
    def _normalize_show(
        item: dict[str, Any],
        source: str,
        source_id: Any,
        rank: int | None,
    ) -> dict[str, Any] | None:
        feed_url = _http_url(item.get("feedUrl") or item.get("feed_url"))
        title = _clean_text(
            item.get("trackName") or item.get("collectionName") or item.get("name") or item.get("title"),
            240,
        )
        if not title:
            return None
        artwork = _http_url(
            item.get("artworkUrl600") or item.get("artworkUrl100") or item.get("image") or item.get("artwork")
        )
        external = _http_url(
            item.get("trackViewUrl") or item.get("collectionViewUrl") or item.get("url") or item.get("link")
        )
        try:
            episode_count = int(item.get("trackCount") or item.get("episodeCount") or 0) or None
        except (TypeError, ValueError):
            episode_count = None
        return {
            "id": _stable_id(source, source_id, feed_url or title),
            "source": source,
            "source_id": _clean_text(source_id, 160),
            "title": title,
            "author": _clean_text(item.get("artistName") or item.get("author") or item.get("ownerName"), 180),
            "description": _clean_text(item.get("description"), 500),
            "artwork_url": artwork,
            "genres": _genres(item.get("genres") or item.get("categories")),
            "language": _clean_text(item.get("language"), 30),
            "feed_url": feed_url,
            "external_url": external,
            "episode_count": episode_count,
            "rank": rank,
            "available": bool(feed_url),
        }

    @staticmethod
    def _deduplicate(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in items:
            feed_url = str(item.get("feed_url", ""))
            key = f"feed:{_canonical_url(feed_url)}" if feed_url else f"id:{item['id']}"
            if key in seen:
                continue
            seen.add(key)
            output.append(item)
        return output
