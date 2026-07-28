"""Ensure proxy_tools (a pywebview dependency) is importable.

The proxy_tools sdist on PyPI builds an empty wheel mislabeled 0.0.0 with
modern setuptools, which pip then records as installed while the actual
module is missing. If the import fails, download the sdist and copy the
real package into site-packages.
"""

import subprocess
import sys
import sysconfig
import tarfile
import tempfile
from pathlib import Path


def main() -> None:
    try:
        import proxy_tools  # noqa: F401

        print("proxy_tools OK")
        return
    except ImportError:
        pass
    print("proxy_tools missing; vendoring from sdist")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "proxy_tools",
                "--no-deps",
                "--no-binary",
                ":all:",
                "-d",
                tmp,
            ],
            check=True,
        )
        sdist = next(Path(tmp).glob("proxy_tools-*.tar.gz"))
        with tarfile.open(sdist) as archive:
            archive.extractall(tmp, filter="data")
        package = next(Path(tmp).glob("proxy_tools-*/proxy_tools"))
        target = Path(sysconfig.get_paths()["purelib"]) / "proxy_tools"
        if target.exists():
            import shutil

            shutil.rmtree(target)
        package.rename(target)
    import proxy_tools  # noqa: F401

    print("proxy_tools vendored OK")


if __name__ == "__main__":
    main()
