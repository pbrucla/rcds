"""
Path handling for files referenced by (possibly untrusted) config files
"""

from pathlib import Path


class PathEscapeError(ValueError):
    pass


def resolve_within(root: Path, base: Path, path: str) -> Path:
    """
    Resolve a path from a config file, following symlinks, and make sure that the
    result is inside ``root``.

    :param pathlib.Path root: The directory the result must be in
    :param pathlib.Path base: The directory that ``path`` is relative to
    :param str path: The path to resolve; it does not have to exist
    :raises PathEscapeError: if the path is outside ``root`` or can't be resolved
    """
    try:
        resolved = (base / path).resolve()
    except (OSError, RuntimeError, ValueError):
        # Symlink loops, null bytes, etc.
        raise PathEscapeError("path can't be resolved") from None
    if not resolved.is_relative_to(root.resolve()):
        raise PathEscapeError("path is outside the project root")
    return resolved
