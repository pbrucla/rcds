from pathlib import Path
from sys import exit
from typing import List, Set

import click

from rcds.check import check_challenge
from rcds.errors import ValidationError
from rcds.project.config import load_config
from rcds.util import SUPPORTED_EXTENSIONS, find_files

EXIT_LEAK = 1
EXIT_ERROR = 2


def _escape(text: str) -> str:
    """
    Escape text from untrusted sources (e.g. file names in an archive), so that it
    can't add lines to the output, control the terminal, or run GitHub Actions
    workflow commands
    """
    text = "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode() for c in text
    )
    return text.replace("##[", "##\\[")


def _fail(message: str) -> None:
    click.echo(f"Error: {_escape(message)}", err=True)
    exit(EXIT_ERROR)


@click.command()
@click.option(
    "--challenge-dir",
    "-c",
    default=[],
    multiple=True,
    help="Only check challenges in a specified subdirectory. Can be specified multiple times.",
)
def check(challenge_dir: List[str]) -> None:
    """
    Check that no flags are in files given to competitors.

    Does not need Docker or any credentials, and is safe to run on untrusted
    challenges.

    Exits with 1 if a flag was found, or 2 if something could not be checked.
    """
    try:
        project_file = find_files(["rcds"], SUPPORTED_EXTENSIONS, recurse=True)["rcds"]
    except KeyError:
        _fail("Could not find project root!")
    root = project_file.parent.resolve()
    try:
        project_config = load_config(project_file)
    except ValidationError:
        _fail(f"{project_file.name} does not match the schema")
    except Exception as e:
        _fail(f"{project_file.name} could not be loaded ({type(e).__name__})")

    scan_paths = [Path(p).resolve() for p in challenge_dir] or [root]
    config_files: Set[Path] = set()
    for path in scan_paths:
        if not path.is_relative_to(root):
            _fail(f'Challenge dir "{path}" is not inside project root')
        if not path.is_dir():
            _fail(f'Challenge dir "{path}" does not exist')
        for ext in SUPPORTED_EXTENSIONS:
            config_files |= set(path.rglob(f"challenge.{ext}"))
    if not config_files:
        _fail("No challenges found")

    leaked = failed = 0
    for config_file in sorted(config_files):
        report = check_challenge(config_file, root, project_config)
        if report.leaks:
            status = "FAIL"
            leaked += 1
        elif report.errors:
            status = "ERROR"
        else:
            status = "OK"
        failed += bool(report.errors)

        click.echo(f"{status} {_escape(str(config_file.parent.relative_to(root)))}")
        for prefix, messages in (
            ("flag found in", report.leaks),
            ("could not check:", report.errors),
            ("warning:", report.warnings),
            ("note:", report.notices),
        ):
            for message in messages:
                click.echo(f"  {prefix} {_escape(message)}")

    click.echo(
        f"\nChecked {len(config_files)} challenge(s): {leaked} with the flag in files"
        f" given to competitors, {failed} that could not be fully checked"
    )
    if leaked:
        click.echo(
            "If a flag is there on purpose, set `allowFlag: true` on its `provide`"
            " entry in the challenge config."
        )
        exit(EXIT_LEAK)
    if failed:
        exit(EXIT_ERROR)
