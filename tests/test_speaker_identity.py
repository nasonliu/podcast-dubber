import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from podcast_dubber.core import atomic_write_json, read_json
from podcast_dubber.pipeline import init_job
from podcast_dubber.voices import SpeakerIdentityStore, _select_reference_segments
from podcast_dubber.webapp import JobRegistry


class SpeakerIdentityStoreTests(unittest.TestCase):
    def test_reference_selection_prefers_long_non_overlapping_speech(self):
        selected = _select_reference_segments(
            {
                "segments": [
                    {"speaker": "speaker-1", "start": 0.0, "end": 3.0, "text": "overlap"},
                    {"speaker": "speaker-2", "start": 1.0, "end": 2.0, "text": "other"},
                    {"speaker": "speaker-1", "start": 4.0, "end": 6.0, "text": "clean short"},
                    {"speaker": "speaker-1", "start": 7.0, "end": 12.0, "text": "clean long"},
                ]
            },
            "speaker-1",
            target_seconds=8.0,
        )

        self.assertEqual([(item["start"], item["end"]) for item in selected], [(7.0, 12.0), (4.0, 6.0)])

    def test_swapped_asr_labels_keep_the_same_stable_people(self):
        with TemporaryDirectory() as directory:
            store = SpeakerIdentityStore(Path(directory))
            first = store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-1",
                {
                    "speaker-1": [1.0, 0.0, 0.0],
                    "speaker-2": [0.0, 1.0, 0.0],
                },
            )
            second = store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-2",
                {
                    "speaker-1": [0.0, 1.0, 0.0],
                    "speaker-2": [1.0, 0.0, 0.0],
                },
            )

            self.assertEqual(second["speaker-1"]["identity_id"], first["speaker-2"]["identity_id"])
            self.assertEqual(second["speaker-2"]["identity_id"], first["speaker-1"]["identity_id"])
            self.assertEqual(second["speaker-1"]["status"], "matched")

    def test_ambiguous_match_creates_a_new_person_instead_of_guessing(self):
        with TemporaryDirectory() as directory:
            store = SpeakerIdentityStore(Path(directory))
            first = store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-1",
                {
                    "speaker-1": [1.0, 0.0, 0.0],
                    "speaker-2": [0.999, 0.04, 0.0],
                },
            )
            second = store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-2",
                {"speaker-9": [1.0, 0.01, 0.0]},
            )

            old_ids = {item["identity_id"] for item in first.values()}
            self.assertNotIn(second["speaker-9"]["identity_id"], old_ids)
            self.assertEqual(second["speaker-9"]["status"], "new")

    def test_one_identity_is_never_assigned_to_two_current_speakers(self):
        with TemporaryDirectory() as directory:
            store = SpeakerIdentityStore(Path(directory))
            first = store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-1",
                {"speaker-1": [1.0, 0.0, 0.0]},
            )
            second = store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-2",
                {
                    "speaker-1": [1.0, 0.0, 0.0],
                    "speaker-2": [0.99, 0.01, 0.0],
                },
            )

            original_id = first["speaker-1"]["identity_id"]
            assigned = [item["identity_id"] for item in second.values()]
            self.assertEqual(assigned.count(original_id), 1)
            self.assertEqual(len(set(assigned)), 2)

    def test_resume_reuses_the_episode_mapping_without_reclassification(self):
        with TemporaryDirectory() as directory:
            store = SpeakerIdentityStore(Path(directory))
            first = store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-1",
                {"speaker-1": [1.0, 0.0]},
            )
            resumed = store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-1",
                {"speaker-1": [0.0, 1.0]},
            )

            self.assertEqual(resumed["speaker-1"]["identity_id"], first["speaker-1"]["identity_id"])
            self.assertEqual(resumed["speaker-1"]["status"], "cached")

    def test_public_view_never_exposes_biometric_embeddings(self):
        with TemporaryDirectory() as directory:
            store = SpeakerIdentityStore(Path(directory))
            store.resolve_episode(
                "feed-1",
                "Example Show",
                "episode-1",
                {"speaker-1": [1.0, 0.0, 0.0]},
            )

            public = store.public_feeds()
            serialized = json.dumps(public)
            self.assertNotIn("embedding", serialized)
            self.assertNotIn("episodes", serialized)
            identity = next(iter(public["feed-1"]["identities"].values()))
            self.assertEqual(identity["label"], "人物 1")
            self.assertEqual(identity["sample_count"], 1)


