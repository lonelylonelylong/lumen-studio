"""Lumen Studio entry point: python3 -m lumen [--open]"""
import sys

from .server import serve


def main() -> None:
    serve(open_browser="--open" in sys.argv)


if __name__ == "__main__":
    main()
