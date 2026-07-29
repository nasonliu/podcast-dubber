import json
import tempfile
import unittest
from pathlib import Path

from podcast_dubber.core import JobPaths, WorkflowError, atomic_write_json, run_command
from podcast_dubber.creator import (
    plan_sequence,
    produce,
    validate_role_voices,
    validate_script,
)


def _script(fmt="solo", chars=600, speakers=None, highlights=2):
    speakers = speakers or ["host"]
    base = "这是一段用于测试的中文台词，长度大约三十个字左右，"
    per_segment = max(40, chars // 6)
    text = (base * (per_segment // len(base) + 1))[:per_segment]
    segments = []
    for index in range(6):
        speaker = speakers[index % len(speakers)]
        segments.append(
            {
                "speaker": speaker,
                "text": text,
                "emotion": "自然",
                "tone": "亲切",
                "voice_affect": "自然",
                "highlight": index < highlights,
            }
        )
    return {"title": "测试节目", "segments": segments}


class ValidateScriptTests(unittest.TestCase):
    def test_valid_solo(self):
        result = validate_script(_script(chars=600), "solo", 600)
        self.assertEqual(result["title"], "测试节目")
        self.assertEqual(len(result["segments"]), 6)
        self.assertEqual(result["segments"][0]["id"], "seg-0001")
        self.assertTrue(result["segments"][0]["highlight"])

    def test_valid_dialogue(self):
        result = validate_script(_script(chars=600, speakers=["host", "guest"]), "dialogue", 600)
        self.assertEqual({s["speaker"] for s in result["segments"]}, {"host", "guest"})

    def test_unknown_speaker_rejected(self):
        with self.assertRaises(WorkflowError):
            validate_script(_script(chars=600, speakers=["host", "stranger"]), "solo", 600)

    def test_too_few_segments_rejected(self):
        data = {"title": "x", "segments": [{"speaker": "host", "text": "短"}]}
        with self.assertRaises(WorkflowError):
            validate_script(data, "solo", 600)

    def test_length_mismatch_rejected(self):
        with self.assertRaises(WorkflowError):
            validate_script(_script(chars=600), "solo", 6000)

    def test_dialogue_single_speaker_rejected(self):
        with self.assertRaises(WorkflowError):
            validate_script(_script(chars=600, speakers=["host"]), "dialogue", 600)


class ValidateRoleVoicesTests(unittest.TestCase):
    def test_system_voice(self):
        result = validate_role_voices(
            {"host": {"kind": "system", "voice": "longanlingxin"}}, "solo", clone_authorized=False
        )
        self.assertEqual(result["host"]["voice"], "longanlingxin")

    def test_clone_requires_authorization(self):
        with self.assertRaises(WorkflowError):
            validate_role_voices(
                {"host": {"kind": "qwen-clone", "voice": "vc-1"}}, "solo", clone_authorized=False
            )

    def test_local_clone_requires_existing_ref(self):
        with self.assertRaises(WorkflowError):
            validate_role_voices(
                {"host": {"kind": "local-clone", "ref_audio": "C:/nope.wav"}},
                "solo",
                clone_authorized=True,
            )

    def test_missing_role_rejected(self):
        with self.assertRaises(WorkflowError):
            validate_role_voices(
                {"host": {"kind": "system", "voice": "longanlingxin"}},
                "dialogue",
                clone_authorized=False,
            )


class PlanSequenceTests(unittest.TestCase):
    def test_structure_with_music_and_teaser(self):
        script = validate_script(_script(chars=600), "solo", 600)
        tts = Path("/tmp/tts")
        parts = plan_sequence(
            script, tts, intro_music=Path("/tmp/a.mp3"), outro_music=Path("/tmp/b.mp3"), teaser=True
        )
        self.assertEqual(parts[0]["kind"], "music")
        self.assertEqual(parts[-1]["kind"], "music")
        teaser_wavs = [p for p in parts[1:3] if p["kind"] == "wav"]
        self.assertEqual(len(teaser_wavs), 2)  # two highlight segments reused
        body_wavs = [p for p in parts if p["kind"] == "wav"]
        self.assertEqual(len(body_wavs), 2 + 6)

    def test_no_music_no_teaser(self):
        script = validate_script(_script(chars=600), "solo", 600)
        parts = plan_sequence(script, Path("/tmp/tts"), teaser=False)
        kinds = {p["kind"] for p in parts}
        self.assertEqual(kinds, {"wav", "gap"})


class ProduceTests(unittest.TestCase):
    def test_produce_episode_with_real_ffmpeg(self):
        run_command(["ffmpeg", "-version"], capture=True)  # skip early if missing
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = JobPaths(root, "create-test-episode")
            paths.tts_dir.mkdir(parents=True)
            paths.output.mkdir(parents=True)
            script = validate_script(_script(chars=600), "solo", 600)
            for seg in script["segments"]:
                run_command(
                    [
                        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5",
                        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                        str(paths.tts_dir / f"{seg['id']}.wav"),
                    ]
                )
            atomic_write_json(paths.work / "create.json", {"job_id": paths.job_id, "status": {}})
            notes_result = {
                "description": "这是一期测试节目。",
                "show_notes": "- 要点一\n- 要点二",
                "chapters": [{"segment_id": "seg-0003", "title": "中场"}],
                "tags": ["测试"],
            }
            mp3, shownotes = produce(paths, script, notes_result, teaser=True)
            self.assertTrue(mp3.is_file())
            self.assertTrue(shownotes.is_file())
            text = shownotes.read_text(encoding="utf-8")
            self.assertIn("测试节目", text)
            self.assertIn("00:00:0", text)  # chapter timestamp present
            self.assertTrue((paths.output / "DISCLOSURE.txt").is_file())


if __name__ == "__main__":
    unittest.main()
