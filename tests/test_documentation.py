import re
import unittest
from pathlib import Path
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
REQUIRED_FILES = (
    "README.md",
    "README.en.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "docs/README.md",
    "docs/installation.md",
    "docs/configuration.md",
    "docs/web-interface.md",
    "docs/cli-reference.md",
    "docs/architecture.md",
    "docs/troubleshooting.md",
    "docs/privacy-and-rights.md",
)
CLI_COMMANDS = (
    "init",
    "prepare",
    "separate",
    "transcribe",
    "analyze",
    "translate",
    "synthesize",
    "align",
    "normalize",
    "mix",
    "status",
    "serve",
    "app",
)


class DocumentationTests(unittest.TestCase):
    def test_release_document_set_exists(self):
        missing = [name for name in REQUIRED_FILES if not (ROOT / name).is_file()]
        self.assertEqual(missing, [])

    def test_local_markdown_links_resolve(self):
        failures = []
        for path in ROOT.rglob("*.md"):
            if any(
                part
                in {
                    ".git",
                    ".pytest_cache",
                    ".venv",
                    ".venv-tts",
                    "vendor",
                    "models",
                    "build",
                    "dist",
                    "node_modules",
                    "work",
                    "outputs",
                }
                for part in path.parts
            ):
                continue
            text = path.read_text(encoding="utf-8")
            for target in re.findall(r"!?(?:\[[^\]]*\])\(([^)]+)\)", text):
                target = target.strip().split()[0].strip("<>")
                if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                    continue
                relative = unquote(target.split("#", 1)[0])
                if relative and not (path.parent / relative).resolve().exists():
                    failures.append(f"{path.relative_to(ROOT)} -> {target}")
        self.assertEqual(failures, [])

    def test_readmes_link_to_each_other(self):
        chinese = (ROOT / "README.md").read_text(encoding="utf-8")
        english = (ROOT / "README.en.md").read_text(encoding="utf-8")
        self.assertIn("README.en.md", chinese)
        self.assertIn("README.md", english)

    def test_cli_reference_covers_every_subcommand(self):
        reference = (ROOT / "docs/cli-reference.md").read_text(encoding="utf-8")
        missing = [command for command in CLI_COMMANDS if f"`{command}`" not in reference]
        self.assertEqual(missing, [])

    def test_public_text_contains_no_real_credentials_or_private_host(self):
        patterns = {
            "API key": re.compile(r"(?:sk-ws-|sk-)[A-Za-z0-9._-]{20,}"),
            "workspace host": re.compile(
                r"ws-[a-z0-9]+\.cn-beijing\.maas\.aliyuncs\.com", re.IGNORECASE
            ),
            "private key": re.compile(
                r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
            ),
            "GitHub token": re.compile(r"gh[opusr]_[A-Za-z0-9_]{20,}"),
        }
        failures = []
        candidates = [ROOT / name for name in REQUIRED_FILES if (ROOT / name).is_file()]
        candidates.extend((ROOT / name) for name in (".env.example", "pyproject.toml"))
        for path in candidates:
            text = path.read_text(encoding="utf-8")
            for label, pattern in patterns.items():
                if pattern.search(text):
                    failures.append(f"{label}: {path.relative_to(ROOT)}")
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
