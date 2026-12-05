"""Publish Atoms for Humanity research: findings at findings.afh.org and supporting
information for publications at publications.afh.org."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("afh-publishing")
except PackageNotFoundError:  # running from a source tree that isn't installed
    __version__ = "0.0.0"

# How published records name the tool that wrote them.
TOOL = f"afh-publishing {__version__}"
