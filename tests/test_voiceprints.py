import math
import tempfile
import unittest
from pathlib import Path

from podcast_dubber.core import WorkflowError
from podcast_dubber.voiceprints import cluster_embeddings, merge_clusters
from podcast_dubber.voices import SpeakerIdentityStore, SpeakerVoiceStore


def _vec(angle_a: float, angle_b: float = 0.0):
    return [math.cos(angle_a) * math.cos(angle_b), math.sin(angle_a) * math.cos(angle_b), math.sin(angle_b)]


class ClusterTests(unittest.TestCase):
    def test_two_distinct_speakers(self):
        items = [
            ("a1", 10.0, _vec(0.0)),
            ("a2", 8.0, _vec(0.05)),
            ("b1", 12.0, _vec(2.0)),
            ("b2", 6.0, _vec(2.05)),
        ]
        clusters = cluster_embeddings(items, threshold=0.6)
        self.assertEqual(len(clusters), 2)
        members = {frozenset(c["members"]) for c in clusters}
        self.assertEqual(members, {frozenset({"a1", "a2"}), frozenset({"b1", "b2"})})
        self.assertEqual(clusters[0]["weight"], 18.0)  # heavier cluster first

    def test_same_voice_one_cluster(self):
        items = [("a", 5.0, _vec(0.0)), ("b", 5.0, _vec(0.02))]
        self.assertEqual(len(cluster_embeddings(items, threshold=0.6)), 1)

    def test_orthogonal_voices_split(self):
        items = [("a", 5.0, _vec(0.0)), ("b", 5.0, _vec(math.pi / 2))]
        self.assertEqual(len(cluster_embeddings(items, threshold=0.6)), 2)

    def test_merge_collapses_same_person_splits(self):
        clusters = [
            {"members": ["a"], "weight": 100.0, "center": _vec(0.0)},
            {"members": ["b"], "weight": 10.0, "center": _vec(0.03)},
            {"members": ["c"], "weight": 50.0, "center": _vec(2.0)},
        ]
        merged = merge_clusters(clusters, merge_threshold=0.72)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["weight"], 110.0)
        self.assertEqual(set(merged[0]["members"]), {"a", "b"})

    def test_merge_keeps_distinct_people(self):
        clusters = [
            {"members": ["a"], "weight": 100.0, "center": _vec(0.0)},
            {"members": ["c"], "weight": 50.0, "center": _vec(2.0)},
        ]
        self.assertEqual(len(merge_clusters(clusters, merge_threshold=0.72)), 2)


class IdentityStoreMethodTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_rename_delete_identity(self):
        store = SpeakerIdentityStore(self.root)
        created = store.add_identity("user-voiceprints", "我的声纹", "小王", [1.0, 0.0, 0.0])
        identity_id = created["identity_id"]
        self.assertEqual(identity_id, "person-001")

        store.rename_identity("user-voiceprints", identity_id, "小王同学")
        feeds = store.public_feeds()
        self.assertEqual(
            feeds["user-voiceprints"]["identities"][identity_id]["label"], "小王同学"
        )

        store.delete_identity("user-voiceprints", identity_id)
        self.assertEqual(store.public_feeds()["user-voiceprints"]["identities"], {})

    def test_rename_missing_raises(self):
        store = SpeakerIdentityStore(self.root)
        with self.assertRaises(WorkflowError):
            store.rename_identity("user-voiceprints", "person-999", "x")

    def test_add_identity_rejects_long_label(self):
        store = SpeakerIdentityStore(self.root)
        with self.assertRaises(WorkflowError):
            store.add_identity("user-voiceprints", "我的声纹", "x" * 61, [1.0, 0.0])

    def test_second_identity_increments_id(self):
        store = SpeakerIdentityStore(self.root)
        first = store.add_identity("user-voiceprints", "我的声纹", "甲", [1.0, 0.0])
        second = store.add_identity("user-voiceprints", "我的声纹", "乙", [0.0, 1.0])
        self.assertEqual(second["identity_id"], "person-002")
        store.delete_identity("user-voiceprints", first["identity_id"])
        third = store.add_identity("user-voiceprints", "我的声纹", "丙", [0.0, 0.0, 1.0])
        self.assertEqual(third["identity_id"], "person-003")

    def test_voice_store_delete_entry(self):
        voices = SpeakerVoiceStore(self.root)
        voices.set_speaker_entry(
            "user-voiceprints", "我的声纹", "person-001", {"kind": "local-clone", "voice": "", "label": "x"}
        )
        self.assertIsNotNone(voices.speaker_entry("user-voiceprints", "person-001"))
        voices.delete_speaker_entry("user-voiceprints", "person-001")
        self.assertIsNone(voices.speaker_entry("user-voiceprints", "person-001"))


if __name__ == "__main__":
    unittest.main()
