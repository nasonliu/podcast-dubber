"""Local IndexTTS2 inference server for voice-cloned synthesis.

Runs in the dedicated clone environment (see tools/setup_local_tts.ps1):

    .venv-tts\\Scripts\\python tools\\local_tts_server.py

Model weights are expected at models/IndexTTS-2 (override with the
INDEXTTS2_MODEL_DIR environment variable). Listens on 127.0.0.1:9880 and is
only reachable from this machine. GPU inference is serialized with a lock.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = Path(os.environ.get("INDEXTTS2_MODEL_DIR", str(ROOT / "models" / "IndexTTS-2")))
VENDOR = ROOT / "vendor" / "index-tts"
if str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

# Auxiliary models (w2v-bert etc.): fetch via ModelScope by default on this
# machine (direct HuggingFace access is unreliable here); override by setting
# USE_MODELSCOPE=false / HF_ENDPOINT explicitly.
os.environ.setdefault("USE_MODELSCOPE", "true")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

HOST = "127.0.0.1"
PORT = int(os.environ.get("LOCAL_TTS_PORT", "9880"))
MAX_BODY = 64 * 1024

_tts = None
_infer_lock = threading.Lock()


def load_model():
    global _tts
    if _tts is None:
        if not (MODEL_DIR / "config.yaml").is_file():
            raise SystemExit(
                f"找不到 IndexTTS2 模型权重：{MODEL_DIR}\n"
                "请先运行 tools\\setup_local_tts.ps1 下载模型。"
            )
        from indextts.infer_v2 import IndexTTS2

        print(f"正在加载 IndexTTS2（{MODEL_DIR}）…", flush=True)
        _tts = IndexTTS2(
            cfg_path=str(MODEL_DIR / "config.yaml"),
            model_dir=str(MODEL_DIR),
            use_fp16=True,
            use_cuda_kernel=False,
            use_deepspeed=False,
        )
        print("IndexTTS2 已就绪", flush=True)
    return _tts


def _resample_48k(source: Path, destination: Path) -> None:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(destination),
        ],
        check=True,
        creationflags=flags,
    )


class Handler(BaseHTTPRequestHandler):
    def _json(self, value: dict, status: int = 200) -> None:
        payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._json({"ready": _tts is not None, "model_dir": str(MODEL_DIR)})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/synthesize":
            self._json({"error": "not found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_BODY:
            self._json({"error": "invalid request length"}, 400)
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json({"error": "invalid JSON"}, 400)
            return
        text = str(body.get("text", "")).strip()
        ref_audio = Path(str(body.get("ref_audio", "")))
        out_path = Path(str(body.get("out_path", "")))
        emo_text = str(body.get("emo_text", "")).strip()[:100]
        if not text:
            self._json({"error": "text is required"}, 400)
            return
        if not ref_audio.is_file():
            self._json({"error": f"ref_audio not found: {ref_audio}"}, 400)
            return
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix="indextts-", suffix=".wav", dir=str(out_path.parent))
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            kwargs: dict = {}
            if emo_text:
                kwargs = {"use_emo_text": True, "emo_text": emo_text}
            with _infer_lock:
                load_model().infer(
                    spk_audio_prompt=str(ref_audio),
                    text=text,
                    output_path=str(tmp),
                    **kwargs,
                )
            _resample_48k(tmp, out_path)
            self._json({"ok": True})
        except Exception as exc:  # model errors must reach the caller
            import traceback

            traceback.print_exc()
            self._json({"error": str(exc)}, 500)
        finally:
            tmp.unlink(missing_ok=True)

    def log_message(self, format: str, *args) -> None:
        print(f"[local-tts] {format % args}", flush=True)


def main() -> None:
    load_model()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"本机声音克隆服务: http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
