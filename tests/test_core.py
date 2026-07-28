import json
import array
import math
import tempfile
import unittest
import wave
from pathlib import Path

from podcast_dubber.core import WorkflowError, atempo_filter, ensure_segment_list, validate_job_id
from podcast_dubber.pipeline import _segment_pitch_hz


class CoreTests(unittest.TestCase):
    def test_job_id_validation(self):
        self.assertEqual(validate_job_id("nasa-demo_1"), "nasa-demo_1")
        for value in ("NASA", "../escape", "-leading", "has space"):
            with self.assertRaises(WorkflowError):
                validate_job_id(value)

    def test_atempo_chains_large_factors(self):
        self.assertEqual(atempo_filter(4.0), "atempo=2.00000000,atempo=2.00000000")
        self.assertEqual(atempo_filter(0.25), "atempo=0.50000000,atempo=0.50000000")

    def test_timeline_rejects_overlap(self):
        with self.assertRaises(WorkflowError):
            ensure_segment_list(
                [
                    {"start": 0, "end": 2, "text": "one"},
                    {"start": 1, "end": 3, "text": "two"},
                ]
            )

    def test_timeline_allows_cross_speaker_overlap(self):
        segments = ensure_segment_list(
            [
                {"id": "a", "speaker": "host", "start": 0, "end": 2, "text": "one"},
                {"id": "b", "speaker": "guest", "start": 1, "end": 3, "text": "two"},
            ]
        )
        self.assertEqual(len(segments), 2)

    def test_timeline_rejects_duplicate_ids(self):
        with self.assertRaises(WorkflowError):
            ensure_segment_list(
                [
                    {"id": "same", "start": 0, "end": 1, "text": "one"},
                    {"id": "same", "start": 1, "end": 2, "text": "two"},
                ]
            )

    def test_perceived_pitch_estimator_tracks_synthetic_voice_range(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pitch.wav"
            rate = 48000
            samples = array.array(
                "h",
                [int(12000 * math.sin(2 * math.pi * 120 * index / rate)) for index in range(rate)],
            )
            with wave.open(str(path), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(rate)
                handle.writeframes(samples.tobytes())
            pitch = _segment_pitch_hz(path, 0, 1)
            self.assertIsNotNone(pitch)
            self.assertAlmostEqual(pitch, 120, delta=4)


if __name__ == "__main__":
    unittest.main()
