"""Command-line interface: the `hn-lab` command.

Exit codes: 0 when everything worked, 1 when something could not be collected,
2 for wrong usage. There is no scheduler, so the terminal is the alert.
"""

import argparse
import sys
import tomllib
from pathlib import Path
from typing import NoReturn

from hn_data_lab.hiring import (
    ThreadResult,
    ThreadsNotFoundError,
    collect_threads,
    find_hiring_threads,
)
from hn_data_lab.hn_client import HNClient, HNFetchError

PROJECT_NAME = "hn-data-lab"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hn-lab",
        description="Command-line interface of the Hacker News data lab.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    backfill = commands.add_parser(
        "backfill",
        help='collect the latest "Who is hiring?" threads',
        description='Collect the latest "Ask HN: Who is hiring?" threads, with every '
        "level of comments. Running it again stores only what changed.",
    )
    backfill.add_argument(
        "--threads",
        type=positive_int,
        default=12,
        metavar="N",
        help="how many threads, from the newest (default: %(default)s)",
    )
    backfill.add_argument(
        "--raw-dir",
        type=Path,
        metavar="DIR",
        help="where the raw is stored (default: data/raw in the project root)",
    )
    backfill.set_defaults(run=_backfill)

    args = parser.parse_args(argv)
    return args.run(args)


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _backfill(args: argparse.Namespace) -> int:
    raw_dir = args.raw_dir or _project_raw_dir()
    results: list[ThreadResult] = []
    with HNClient() as client:
        try:
            thread_ids = find_hiring_threads(client, args.threads)
        except (HNFetchError, ThreadsNotFoundError) as error:
            print(f"hn-lab: nothing collected: {error}", file=sys.stderr)
            return 1
        print(f"Collecting {len(thread_ids)} thread(s) into {raw_dir}")
        for result in collect_threads(client, raw_dir, thread_ids):
            results.append(result)
            print(
                f"{result.thread_id}  {result.title}  "
                f"first level {result.first_level}/{result.kids}, "
                f"fetched {result.fetched}, written {result.written}, "
                f"failed {len(result.failed)}",
                flush=True,
            )
    _print_summary(thread_ids, results)
    return 1 if any(result.failed for result in results) else 0


def _print_summary(thread_ids: list[int], results: list[ThreadResult]) -> None:
    failed = [item_id for result in results for item_id in result.failed]
    print("\nRun summary")
    print(f"  fetched: {sum(result.fetched for result in results)}")
    print(f"  written: {sum(result.written for result in results)}")
    print(f"  unchanged: {sum(result.unchanged for result in results)}")
    print(f"  failed: {len(failed)}{_id_list(failed)}")
    if results[-1].stopped:
        missing = thread_ids[len(results) - 1 :]  # the one it stopped in included
        print(f"  not completed: {', '.join(map(str, missing))}")
        print("Stopped early: too many failures, the API may be down.")
    if failed:
        print("Run the same command again to collect what is missing.")


def _id_list(item_ids: list[int]) -> str:
    return f" ({', '.join(map(str, item_ids))})" if item_ids else ""


def _project_raw_dir() -> Path:
    """data/raw in the project root, whatever subfolder the command runs from."""
    cwd = Path.cwd()
    for folder in (cwd, *cwd.parents):
        if _is_project_root(folder):
            break
    else:
        _refuse(f"{cwd} is not inside the {PROJECT_NAME} project: use --raw-dir")
    # In a linked worktree, .git is a file that points to the main checkout.
    if (folder / ".git").is_file():
        _refuse(
            f"{folder} is a git worktree, and its data/raw would be deleted with it:"
            " run from the main checkout or use --raw-dir"
        )
    return folder / "data" / "raw"


def _is_project_root(folder: Path) -> bool:
    pyproject = folder / "pyproject.toml"
    if not pyproject.is_file():
        return False
    project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
    return project.get("name") == PROJECT_NAME


def _refuse(message: str) -> NoReturn:
    print(f"hn-lab: error: {message}", file=sys.stderr)
    raise SystemExit(2)
