"""PyInstaller entry point for the frozen Windows app."""

from podcast_dubber.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())
