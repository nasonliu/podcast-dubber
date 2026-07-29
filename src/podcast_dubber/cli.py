from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable

from .core import JobPaths, WorkflowError, validate_job_id
from .pipeline import (
    align,
    analyze_prosody,
    init_job,
    job_status,
    mix,
    normalize_dialogue,
    prepare,
    separate,
    synthesize,
    transcribe,
    translate,
)


def add_job_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("job_id", type=validate_job_id)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="podcast-dubber",
        description="Rights-aware English podcast to Mandarin dubbing workflow",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="project root containing work/ and outputs/ (default: current directory)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    command = sub.add_parser("init", help="create a licensed dubbing job")
    add_job_argument(command)
    command.add_argument("--source", required=True)
    command.add_argument("--title", required=True)
    command.add_argument("--license-name", required=True)
    command.add_argument("--license-url", required=True)
    command.add_argument("--attribution", required=True)
    command.add_argument("--allow-derivatives", action="store_true", required=True)

    command = sub.add_parser("prepare", help="download/copy and normalize source audio")
    add_job_argument(command)

    command = sub.add_parser("separate", help="separate original dialogue from background/effects")
    add_job_argument(command)
    command.add_argument(
        "--mode",
        choices=("auto", "demucs", "center-cancel", "frequency-gate", "silence", "passthrough"),
        default="auto",
    )
    command.add_argument("--allow-original-speech", action="store_true")

    command = sub.add_parser("transcribe", help="create a speaker-aware English timeline")
    add_job_argument(command)
    command.add_argument("--manual-timeline", type=Path)
    command.add_argument("--model", default="fun-asr")
    command.add_argument(
        "--no-speaker-diarization",
        action="store_false",
        dest="diarization_enabled",
        help="disable automatic speaker separation",
    )
    command.set_defaults(diarization_enabled=True)
    command.add_argument("--speaker-count", type=int, help="expected number of speakers (2-100)")

    command = sub.add_parser("analyze", help="add non-biometric delivery cues to the timeline")
    add_job_argument(command)

    command = sub.add_parser("translate", help="translate the timeline into duration-aware Mandarin")
    add_job_argument(command)
    command.add_argument("--manual-translation", type=Path)
    command.add_argument("--provider", choices=("qwen", "deepseek"), default="qwen")
    command.add_argument("--model")

    command = sub.add_parser("synthesize", help="generate AI Mandarin speech clips")
    add_job_argument(command)
    command.add_argument("--provider", choices=("qwen", "macos"), default="qwen")
    command.add_argument("--voice", choices=("longanlingxin", "longanlufeng"))
    command.add_argument("--speech-rate", type=float, default=1.0)

    command = sub.add_parser("align", help="fit speech clips into the original timeline")
    add_job_argument(command)
    command.add_argument(
        "--fit-to-window",
        action="store_true",
        help="time-stretch clips to English windows (default keeps natural TTS speed)",
    )

    command = sub.add_parser("normalize", help="two-pass EBU R128 normalization for Mandarin dialogue")
    add_job_argument(command)
    command.add_argument("--target-lufs", type=float, default=-18.0)
    command.add_argument("--true-peak-db", type=float, default=-1.5)

    command = sub.add_parser("mix", help="mix Mandarin dialogue with original background/effects")
    add_job_argument(command)
    command.add_argument("--background-volume", type=float, default=1.0)
    command.add_argument("--voice-volume", type=float, default=1.10)
    command.add_argument("--limiter", type=float, default=0.85)
    command.add_argument("--original-ducking-level", type=float, default=0.10)
    command.add_argument("--duck-fade-seconds", type=float, default=0.35)

    command = sub.add_parser("status", help="show resumable job state")
    add_job_argument(command)

    command = sub.add_parser("serve", help="start the private local web interface")
    command.add_argument("--host", default="127.0.0.1")
    command.add_argument("--port", type=int, default=8765)

    sub.add_parser("app", help="open the local interface in a desktop window")

    command = sub.add_parser("mcp", help="start the MCP server for external agents")
    command.add_argument("--host", default="127.0.0.1")
    command.add_argument("--port", type=int, default=8767)
    command.add_argument("--path", default="/mcp")
    command.add_argument("--stdio", action="store_true")

    return parser


def _paths(args: argparse.Namespace) -> JobPaths:
    return JobPaths(args.root.resolve(), args.job_id)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            paths = init_job(
                args.root,
                args.job_id,
                args.source,
                title=args.title,
                license_name=args.license_name,
                license_url=args.license_url,
                attribution=args.attribution,
                allow_derivatives=args.allow_derivatives,
            )
            print(paths.manifest)
        elif args.command == "prepare":
            print(json.dumps(prepare(_paths(args)), ensure_ascii=False, indent=2))
        elif args.command == "separate":
            print(separate(_paths(args), args.mode, args.allow_original_speech))
        elif args.command == "transcribe":
            count = transcribe(
                _paths(args),
                args.manual_timeline,
                model=args.model,
                diarization_enabled=args.diarization_enabled,
                speaker_count=args.speaker_count,
            )
            print(f"segments={count}")
        elif args.command == "analyze":
            print(f"segments={analyze_prosody(_paths(args))}")
        elif args.command == "translate":
            print(
                f"segments={translate(_paths(args), args.manual_translation, provider=args.provider, model=args.model)}"
            )
        elif args.command == "synthesize":
            print(
                f"segments={synthesize(_paths(args), args.provider, args.voice, speech_rate=args.speech_rate)}"
            )
        elif args.command == "align":
            print(f"segments={align(_paths(args), preserve_speed=not args.fit_to_window)}")
        elif args.command == "normalize":
            print(
                normalize_dialogue(
                    _paths(args),
                    target_lufs=args.target_lufs,
                    true_peak_db=args.true_peak_db,
                )
            )
        elif args.command == "mix":
            wav, mp3 = mix(
                _paths(args),
                background_volume=args.background_volume,
                voice_volume=args.voice_volume,
                limiter=args.limiter,
                original_ducking_level=args.original_ducking_level,
                duck_fade_seconds=args.duck_fade_seconds,
            )
            print(wav)
            print(mp3)
        elif args.command == "status":
            print(json.dumps(job_status(_paths(args)), ensure_ascii=False, indent=2))
        elif args.command == "serve":
            from .webapp import serve

            serve(args.root, args.host, args.port)
        elif args.command == "app":
            from .desktop import main as desktop_main

            return desktop_main(args.root)
        elif args.command == "mcp":
            from .mcp_server import main as mcp_main

            mcp_args = [
                "--host",
                args.host,
                "--port",
                str(args.port),
                "--path",
                args.path,
                *(["--stdio"] if args.stdio else []),
            ]
            if args.root != Path.cwd():
                mcp_args = ["--root", str(args.root)] + mcp_args
            return mcp_main(mcp_args)
        else:
            parser.error(f"unknown command: {args.command}")
        return 0
    except WorkflowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
