import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from podcast_dubber.core import atomic_write_json, read_json
from podcast_dubber.pipeline import init_job, translate


class DeepSeekContractTests(unittest.TestCase):
    def test_deepseek_translation_uses_json_mode_without_thinking(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "work").mkdir()
            (root / "outputs").mkdir()
            paths = init_job(
                root,
                "deepseek-test",
                "https://example.invalid/podcast.mp3",
                title="Fixture",
                license_name="Fixture",
                license_url="https://example.invalid/license",
                attribution="Fixture",
                allow_derivatives=True,
            )
            atomic_write_json(
                paths.transcript,
                {
                    "segments": [
                        {
                            "id": "seg-0001",
                            "speaker": "host",
                            "start": 0,
                            "end": 2,
                            "text": "Welcome.",
                        }
                    ]
                },
            )
            response = {
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"segments":[{"id":"seg-0001","zh_text":"欢迎。",'
                                '"voice_affect":"自然","tone":"友好","pacing":"平稳",'
                                '"emotion":"愉快","pauses":"自然","emphasis":"欢迎",'
                                '"delivery":"播客"}]}'
                            )
                        }
                    }
                ]
            }
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}), patch(
                "podcast_dubber.pipeline._deepseek_json", return_value=response
            ) as request:
                self.assertEqual(
                    translate(paths, provider="deepseek", model="deepseek-v4-flash"),
                    1,
                )
            body = request.call_args.args[0]
            self.assertEqual(body["model"], "deepseek-v4-flash")
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertEqual(body["thinking"], {"type": "disabled"})
            self.assertEqual(read_json(paths.translation)["provider"], "deepseek:deepseek-v4-flash")


if __name__ == "__main__":
    unittest.main()
