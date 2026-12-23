"""Command-line interface: the `hn-lab` command.

Exit codes: 0 when everything worked, 1 when something could not be collected,
2 for wrong usage. There is no scheduler, so the terminal is the alert.
"""

import argparse
import sys
import tomllib
from collections.abc import Collection
from pathlib import Path
from typing import NoReturn

from hn_data_lab.hiring import (
    ThreadResult,
    ThreadsNotFoundError,
    collect_threads,
    find_hiring_threads,
)
from hn_data_lab.hn_client import HNClient, HNFetchError
from hn_data_lab.new_stories import (
    CURSOR_NAME,
    Cursor,
    DamagedCursorError,
    StoriesResult,
    collect_new_stories,
    load_cursor,
    save_cursor,
)
from hn_data_lab.run_log import LOG_NAME, RunReport, log_run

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
    _add_raw_dir(backfill)
    backfill.set_defaults(run=_backfill)

    daily = commands.add_parser(
        "daily",
        help="collect the stories created since the last run",
        description="Collect the stories created since the last run. Days without a "
        "run are recovered by the next one.",
    )
    daily.add_argument(
        "--init",
        action="store_true",
        help="first run only: mark now as the start of the collection and exit",
    )
    _add_raw_dir(daily)
    daily.set_defaults(run=_daily)

    args = parser.parse_args(argv)
    return args.run(args)


def _add_raw_dir(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--raw-dir",
        type=Path,
        metavar="DIR",
        help="where the raw is stored (default: data/raw in the project root)",
    )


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
    _print_counts(
        fetched=sum(result.fetched for result in results),
        written=sum(result.written for result in results),
        unchanged=sum(result.unchanged for result in results),
        failed=failed,
    )
    if results[-1].stopped:
        missing = thread_ids[len(results) - 1 :]  # the one it stopped in included
        print(f"  not completed: {', '.join(map(str, missing))}")
        print("Stopped early: too many failures, the API may be down.")
    if failed:
        print("Run the same command again to collect what is missing.")


def _daily(args: argparse.Namespace) -> int:
    raw_dir = args.raw_dir or _project_raw_dir()
    if args.init:
        raw_dir.mkdir(parents=True, exist_ok=True)
    elif not raw_dir.is_dir():
        _refuse(_no_cursor(raw_dir))  # not logged: there is no folder to log in

    cursor, refusal = None, None
    try:
        cursor = load_cursor(raw_dir)
    except DamagedCursorError as error:
        refusal = f"{error}. {_how_to_recover(raw_dir)}"
    else:
        if args.init and cursor:
            refusal = (
                f"{raw_dir / CURSOR_NAME} already exists: starting over would skip "
                f"what was created since item {cursor.last_id}"
            )
        elif not args.init and not cursor:
            refusal = _no_cursor(raw_dir)

    command = "daily --init" if args.init else "daily"
    with log_run(raw_dir, command, cursor) as report:
        if refusal:
            report.outcome, report.exit_code, report.error = "refused", 2, refusal
            _refuse(refusal)
        try:
            with HNClient() as client:
                if cursor:
                    _collect_new_stories(client, raw_dir, cursor, report)
                else:
                    _start_cursor(client, raw_dir, report)
        except HNFetchError as error:  # from maxitem: without it there is no interval
            print(f"hn-lab: nothing collected: {error}", file=sys.stderr)
            report.outcome, report.exit_code, report.error = "stopped", 1, str(error)
    return report.exit_code


def _start_cursor(client: HNClient, raw_dir: Path, report: RunReport) -> None:
    report.cursor = Cursor(client.fetch_max_item())
    save_cursor(raw_dir, report.cursor)
    print(f"Collection starts after item {report.cursor.last_id}, in {raw_dir}")
    report.outcome, report.exit_code = "ok", 0


def _collect_new_stories(
    client: HNClient, raw_dir: Path, start: Cursor, report: RunReport
) -> None:
    print(f"Collecting what was created since item {start.last_id} into {raw_dir}")
    results: list[StoriesResult] = []
    failed: dict[int, str] = {}
    for result in collect_new_stories(client, raw_dir, start):
        results.append(result)
        failed |= {item_id: str(error) for item_id, error in result.failed.items()}
        # Reported at every write, so a crash still tells how far the run got.
        report.cursor = result.cursor
        report.new_stories = {
            "fetched": sum(result.fetched for result in results),
            "written": sum(result.written for result in results),
            "unchanged": sum(result.unchanged for result in results),
            "failed": failed,
        }
        print(
            f"up to {result.cursor.last_id}  fetched {result.fetched}, "
            f"written {result.written}, failed {len(result.failed)}",
            flush=True,
        )

    _print_counts(**report.new_stories)
    print(f"  cursor: {start.last_id} -> {report.cursor.last_id}")
    if results[-1].stopped:
        print("Stopped early: too many failures, the API may be down.")
    if failed:
        print("Run the same command again to collect what is missing.")
        report.outcome = "stopped" if results[-1].stopped else "failures"
        report.exit_code = 1
    else:
        report.outcome, report.exit_code = "ok", 0


def _no_cursor(raw_dir: Path) -> str:
    return (
        f"{raw_dir / CURSOR_NAME} does not exist. If this is the first run, use "
        f"`hn-lab daily --init`. If not, that would skip what was created since the "
        f"last run. {_how_to_recover(raw_dir)}"
    )


def _how_to_recover(raw_dir: Path) -> str:
    return f"Restore its copy, or the last cursor in {raw_dir / LOG_NAME}"


def _print_counts(
    *, fetched: int, written: int, unchanged: int, failed: Collection[int]
) -> None:
    print("\nRun summary")
    print(f"  fetched: {fetched}")
    print(f"  written: {written}")
    print(f"  unchanged: {unchanged}")
    print(f"  failed: {len(failed)}{_id_list(failed)}")


def _id_list(item_ids: Collection[int]) -> str:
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
