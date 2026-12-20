"""Command-line interface: the `hn-lab` command."""

import argparse


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="hn-lab",
        description="Command-line interface of the Hacker News data lab.",
    )
    parser.parse_args(argv)
