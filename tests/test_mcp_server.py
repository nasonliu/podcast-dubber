import tempfile
import unittest
from pathlib import Path

from podcast_dubber.core import WorkflowError
from podcast_dubber.mcp_server import resolve_voice
from podcast_dubber.voices import SpeakerVoiceStore


class ResolveVoiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.voices = SpeakerVoiceStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults_per_role(self):
        self.assertEqual(resolve_voice("", self.voices, role="host"), {"kind": "system", "voice": "longanlingxin"})
        self.assertEqual(resolve_voice("", self.voices, role="guest"), {"kind": "system", "voice": "longanlufeng"})

    def test_explicit_system(self):
        self.assertEqual(
            resolve_voice("system:longanlufeng", self.voices, role="host"),
            {"kind": "system", "voice": "longanlufeng"},
        )

    def test_bare_system_id(self):
        self.assertEqual(
            resolve_voice("longanlingxin", self.voices, role="host"),
            {"kind": "system", "voice": "longanlingxin"},
        )

    def test_qwen_clone(self):
        self.assertEqual(
            resolve_voice("qwen-clone:vc-123", self.voices, role="host"),
            {"kind": "qwen-clone", "voice": "vc-123"},
        )

    def test_local_clone(self):
        self.assertEqual(
            resolve_voice("local-clone:C:/refs/me.wav", self.voices, role="host"),
            {"kind": "local-clone", "ref_audio": "C:/refs/me.wav"},
        )

    def test_voiceprint_resolves_from_store(self):
        self.voices.set_speaker_entry(
            "user-voiceprints",
            "我的声纹",
            "person-001",
            {"kind": "qwen-clone", "voice": "vc-abc", "label": "小王"},
        )
        self.assertEqual(
            resolve_voice("voiceprint:person-001", self.voices, role="host"),
            {"kind": "qwen-clone", "voice": "vc-abc"},
        )

    def test_voiceprint_missing(self):
        with self.assertRaises(WorkflowError):
            resolve_voice("voiceprint:person-999", self.voices, role="host")

    def test_invalid_spec(self):
        with self.assertRaises(WorkflowError):
            resolve_voice("weird stuff!!", self.voices, role="host")


if __name__ == "__main__":
    unittest.main()
