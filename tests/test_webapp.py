import json
import threading
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from podcast_dubber.catalog import FeedStore, safe_media_name
from podcast_dubber.pipeline import _valid_qwen_voice
from podcast_dubber.rss import parse_feed_xml
from podcast_dubber.core import JobPaths, WorkflowError, atomic_write_json
from podcast_dubber.pipeline import init_job
from podcast_dubber.settings import KEYCHAIN_SERVICES, SettingsStore
from podcast_dubber.webapp import JobRegistry, _api_base, check_provider_connection, create_server


RSS_FIXTURE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>Example Show</title>
    <description>An English podcast</description>
    <item>
      <guid>episode-1</guid>
      <title>Episode &amp; One</title>
      <description><![CDATA[<p>Hello <b>world</b>.</p>]]></description>
      <pubDate>Mon, 27 Jul 2026 10:00:00 GMT</pubDate>
      <itunes:duration>01:02:03</itunes:duration>
      <enclosure url="https://cdn.example.com/one.mp3" type="audio/mpeg" length="123"/>
    </item>
  </channel>
</rss>
"""


class WebAppTests(unittest.TestCase):
    class FakeKeychain:
        def __init__(self):
            self.values = {}

        def get(self, service):
            return self.values.get(service)

        def set(self, service, value):
            self.values[service] = value

        def delete(self, service):
            self.values.pop(service, None)

    def test_rss_parser_returns_selectable_audio_episode(self):
        feed = parse_feed_xml(RSS_FIXTURE, "https://example.com/feed.xml")
        self.assertEqual(feed["title"], "Example Show")
        self.assertEqual(len(feed["episodes"]), 1)
        episode = feed["episodes"][0]
        self.assertEqual(episode["title"], "Episode & One")
        self.assertEqual(episode["duration_seconds"], 3723)
        self.assertEqual(episode["description"], "Hello world .")
        self.assertEqual(episode["audio_url"], "https://cdn.example.com/one.mp3")

    def test_feed_store_persists_and_updates_saved_podcasts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = FeedStore(root)
            store.save(
                {
                    "url": "https://example.com/feed.xml",
                    "title": "Example Show",
                    "description": "First description",
                    "image": "https://example.com/cover.jpg",
                    "episodes": [{"id": "one"}],
                }
            )
            store.save(
                {
                    "url": "https://example.com/feed.xml",
                    "title": "Example Show",
                    "description": "Updated description",
                    "image": "https://example.com/cover.jpg",
                    "episodes": [{"id": "one"}, {"id": "two"}],
                }
            )
            feeds = FeedStore(root).list()
            self.assertEqual(len(feeds), 1)
            self.assertEqual(feeds[0]["episode_count"], 2)
            self.assertEqual(feeds[0]["description"], "Updated description")

    def test_feed_store_recovers_legacy_rss_from_job_manifest(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = init_job(
                root,
                "legacy-feed",
                "https://example.invalid/one.mp3",
                title="Episode One",
                license_name="Test fixture",
                license_url="https://example.com/feed.xml",
                attribution="来源：Legacy Show — Episode One",
                allow_derivatives=True,
            )
            manifest = json.loads(paths.manifest.read_text(encoding="utf-8"))
            manifest["rss"] = {"feed_url": "https://example.com/feed.xml"}
            atomic_write_json(paths.manifest, manifest)
            feeds = FeedStore(root).list()
            self.assertEqual(feeds[0]["title"], "Legacy Show")
            self.assertEqual(feeds[0]["url"], "https://example.com/feed.xml")

    def test_media_names_preserve_unicode_and_remove_path_characters(self):
        self.assertEqual(safe_media_name('节目 / 第一集: "开始"', "fallback"), "节目 第一集 开始")

    def test_workspace_host_is_normalized_to_native_dashscope_api(self):
        self.assertEqual(
            _api_base(
                "workspace.cn-beijing.maas.aliyuncs.com",
                default="https://dashscope.aliyuncs.com/api/v1",
                suffix="/api/v1",
            ),
            "https://workspace.cn-beijing.maas.aliyuncs.com/api/v1",
        )

    def test_base_voice_ids_are_accepted(self):
        self.assertTrue(_valid_qwen_voice("longanlingxin"))
        self.assertTrue(_valid_qwen_voice("qwen-audio-3.0-tts-plus-longliannirong"))
        self.assertFalse(_valid_qwen_voice("../../unsafe"))

    def test_job_state_never_contains_api_keys(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            payload = {
                "feed_title": "Example Show",
                "rss_url": "https://example.com/feed.xml",
                "episode": {
                    "id": "episode-1",
                    "title": "Episode One",
                    "audio_url": "https://cdn.example.com/one.mp3",
                },
                "rights_confirmed": True,
                "qwen_api_key": "qwen-secret-value",
                "qwen_host": "workspace.cn-beijing.maas.aliyuncs.com",
                "deepseek_api_key": "deepseek-secret-value",
                "deepseek_host": "https://api.deepseek.com",
                "config": {"translation_provider": "deepseek"},
            }
            with patch.object(registry, "_run", return_value=None):
                state = registry.start(payload)
            serialized = json.dumps(state)
            self.assertNotIn("qwen-secret-value", serialized)
            self.assertNotIn("deepseek-secret-value", serialized)

    def test_job_rejects_sending_keys_to_untrusted_hosts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            payload = {
                "feed_title": "Example Show",
                "rss_url": "https://example.com/feed.xml",
                "episode": {
                    "id": "episode-1",
                    "title": "Episode One",
                    "audio_url": "https://cdn.example.com/one.mp3",
                },
                "rights_confirmed": True,
                "qwen_api_key": "secret",
                "qwen_host": "https://attacker.example/api/v1",
                "deepseek_api_key": "secret",
                "config": {"translation_provider": "deepseek"},
            }
            with self.assertRaises(WorkflowError):
                registry.start(payload)

    def test_resume_reuses_existing_job_without_exposing_keys(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            paths = init_job(
                root,
                "resume-test",
                "https://example.invalid/one.mp3",
                title="Episode One",
                license_name="Test fixture",
                license_url="https://example.invalid/license",
                attribution="Test fixture",
                allow_derivatives=True,
            )
            manifest = json.loads(paths.manifest.read_text(encoding="utf-8"))
            manifest["requested_config"] = {"translation_provider": "deepseek"}
            atomic_write_json(paths.manifest, manifest)
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            with patch.object(registry, "_validate_resume_audio"), patch.object(
                registry, "_run_resume", return_value=None
            ):
                state = registry.resume(
                    "resume-test",
                    {"qwen_api_key": "qwen-secret", "deepseek_api_key": "deepseek-secret"},
                )
            serialized = json.dumps(state)
            self.assertEqual(state["status"], "queued")
            self.assertNotIn("qwen-secret", serialized)
            self.assertNotIn("deepseek-secret", serialized)

    def test_completed_job_can_create_separate_speaker_revision(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            parent = init_job(
                root,
                "single-voice-parent",
                "https://example.invalid/one.mp3",
                title="Episode One",
                license_name="Test fixture",
                license_url="https://example.invalid/license",
                attribution="Test fixture",
                allow_derivatives=True,
            )
            for path in (parent.normalized, parent.background, parent.dialogue_reference):
                path.write_bytes(b"preserved-audio")
            parent.final_mp3.parent.mkdir(parents=True, exist_ok=True)
            parent.final_mp3.write_bytes(b"original-final")
            atomic_write_json(parent.transcript, {"segments": [{"speaker": "speaker-1"}]})
            manifest = json.loads(parent.manifest.read_text(encoding="utf-8"))
            manifest["requested_config"] = {"translation_provider": "deepseek"}
            manifest["podcast"] = {"title": "Example Show", "feed_url": "https://example.com/feed.xml"}
            manifest["media"] = {"duration": 10.0, "normalized_path": str(parent.normalized)}
            manifest["separation"] = {
                "background_path": str(parent.background),
                "dialogue_reference_path": str(parent.dialogue_reference),
            }
            atomic_write_json(parent.manifest, manifest)
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            with patch.object(registry, "_validate_resume_audio"), patch.object(
                registry, "_run_resume", return_value=None
            ):
                state = registry.redo_asr(
                    parent.job_id,
                    {"qwen_api_key": "qwen-secret", "deepseek_api_key": "deepseek-secret"},
                )
            revision = JobPaths(root, state["job_id"])
            self.assertNotEqual(revision.job_id, parent.job_id)
            self.assertEqual(parent.final_mp3.read_bytes(), b"original-final")
            self.assertEqual(revision.normalized.read_bytes(), b"preserved-audio")
            self.assertFalse(revision.transcript.exists())
            self.assertFalse(revision.translation.exists())
            self.assertFalse(revision.final_mp3.exists())
            revision_manifest = json.loads(revision.manifest.read_text(encoding="utf-8"))
            self.assertEqual(revision_manifest["revision"]["parent_job_id"], parent.job_id)
            self.assertEqual(revision_manifest["requested_config"]["asr_model"], "fun-asr")
            self.assertTrue(revision_manifest["requested_config"]["speaker_diarization_enabled"])
            self.assertEqual(state["parent_job_id"], parent.job_id)
            self.assertNotIn("qwen-secret", json.dumps(state))
            self.assertNotIn("deepseek-secret", json.dumps(state))

    def test_transcription_retry_attempt_is_visible_without_exposing_urls(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            registry._jobs["retry-progress"] = {
                "job_id": "retry-progress",
                "events": [],
                "progress": 38,
                "updated_at": 0,
            }
            registry._stage_update(
                "retry-progress",
                {
                    "stage": "transcribe",
                    "current": 0,
                    "total": None,
                    "detail": "正在提交千问英文转写（第 2/2 次）",
                    "attempt": 2,
                    "max_attempts": 2,
                    "event": True,
                },
            )
            state = registry._jobs["retry-progress"]
            self.assertEqual(state["stage_progress"]["attempt"], 2)
            self.assertEqual(state["stage_progress"]["max_attempts"], 2)
            self.assertEqual(len(state["events"]), 1)
            self.assertNotIn("http", json.dumps(state))

    def test_resume_rejects_missing_dialogue_reference_before_remote_work(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            paths = init_job(
                root,
                "missing-stem",
                "https://example.invalid/one.mp3",
                title="Episode One",
                license_name="Test fixture",
                license_url="https://example.invalid/license",
                attribution="Test fixture",
                allow_derivatives=True,
            )
            paths.normalized.write_bytes(b"audio")
            paths.background.write_bytes(b"audio")
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            with patch("podcast_dubber.webapp.probe_audio", return_value={"duration": 2.0}):
                with self.assertRaisesRegex(WorkflowError, "dialogue-reference.wav"):
                    registry._validate_resume_audio(paths)

    def test_historical_paused_job_can_be_loaded_after_restart(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            init_job(
                root,
                "historical-test",
                "https://example.invalid/one.mp3",
                title="Historical Episode",
                license_name="Test fixture",
                license_url="https://example.invalid/license",
                attribution="Test fixture",
                allow_derivatives=True,
            )
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            state = registry.get("historical-test")
            self.assertEqual(state["status"], "paused")
            self.assertEqual(state["title"], "Historical Episode")

    def test_historical_separated_job_restores_transcription_checkpoint(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            paths = init_job(
                root,
                "historical-separated",
                "https://example.invalid/one.mp3",
                title="Separated Episode",
                license_name="Test fixture",
                license_url="https://example.invalid/license",
                attribution="Test fixture",
                allow_derivatives=True,
            )
            manifest = json.loads(paths.manifest.read_text(encoding="utf-8"))
            manifest["status"]["prepared_at"] = "2026-07-28T10:00:00+00:00"
            manifest["status"]["separated_at"] = "2026-07-28T10:01:00+00:00"
            atomic_write_json(paths.manifest, manifest)
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            state = registry.get("historical-separated")
            self.assertEqual(state["status"], "paused")
            self.assertEqual(state["progress"], 38)
            self.assertEqual(state["stage_progress"]["stage"], "transcribe")
            self.assertIn("英文转写", state["message"])

    def test_resume_pipeline_starts_at_transcription_after_separation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            paths = init_job(
                root,
                "resume-pipeline",
                "https://example.invalid/one.mp3",
                title="Episode One",
                license_name="Test fixture",
                license_url="https://example.invalid/license",
                attribution="Test fixture",
                allow_derivatives=True,
            )
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            registry._jobs[paths.job_id] = {
                "job_id": paths.job_id,
                "events": [],
                "progress": 22,
                "updated_at": 0,
            }

            def fake_transcribe(_paths, **_kwargs):
                atomic_write_json(
                    _paths.transcript,
                    {
                        "prosody_analysis": {},
                        "segments": [{"start": 0, "end": 1, "text": "Hello"}],
                    },
                )

            def fake_translate(_paths, **_kwargs):
                atomic_write_json(_paths.translation, {"segments": []})

            with patch("podcast_dubber.webapp.transcribe", side_effect=fake_transcribe) as transcribe_call, patch(
                "podcast_dubber.webapp.translate", side_effect=fake_translate
            ), patch("podcast_dubber.webapp.recommend_qwen_voices", return_value=("longanlingxin",)), patch(
                "podcast_dubber.webapp.synthesize"
            ), patch("podcast_dubber.webapp.align"), patch(
                "podcast_dubber.webapp.normalize_dialogue"
            ), patch("podcast_dubber.webapp.mix"):
                registry._continue_pipeline(
                    paths.job_id,
                    paths,
                    {
                        "translation_provider": "deepseek",
                        "translation_model": "deepseek-v4-flash",
                        "voice_ids": ["auto"],
                        "background_volume": 0.95,
                        "voice_volume": 1.1,
                        "limiter": 0.95,
                    },
                )
            transcribe_call.assert_called_once()
            self.assertEqual(transcribe_call.call_args.args[0], paths)
            self.assertTrue(callable(transcribe_call.call_args.kwargs["progress_callback"]))

    def test_live_job_get_derives_segment_progress_from_artifacts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            paths = init_job(
                root,
                "artifact-progress",
                "https://example.invalid/one.mp3",
                title="Episode One",
                license_name="Test fixture",
                license_url="https://example.invalid/license",
                attribution="Test fixture",
                allow_derivatives=True,
            )
            atomic_write_json(
                paths.translation,
                {
                    "segments": [
                        {"id": "seg-0001"},
                        {"id": "seg-0002"},
                        {"id": "seg-0003"},
                    ]
                },
            )
            paths.tts_dir.mkdir()
            (paths.tts_dir / "seg-0001.wav").write_bytes(b"one")
            (paths.tts_dir / "seg-0002.wav").write_bytes(b"two")
            registry = JobRegistry(root, SettingsStore(root, self.FakeKeychain()))
            registry._jobs[paths.job_id] = {
                "job_id": paths.job_id,
                "title": "Episode One",
                "status": "running",
                "progress": 74,
                "message": "正在配音",
                "events": [],
                "updated_at": 0,
            }
            state = registry.get(paths.job_id)
            self.assertEqual(state["stage_progress"]["stage"], "synthesize")
            self.assertEqual(state["stage_progress"]["current"], 2)
            self.assertEqual(state["stage_progress"]["total"], 3)
            self.assertGreaterEqual(state["progress"], 74)

    def test_settings_keep_secrets_out_of_json_and_support_keychain(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            fake = self.FakeKeychain()
            settings = SettingsStore(root, fake)
            public = settings.save(
                {
                    "preferences": {
                        "translation_provider": "deepseek",
                        "translation_model": "deepseek-v4-pro",
                        "qwen_host": "workspace.cn-beijing.maas.aliyuncs.com",
                    },
                    "qwen_api_key": "qwen-secret",
                    "deepseek_api_key": "deepseek-secret",
                    "save_to_keychain": True,
                }
            )
            self.assertEqual(public["keys"]["qwen"]["storage"], "keychain")
            self.assertEqual(fake.values[KEYCHAIN_SERVICES["deepseek"]], "deepseek-secret")
            saved_text = settings.path.read_text(encoding="utf-8")
            self.assertNotIn("qwen-secret", saved_text)
            self.assertNotIn("deepseek-secret", json.dumps(public))
            cleared = settings.save({"clear_qwen_key": True, "clear_deepseek_key": True})
            self.assertFalse(cleared["keys"]["qwen"]["configured"])

    def test_settings_validate_speaker_diarization_preferences(self):
        with TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory), self.FakeKeychain())
            public = settings.save(
                {
                    "preferences": {
                        "speaker_diarization_enabled": True,
                        "speaker_identity_enabled": True,
                        "expected_speakers": 3,
                    }
                }
            )
            self.assertTrue(public["speaker_diarization_enabled"])
            self.assertTrue(public["speaker_identity_enabled"])
            self.assertEqual(public["expected_speakers"], 3)
            with self.assertRaisesRegex(WorkflowError, "2 到 100"):
                settings.save({"preferences": {"expected_speakers": 1}})
            with self.assertRaisesRegex(WorkflowError, "跨期声纹"):
                settings.save({"preferences": {"speaker_identity_enabled": "yes"}})

    def test_connection_result_does_not_echo_key(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"choices":[]}'

        with patch("podcast_dubber.webapp.urllib.request.urlopen", return_value=FakeResponse()):
            result = check_provider_connection(
                "deepseek",
                "dummy-secret",
                "https://api.deepseek.com",
                "deepseek-v4-flash",
            )
        self.assertTrue(result["ok"])
        self.assertNotIn("dummy-secret", json.dumps(result))

    def test_local_server_serves_health_and_html(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            server = create_server(root, port=0)
            paths = init_job(
                root,
                "download-name",
                "https://example.invalid/one.mp3",
                title="第一集：开始",
                license_name="Test fixture",
                license_url="https://example.invalid/license",
                attribution="Test fixture",
                allow_derivatives=True,
            )
            manifest = json.loads(paths.manifest.read_text(encoding="utf-8"))
            manifest["podcast"] = {
                "title": "示例播客",
                "feed_url": "https://example.com/feed.xml",
            }
            atomic_write_json(paths.manifest, manifest)
            paths.final_mp3.write_bytes(b"test-mp3")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health") as response:
                    health = json.loads(response.read())
                self.assertIn("voice_catalog", health)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as response:
                    html = response.read().decode("utf-8")
                self.assertIn("回声译制台", html)
                self.assertIn("Content-Security-Policy", response.headers)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/feeds") as response:
                    self.assertIn("feeds", json.loads(response.read()))
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/media/download-name/dub.zh-CN.mp3"
                ) as response:
                    self.assertIn("%E7%AC%AC%E4%B8%80%E9%9B%86", response.headers["Content-Disposition"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
