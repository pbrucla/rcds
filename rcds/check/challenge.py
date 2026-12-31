"""
Checking a challenge for things that would give the flag to competitors
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import jsonschema  # type: ignore
import yaml

from ..challenge.config import apply_defaults, config_schema
from ..util import load_any
from ..util.jsonschema import DefaultValidatingDraft7Validator
from ..util.paths import PathEscapeError, resolve_within
from .matcher import FlagMatcher, Matches
from .scanner import scan_file

MAX_FLAG_FILE_SIZE = 64 * 1024

_validator = DefaultValidatingDraft7Validator(
    schema=config_schema, format_checker=jsonschema.draft7_format_checker
)


class CheckError(Exception):
    """
    Something that prevents a challenge from being checked. The message will be
    shown in CI logs, so it must not contain a flag or the contents of any file.
    """


@dataclass
class ChallengeReport:
    # The flag is visible to competitors
    leaks: List[str] = field(default_factory=list)
    # Something could not be checked
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    notices: List[str] = field(default_factory=list)


def _load_config(config_file: Path, project_config: Dict[str, Any]) -> Dict[str, Any]:
    try:
        config = load_any(config_file)
    except yaml.MarkedYAMLError as e:
        # str(e) has an excerpt of the file in it
        mark = e.problem_mark
        where = f" on line {mark.line + 1}" if mark is not None else ""
        raise CheckError(f"{config_file.name}: invalid YAML{where}") from None
    except (ValueError, yaml.YAMLError, OSError) as e:
        raise CheckError(
            f"{config_file.name}: could not be loaded ({type(e).__name__})"
        ) from None
    if not isinstance(config, dict):
        raise CheckError(f"{config_file.name}: is not an object")

    config = apply_defaults(project_config, config)
    error = next(iter(_validator.iter_errors(config)), None)
    if error is not None:
        # error.message has the invalid value in it
        key = ".".join(str(p) for p in error.absolute_path)
        if error.validator == "required":
            missing = [k for k in error.validator_value if k not in error.instance]
            problem = f"missing {', '.join(missing)}"
        else:
            problem = f"does not match schema ({error.validator})"
        raise CheckError(
            f"{config_file.name}: {f'`{key}` ' if key else ''}{problem}"
        )
    return config


def _resolve_file(root: Path, chall_root: Path, key: str, file: str) -> Path:
    try:
        path = resolve_within(root, chall_root, file)
    except PathEscapeError as e:
        raise CheckError(f'`{key}` references file "{file}", but {e}') from None
    if not path.is_file():
        raise CheckError(f'`{key}` references file "{file}" which does not exist')
    return path


def _load_flag(root: Path, chall_root: Path, file: str) -> str:
    # Don't show the path in errors, since a common mistake is to set `flag.file` to
    # the flag itself
    try:
        path = resolve_within(root, chall_root, file)
    except PathEscapeError as e:
        raise CheckError(f"`flag.file`: {e}") from None
    if not path.is_file():
        raise CheckError("`flag.file` references a file which does not exist")
    with path.open("rb") as fd:
        data = fd.read(MAX_FLAG_FILE_SIZE + 1)
    if len(data) > MAX_FLAG_FILE_SIZE:
        raise CheckError("`flag.file` is too large to be a flag")
    try:
        return data.decode()
    except UnicodeDecodeError:
        raise CheckError("`flag.file` is not valid UTF-8") from None


def _create_matcher(
    root: Path, chall_root: Path, config: Dict[str, Any], flag_format: Optional[str]
) -> FlagMatcher:
    flag = config["flag"]
    if isinstance(flag, dict):
        if "regex" in flag:
            raise CheckError("`flag.regex` is not supported, only exact flags are")
        flag = _load_flag(root, chall_root, flag["file"])
    flag = flag.strip()
    if not flag:
        raise CheckError("the flag is empty")
    return FlagMatcher(flag, flag_format)


def _search_text(matcher: FlagMatcher, text: str) -> Matches:
    return matcher.search(text.encode(errors="surrogatepass"))


def _check(
    report: ChallengeReport,
    matcher: FlagMatcher,
    config: Dict[str, Any],
    root: Path,
    chall_root: Path,
) -> None:
    def add_matches(name: str, matches: Matches) -> None:
        report.leaks += [f"{name} ({where})" for where in matches.flags]
        if matches.lookalikes:
            report.warnings.append(_lookalike(f"{name} ({matches.lookalikes}x)"))

    def add_file(path: Path, name: str) -> None:
        result = scan_file(path, name, matcher)
        report.leaks += result.leaks
        report.errors += result.errors
        report.warnings += [_lookalike(where) for where in result.lookalikes]

    add_matches("description", _search_text(matcher, config["description"]))

    for provide in config.get("provide", []):
        if isinstance(provide, str):
            provide = {"file": provide, "as": Path(provide).name}
        name = provide["as"]
        try:
            path = _resolve_file(root, chall_root, "provide", provide["file"])
            if provide.get("allowFlag", False):
                report.notices.append(f"{name}: not scanned because of `allowFlag`")
                continue
            if _search_text(matcher, name).flags:
                report.leaks.append(f"{name} (file name)")
            add_file(path, name)
        except CheckError as e:
            report.errors.append(str(e))

    # This key is defined by the rCTF backend, so the schema doesn't validate it.
    # Players can read the source of the admin bot handler.
    admin_bot = config.get("adminBot")
    if isinstance(admin_bot, dict):
        if isinstance(admin_bot.get("code"), str):
            add_matches("adminBot.code", _search_text(matcher, admin_bot["code"]))
        if isinstance(admin_bot.get("file"), str):
            try:
                add_file(
                    _resolve_file(root, chall_root, "adminBot.file", admin_bot["file"]),
                    f"adminBot.file {admin_bot['file']}",
                )
            except CheckError as e:
                report.errors.append(str(e))


def _lookalike(where: str) -> str:
    return f"{where}: matches flagFormat, but isn't this challenge's flag"


def check_challenge(
    config_file: Path, root: Path, project_config: Dict[str, Any]
) -> ChallengeReport:
    """
    Check whether a challenge's flag is in anything that is given to competitors

    :param pathlib.Path config_file: The challenge config
    :param pathlib.Path root: The project root; no files outside of it are read
    :param dict project_config: The loaded project config
    """
    report = ChallengeReport()
    matcher: Optional[FlagMatcher] = None
    try:
        resolve_within(root, config_file.parent, config_file.name)
        config = _load_config(config_file, project_config)
        if "flag" not in config:
            report.notices.append("no flag is set, so there is nothing to check")
            return report
        matcher = _create_matcher(
            root, config_file.parent, config, project_config.get("flagFormat")
        )
        _check(report, matcher, config, root, config_file.parent)
    except CheckError as e:
        report.errors.append(str(e))
    except PathEscapeError as e:
        report.errors.append(f"{config_file.name}: {e}")
    except Exception as e:
        # Never let an unexpected config crash the check for other challenges or
        # count as a success. The message could have the flag in it.
        report.errors.append(f"unexpected {type(e).__name__} while checking")

    if matcher is not None:
        for messages in (report.leaks, report.errors, report.warnings, report.notices):
            messages[:] = [matcher.redact(message) for message in messages]
    return report
