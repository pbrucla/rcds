"""
Checks for challenges that are safe to run on untrusted projects, e.g. in CI for
a pull request.

Nothing in here may construct a :class:`rcds.Project` (it creates files, needs a
Docker daemon, and backends can be arbitrary Python modules), render a template,
or write to disk.
"""

from .challenge import ChallengeReport, check_challenge  # noqa: F401