class SpeakerIdentityIntegrationTests(unittest.TestCase):
    class FakeEmbedder:
        def __init__(self, values):
            self.values = values

        def embed(self, path):
            return self.values[path.name]

    @staticmethod
    def make_paths(root, job_id):
        paths = init_job(
            root,
            job_id,
            "https://example.com/episode.mp3",
            title=job_id,
            license_name="Test",
            license_url="https://example.com/feed.xml",
            attribution="Test",
            allow_derivatives=True,
        )
        manifest = read_json(paths.manifest)
        manifest["podcast"] = {
            "feed_url": "https://example.com/feed.xml",
            "title": "Example Show",
        }
        manifest["voice_recommendation"] = {
            "speaker_order": ["speaker-1", "speaker-2"],
        }
        atomic_write_json(paths.manifest, manifest)
        return paths

    def test_voice_assignment_follows_identity_when_asr_labels_swap(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            registry = JobRegistry(root)
            first_paths = self.make_paths(root, "episode-1")
            second_paths = self.make_paths(root, "episode-2")
            third_paths = self.make_paths(root, "episode-3")
            registry._jobs = {
                "episode-1": {"events": [], "message": "", "progress": 0, "updated_at": 0},
                "episode-2": {"events": [], "message": "", "progress": 0, "updated_at": 0},
                "episode-3": {"events": [], "message": "", "progress": 0, "updated_at": 0},
            }
            registry.speaker_embedder = self.FakeEmbedder(
                {
                    "episode-1-speaker-1.wav": [1.0, 0.0, 0.0],
                    "episode-1-speaker-2.wav": [0.0, 1.0, 0.0],
                    "episode-2-speaker-1.wav": [0.0, 1.0, 0.0],
                    "episode-2-speaker-2.wav": [1.0, 0.0, 0.0],
                    "episode-3-speaker-1.wav": [0.0, 0.0, 1.0],
                    "episode-3-speaker-2.wav": [1.0, 0.0, 0.0],
                }
            )
            config = {
                "voice_clone_mode": "off",
                "voice_ids": ["auto", "auto"],
                "speaker_identity_enabled": True,
            }

            with patch(
                "podcast_dubber.webapp.build_speaker_reference",
                side_effect=lambda paths, speaker: root / f"{paths.job_id}-{speaker}.wav",
            ):
                first, _ = registry._assign_speaker_voices(
                    "episode-1", first_paths, config, ["voice-a", "voice-b"]
                )
                second, _ = registry._assign_speaker_voices(
                    "episode-2", second_paths, config, ["voice-a", "voice-b"]
                )
                third, _ = registry._assign_speaker_voices(
                    "episode-3", third_paths, config, ["voice-a", "voice-b"]
                )

            self.assertEqual(first, {"speaker-1": "voice-a", "speaker-2": "voice-b"})
            self.assertEqual(second, {"speaker-1": "voice-b", "speaker-2": "voice-a"})
            self.assertEqual(third, {"speaker-1": "voice-b", "speaker-2": "voice-a"})
            overview = registry.voice_overview()
            serialized = json.dumps(overview)
            self.assertNotIn("embedding", serialized)
            labels = {
                info["identity_label"]
                for feed in overview.values()
                for info in feed["speakers"].values()
            }
            self.assertEqual(labels, {"人物 1", "人物 2", "人物 3"})


if __name__ == "__main__":
    unittest.main()
