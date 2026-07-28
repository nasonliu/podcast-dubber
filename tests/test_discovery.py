import json
import threading
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from podcast_dubber.core import WorkflowError
from podcast_dubber.discovery import DiscoveryError, DiscoveryService, _read_json
from podcast_dubber.webapp import create_server


class DiscoveryServiceTests(unittest.TestCase):
    def test_apple_chart_keeps_rank_order_and_uses_one_batch_lookup(self):
        calls = []

        def fetch(url):
            calls.append(url)
            if "rss.marketingtools.apple.com" in url:
                return {
                    "feed": {
                        "results": [
                            {
                                "id": "101",
                                "name": "First Show",
                                "artistName": "First Author",
                                "artworkUrl100": "https://img.example/first.jpg",
                                "genres": [{"name": "News"}],
                            },
                            {
                                "id": "202",
                                "name": "Second Show",
                                "artistName": "Second Author",
                                "artworkUrl100": "https://img.example/second.jpg",
                                "genres": [{"name": "History"}],
                            },
                        ]
                    }
                }
            self.assertIn("id=101,202", url)
            return {
                "results": [
                    {"collectionId": 202, "trackName": "Second Show"},
                    {
                        "collectionId": 101,
                        "trackName": "First Show",
                        "feedUrl": "https://feeds.example/first.xml",
                        "trackCount": 42,
                    },
                ]
            }

        service = DiscoveryService(fetch_json=fetch, clock=lambda: 1_000)
        first = service.top("us", 2)
        second = service.top("us", 2)

        self.assertEqual(len(calls), 2)
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual([item["title"] for item in first["items"]], ["First Show", "Second Show"])
        self.assertEqual([item["rank"] for item in first["items"]], [1, 2])
        self.assertTrue(first["items"][0]["available"])
        self.assertEqual(first["items"][0]["episode_count"], 42)
        self.assertFalse(first["items"][1]["available"])

    def test_search_normalizes_deduplicates_and_caches_results(self):
        calls = []

        def fetch(url):
            calls.append(url)
            return {
                "results": [
                    {
                        "collectionId": 1,
                        "trackName": "Example Show",
                        "artistName": "Publisher",
                        "feedUrl": "https://feeds.example/show/",
                        "genres": ["Technology", "Podcasts"],
                    },
                    {
                        "collectionId": 2,
                        "trackName": "Example Show Duplicate",
                        "feedUrl": "https://feeds.example/show",
                    },
                    {"collectionId": 3, "trackName": "Unavailable Show"},
                ]
            }

        service = DiscoveryService(fetch_json=fetch, clock=lambda: 2_000)
        result = service.search("  example   show ", 20)
        cached = service.search("example show", 20)

        self.assertEqual(len(calls), 1)
        self.assertEqual(result["query"], "example show")
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][0]["genres"], ["Technology"])
        self.assertFalse(result["items"][1]["available"])
        self.assertTrue(cached["cached"])

    def test_search_falls_back_to_apple_when_podcast_index_is_unavailable(self):
        def fetch(url):
            if "api.podcastindex.org" in url:
                raise DiscoveryError("temporary")
            return {
                "results": [
                    {
                        "collectionId": 917918570,
                        "trackName": "Serial",
                        "artistName": "Serial Productions",
                        "feedUrl": "https://feeds.example/serial.xml",
                    }
                ]
            }

        result = DiscoveryService(fetch_json=fetch).search("Serial")
        self.assertEqual(result["source"], "Apple Podcasts")
        self.assertEqual(result["items"][0]["title"], "Serial")

    def test_discovery_inputs_and_hosts_are_restricted(self):
        service = DiscoveryService(fetch_json=lambda _url: {})
        with self.assertRaises(WorkflowError):
            service.top("cn")
        with self.assertRaises(WorkflowError):
            service.search("x")
        with self.assertRaises(WorkflowError):
            service.search("valid", 31)
        with self.assertRaises(DiscoveryError):
            _read_json("https://attacker.example/search?q=podcast")

    def test_http_endpoints_expose_discovery_without_touching_rss_store(self):
        class FakeDiscovery:
            def top(self, country, limit):
                return {"source": "Apple Podcasts", "region": country, "items": [], "limit": int(limit)}

            def search(self, query, limit, country):
                return {"source": "Podcast Index", "query": query, "region": country, "items": [], "limit": int(limit)}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            server = create_server(root, port=0)
            server.discovery = FakeDiscovery()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/discovery/top?country=gb&limit=10"
                ) as response:
                    top = json.loads(response.read())
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/discovery/search?q=serial&country=ca&limit=7"
                ) as response:
                    search = json.loads(response.read())
                self.assertEqual(top["region"], "gb")
                self.assertEqual(top["limit"], 10)
                self.assertEqual(search["query"], "serial")
                self.assertEqual(search["region"], "ca")
                self.assertEqual(server.feeds.list(), [])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
