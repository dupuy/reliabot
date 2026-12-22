#!/usr/bin/env python3
# pylint: disable=too-many-lines # > 1000
"""Reliabot - maintain GitHub Dependabot configuration.

This creates and updates Dependabot configuration for a Git repository.

Exit status codes are defined in the Err enumeration class below.

Use `--self-test` argument to run doctests. This creates additional directories
in the `testdir` hierarchy that cannot be added to the Git repository:

>>> _ = isdir("testdir/badlink/.git") or os.mkdir("testdir/badlink/.git")
>>> _ = isdir("testdir/configured/.git") or os.mkdir("testdir/configured/.git")
>>> _ = isdir("testdir/git") or os.mkdir("testdir/git")
>>> _ = isdir("testdir/git/.git") or os.mkdir("testdir/git/.git")
>>> _ = isdir("testdir/github/.git") or os.mkdir("testdir/github/.git")
>>> _ = isdir("testdir/not-git") or os.mkdir("testdir/not-git")
>>> _ = isdir("testdir/worktree") or os.mkdir("testdir/worktree")
>>> if not exists("testdir/worktree/.git"):
...     with open("testdir/worktree/.git", "w", encoding="utf-8") as wt_git:
...         print("gitdir: ../git/.git", file=wt_git)
>>> _ = isdir("testdir/worktree-bad-prefix") or os.mkdir(
...     "testdir/worktree-bad-prefix"
... )
>>> if not exists("testdir/worktree-bad-prefix/.git"):
...     with open(
...         "testdir/worktree-bad-prefix/.git", "w", encoding="utf-8"
...     ) as wt_bad:
...         print("not-a-gitdir-line", file=wt_bad)
>>> _ = isdir("testdir/worktree-missing") or os.mkdir(
...     "testdir/worktree-missing"
... )
>>> if not exists("testdir/worktree-missing/.git"):
...     with open(
...         "testdir/worktree-missing/.git", "w", encoding="utf-8"
...     ) as wt_miss:
...         print("gitdir: ../does-not-exist", file=wt_miss)
>>> if os.path.islink("testdir") and os.readlink("testdir") == "../testdir/":
...     _ = isdir(".git") or os.mkdir(".git")
"""

from __future__ import annotations

import _thread
import argparse
import contextlib
import copy
import os

# init_regex_engine() may re-bind to re2
# noinspection unused-imports
import re
import signal
import subprocess
import sys
import tempfile
import threading
import traceback
import warnings
from collections import defaultdict
from contextvars import Context, ContextVar
from enum import IntEnum
from graphlib import CycleError, TopologicalSorter
from io import SEEK_SET, StringIO
from os.path import (
    basename,
    dirname,
    exists,
    isabs,
    isdir,
    join,
    normpath,
    split,
)
from typing import IO, TYPE_CHECKING, Any, NamedTuple, TextIO

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator
    from types import FrameType


class Err(IntEnum):
    """Error exit codes for reliabot."""

    RUNTIME = 1  # Nonexistent or inappropriate repository path.
    USAGE = 2  # dead:disable # argparse errors
    CONFIG = 3  # Invalid Dependabot (or pre-commit) configuration in file.
    UPDATED = 4  # Dependabot configuration was or would be modified.
    INTERNAL = 9  # You found a bug in this program!


class TimeLimitError(Exception):
    """Exception raised when a time limit is exceeded."""


def error(message: str, *, debug_hint: bool = True) -> None:
    """Report a bug (internal error) in reliabot and exit with status 9.

    :param message: Information about the internal error.
    :param debug_hint: Whether to suggest --self-test for debugging.
    >>> os.environ[DOCTEST_OPT] = ""
    >>> error("testing error reporting")
    Traceback (most recent call last):
    ...
    SystemExit: 9
    """
    dedup_warn(f"Internal error - {message}")
    if DOCTEST_OPT in os.environ or sys.argv[len(sys.argv) - 1] != DOCTEST_OPT:
        if debug_hint:
            print(f"Debug with {sys.argv[0]} {DOCTEST_OPT}", file=sys.stderr)
        sys.exit(int(Err.INTERNAL))


def dedup_warn(message: str, key: str | None = None) -> None:
    r"""Print warning to stderr if non-empty key has not been warned before.

    These stderr messages for end-users do not use Python Warnings, which are
    intended for developers.

    Keys are only de-duplicated within a `warning_scope()` (`main()` makes one
    for each run). Outside a scope, or with no key (or an empty one), every
    message is printed.

    :param message: message to print to stderr.
    :param key: de-duplication key: only warns first instance of key value.

    >>> err = StringIO()
    >>> with contextlib.redirect_stderr(err), warning_scope():
    ...     dedup_warn("A", "k")
    ...     dedup_warn("B", "k")  # Same key, so not printed.
    ...     dedup_warn("C", "other")
    ...     dedup_warn("D")  # No key, always printed.
    ...     dedup_warn("E")
    >>> err.getvalue()
    'A\nC\nD\nE\n'
    >>> err = StringIO()  # No de-duplication outside a scope or across scopes.
    >>> with contextlib.redirect_stderr(err):
    ...     dedup_warn("F", "k")
    ...     dedup_warn("G", "k")
    ...     with warning_scope():
    ...         dedup_warn("H", "k")
    ...     with warning_scope():
    ...         dedup_warn("I", "k")
    >>> err.getvalue()
    'F\nG\nH\nI\n'
    """
    # WARN_KEYS may not exist yet if error() is called during import.
    if key and (warned := WARN_KEYS.get(None)) is not None:
        if key in warned:
            return
        warned.add(key)
    print(message, file=sys.stderr)


@contextlib.contextmanager
def warning_scope() -> Generator[None]:
    """Run a block in which `dedup_warn()` remembers the keys it has seen.

    Each scope starts with no keys, so one run's warnings never suppress
    another's in the same process (tests, fuzzing, other callers of `main()`).

    >>> WARN_KEYS.get(None) is None
    True
    >>> with warning_scope():
    ...     WARN_KEYS.get(None)
    set()
    >>> WARN_KEYS.get(None) is None
    True
    """
    token = WARN_KEYS.set(set())
    try:
        yield
    finally:
        WARN_KEYS.reset(token)


@contextlib.contextmanager
def time_limit(seconds: float) -> Generator[None]:
    """Context manager to raise TimeLimitError after *seconds* seconds.

    For portability, uses signal.setitimer() and signal.SIGALRM on POSIX systems,
    and _thread.interrupt_main() to raise KeyboardInterrupt on others.
    Because of this, it only works in the main thread.

    Timeouts may be blocked in certain system calls or other situations, see
    https://github.com/python/cpython/issues/80719 for one example.

    :param seconds: number of seconds after which to raise TimeLimitError.

    >>> import time
    >>> with time_limit(0.2):  # doctest: +IGNORE_EXCEPTION_DETAIL
    ...     # Busy loop to ensure interruption
    ...     end = time.time() + 1.0
    ...     while time.time() < end:
    ...         pass  # busy loop since may not interrupt sleep() call
    Traceback (most recent call last):
    ...
    reliabot.TimeLimitError: ...
    """
    # TODO: use https://pypi.org/project/stopit/ to support non-main thread
    if threading.current_thread() != threading.main_thread():
        not_main_thread = "Timelimit context manager only works in main thread"
        raise NotImplementedError(not_main_thread)

    timeout_error = f"Exceeded time limit of {seconds} seconds"
    if hasattr(signal, "setitimer"):

        def handler(_signum: int, _frame: FrameType | None) -> None:
            raise TimeLimitError(timeout_error)

        old_handler = signal.signal(signal.SIGALRM, handler)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old_handler)

    else:
        timer = threading.Timer(seconds, _thread.interrupt_main)
        timer.start()
        try:
            yield
        except KeyboardInterrupt:
            if not timer.is_alive():
                raise TimeLimitError(timeout_error) from None
            raise
        finally:
            timer.cancel()


# "GLOBAL_CONSTANTS" are initialized only once (not always where declared)
# but they appear in this file in LANG=C sorted order, This can be verified
# with the following commands that should return an empty diff:
#
# $ grep -E '^[A-Z_0-9]+(:| =)' reliabot/reliabot.py > "/tmp/G$$"
# $ LANG=C sort /tmp/G > "/tmp/Gs$$"
# $ diff /tmp/G "/tmp/Gs$$"

COMMENT_PREFIX = "# reliabot:"
COMMENT_PREFIX_MATCH: re.Pattern  # Compiled by init_regex_engine().

DEFAULT_INTERVAL = "monthly"
DEFAULT_DAYS = 7

DEPENDABOT_CONFIG = b"dependabot.yml"

# Explains a new `directories` entry to the people who maintain the file.
DIRECTORIES_COMMENT = """\
All directories in one entry get the same options and open PR limits
(the open PR limit is per-directory, or group if they are grouped).
To give them different options, split them into copies of this entry
(a directory must not be matched by multiple entries).
Combining generated PRs is managed with `groups:` configuration.
"""

DOCTEST_OPT = "--self-test"  # Command line option for running doctests.
DOCTEST_OPTION_FLAGS = 0  # Modified by init_regex_engine() on re.error.

DOT_YML = r"[.]ya?ml"
DOT_YML_RE: re.Pattern  # Search, not match; compiled by init_regex_engine().

E_BASE = r"\w[\w.-]*[.]"
E_XTRA = r"([.-]\w+)*"

# Based on dependabot-core; replace GITHUB_ACTIONS with ecosystem in this URL:
# https://github.com/search?q=org:dependabot+path:GITHUB_ACTIONS+required_files_message&type=code
# to find the relevant code, and see the current list of package ecosystems at:
# https://docs.github.com/en/code-security/reference/supply-chain-security/supported-ecosystems-and-repositories
# More ecosystem support (including beta ones) and filenames may be seen at
# https://github.com/search?q=org:dependabot+required_files_message&type=code,
# which also shows ones whose source directories don't match their names, like
# https://github.com/search?q=org:dependabot+path:GIT_SUBMODULES+required_files_message&type=code


def no_capture(ecos: dict[str, str]) -> dict[str, str]:
    """Add `?:` to all open parens `(` to suppress capturing subgroups."""
    return {k: v.replace("(", "(?:") for k, v in ecos.items()}


# Filenames here show Case-sensitivity but are matched insensitively below.
# Prefer using filenames that are actually maintained by Dependabot.
# Group names can't have dash (-), underscores are converted for ecosystems
# Don't add any `?` modifiers inside parentheses as no_capture adds `?:`.
# Final overall pattern wraps each RE in a group named by the key.
ECOS = no_capture(
    {
        "apm": r"apm[.]yml",
        "bazel": (
            r"(\w[\w-]*[.])*MODULE[.]bazel"
            r"|WORKSPACE([.]bazel)?"
        ),
        # Detection of bun suppresses npm; TODO: require package.json too!
        "bun": r"bun[.]lockb?",  # must convert binary .lockb to JSONC .lock
        # Lockfiles for bundling of children and versioning-strategy
        "bundler": (
            r"Gemfile([.]lock)?"
            r"|gems[.](locked|rb)"
            rf"|{E_BASE}gemspec"
        ),
        # Parent with .lock bundles children
        "cargo": r"Cargo[.](lock|toml)",  # also for versioning-strategy
        # TODO: ignore composer files under a vandor/ path - other ecos too?
        "composer": r"composer[.](lock|json)",  # also for versioning-strategy
        "conda": rf"environment{DOT_YML}",
        "deno": r"deno[.]jsonc?",
        "devcontainers": r"[.]?devcontainer[.]json",  # see devcontainer_dir()
        "docker": r"(\w[\w.-]*[._-])?(Docker|Container)file([._-][\w.-]*)?",
        "docker_compose": rf"(docker-)?compose{E_XTRA}{DOT_YML}",
        "dotnet_sdk": r"global[.]json",
        "elm": r"elm(-package)?[.]json",
        "github_actions": rf"action{DOT_YML}",
        "gitsubmodule": r"[.]gitmodules",
        "gomod": r"go[.](mod|work)",
        "gradle": (
            r"build[.]gradle([.]kts)?"
            r"|gradle[.]lockfile"
            r"|libs[.]versions[.]toml"
        ),
        "helm": (
            r"Chart[.](yaml|lock)"  # lockfiles for versioning-strategy
        ),
        "julia": rf"(Julia)?Project{E_XTRA}[.]toml",
        "maven": r"pom[.]xml",
        # Parent with mix.lock bundles children
        "mix": r"mix[.](exs|lock)",  # lockfiles also for versioning-strategy
        "nix": r"flake[.](lock|nix)",  # TODO: both files are required
        # Lockfiles bundle children; TODO: use them for versioning-strategy
        "npm": (
            r"npm-shrinkwrap[.]json"
            r"|package(-lock)?[.]json"
            "|\n  "  # line break for .pre-commit-*.yaml files
            r"pnpm-(lock|workspace)[.]yaml"
            r"|yarn[.]lock"
        ),
        "nuget": (
            r"Directory[.]Build[.](props|targets)"
            r"|Directory[.]Packages[.]props"
            "|\n  "  # line break for .pre-commit-*.yaml files
            r"dotnet-tools[.]json"
            r"|NuGet[.]Config"  # not maintained but read by Dependabot
            "|\n  "  # line break for .pre-commit-*.yaml files
            r"packages[.](config|lock[.]json)"
            rf"|{E_BASE}(cs|fs|vb)proj"
        ),
        # Detection of opentofu suppresses terraform
        "opentofu": (
            rf"{E_BASE}tofu"
            # following are just for distinguishing OpenTofu using .tf files
            r"|[.]opentofu-version"
            r"|[.]tofurc|tofu[.]rc"
        ),
        # Lockfiles are used to suggest `versioning-strategy: lockfile-only`
        "pip": (
            r"Pipfile([.]lock)?"
            r"|poetry[.]lock"
            r"|pyproject[.]toml"
            "|\n  "  # line break for .pre-commit-*.yaml files
            rf"requirements{E_XTRA}[.](txt|in)"
            r"|setup[.]py"
            # Dependabot won't update setup.cfg, pyproject.toml is the standard
            # future standard for locks is rf"|pylock{E_XTRA}[.]toml"
        ),
        "pre_commit": rf"[.]pre-commit(-config)?{DOT_YML}",
        "pub": r"pubspec[.](lock|yaml)",  # lockfile for versioning-strategy
        "rust_toolchain": r"rust-toolchain([.]toml)?",
        "sbt": r"build[.]sbt",
        "swift": r"Package[.](swift|resolved)",  # may match in subdirectory
        "terraform": (
            rf"{E_BASE}(hcl|tf)"
            r"|[.]terraform[.]lock[.]hcl"  # for confirmation if only .hcl
        ),
        # Detection of uv suppresses pip
        # Lockfiles bundle children; TODO: use them for versioning-strategy
        "uv": r"uv[.]lock",
        "vcpkg": r"vcpkg(-configuration)?[.]json",
    }
)
# Combine regexes into pre-commit file pattern
ECOSYSTEM_FILE_ACTIONS = f"[.]github/workflows/[^/]*{DOT_YML}"
ECOSYSTEM_FILE_DEPENDABOT = "[.]github/dependabot[.]yml"
ECOSYSTEM_FILE_PATTERNS = [
    *ECOS.values(),
    ECOSYSTEM_FILE_ACTIONS,
    ECOSYSTEM_FILE_DEPENDABOT,
]
ECOSYSTEM_INDENT = "\n  "
ECOSYSTEM_JOIN = f"|{ECOSYSTEM_INDENT}"
ECOSYSTEM_PATHS_PCRE = (
    f"(?ix)(^|/)({ECOSYSTEM_INDENT}"
    + ECOSYSTEM_JOIN.join(ECOSYSTEM_FILE_PATTERNS)
    + f"{ECOSYSTEM_INDENT})$"
)

ECOSYSTEM_RE2: re.Pattern  # See init_regex_engine() below.

# Convert regexes to named groups with ecosystem names.
ECOSYSTEM_RE_GROUPS = {
    # Strip all whitespace out of patterns as RE2 doesn't support ?x/re.VERBOSE
    k: f"(?P<{k}>{''.join(v.split())})"
    for k, v in ECOS.items()
}
ECOSYSTEM_RE_MATCHER = "(?i)" + "|".join(ECOSYSTEM_RE_GROUPS.values())

EMITTER_INDENTS = {"mapping": 4, "offset": 2, "sequence": 4}
EMITTER_SETTINGS: dict = EMITTER_INDENTS | {"width": 76, "yaml-start": True}
EXCLUSIONS: dict[str, set[str]] = {"ignore": set(), "keep": set()}

FS_ENCODING = sys.getfilesystemencoding()

GITDIR_PREFIX = b"gitdir:"  # Marks a `.git` *file* in a Git worktree.

GITHUB = b".github"
GITHUB_ACTIONS = b"github-actions"
GITHUB_DEPENDABOT = join(GITHUB, DEPENDABOT_CONFIG)
GITHUB_WORKFLOWS = join(GITHUB, b"workflows")

GIT_CMD = "/usr/bin/git" if os.name == "posix" else "git"
GIT_DIR = b".git"
GIT_LS = [GIT_CMD, "ls-files"]

NLSP = "\n "

OPT_INSECURE = "--insecure"  # To follow symlinks on update.
OPT_UPDATE = "--update"  # For pre-commit, returning Err.UPDATE on changes.
OPT_UPDATE_PRE_COMMIT = "--update-pre-commit"  # To update pre-commit configs.

PRE_COMMIT_CONFIG = ".pre-commit-config.yaml"
PRE_COMMIT_HOOKS = ".pre-commit-hooks.yaml"

PURE = True  # Use pure Python parser

RE_INITIALIZED = False  # Set by init_regex_engine() once it has run.
RE_OPTION = "--re"
RE_WARNING = f"""

  Reliabot works better with the 're2' regular expression package.
  See https://github.com/dupuy/reliabot/#installation for install instructions,
  or use initial '{RE_OPTION}' option to force system 're' and suppress this.
"""

RUAMEL_YAML_NOT_FOUND_ERROR_MESSAGE = """

  Reliabot requires ruamel.yaml to preserve comments in dependabot.yml files.
  See https://github.com/dupuy/reliabot/#installation for install instructions.
"""
try:
    # ruamel.yaml preserves comments, PyYAML doesn't.
    from ruamel.yaml import YAML
except ModuleNotFoundError as module_not_found:
    error(
        f"{module_not_found} {RUAMEL_YAML_NOT_FOUND_ERROR_MESSAGE}",
        debug_hint=False,
    )
else:
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    from ruamel.yaml.error import YAMLError
    from ruamel.yaml.events import AliasEvent
    from ruamel.yaml.parser import ParserError
    from ruamel.yaml.reader import ReaderError

SECURE_MAX_MODE = 0o666  # Maximum file mode (rw-rw-rw-) unless --insecure


def validate_suppressions(suppresses: dict[str, str]) -> dict[str, str]:
    """Ensure that there are no cycles in the suppression data.

    Uses graphlib.TopologicalSorter for cycle detection.

    >>> suppressions = {"a": "b", "b": "c"}
    >>> validate_suppressions(suppressions) == suppressions
    True
    >>> suppressions["c"] = "a"
    >>> validate_suppressions(suppressions)
    Traceback (most recent call last):
    ...
    SystemExit: 9
    """
    # Wrap winner and loser in tuples since TopologicalSorter expects hashable
    # iterables for predecessors/successors.
    graph = {winner: (loser,) for winner, loser in suppresses.items()}
    try:
        TopologicalSorter(graph).prepare()
        return suppresses
    except CycleError:
        error("SUPPRESSES has at least one cycle")  # exits with internal error
        return {}  # never reached, just for type-safety


# Ecosystems that suppress others when detected in the same directory.
SUPPRESSES = validate_suppressions(
    {"bun": "npm", "opentofu": "terraform", "uv": "pip"}
)


class BundleRule(NamedTuple):
    """Files in a parent directory that cover subdirectories of an ecosystem.

    A directory covers its subdirectories when it has every file in at least
    one of the `roots` sets. Covered subdirectories lose the ecosystem unless
    they have at least one of the `own` files. File names are lowercase, as
    matching is case-insensitive; a name with `/` is relative to the directory.
    """

    eco: str  # Ecosystem suppressed in covered subdirectories.
    roots: tuple[frozenset[str], ...]  # Alternative sets of parent files.
    own: frozenset[str]  # Subdirectory files that keep its own entry.


def bundle_rule(
    eco: str,
    roots: Iterable[Iterable[str]],
    own: Iterable[str] = (),
) -> BundleRule:
    """Make a BundleRule from plain collections of file names.

    >>> rule = bundle_rule("cargo", [["a.toml", "a.lock"]], ["a.lock"])
    >>> rule.eco
    'cargo'
    >>> rule.roots == ({"a.toml", "a.lock"},), rule.own == {"a.lock"}
    (True, True)
    """
    return BundleRule(
        eco, tuple(frozenset(root) for root in roots), frozenset(own)
    )


# Parent directories that cover subdirectories; see MULTI-PACKAGE.md.
# TODO: read the parent's manifest to confirm that it configures a workspace:
#   "workspaces" in package.json, [workspace] in Cargo.toml, apps_path in
#   mix.exs, workspace: in pubspec.yaml, [tool.uv.workspace] in pyproject.toml.
# TODO: warn about `npm-shrinkwrap.json`, which Dependabot doesn't support
BUNDLE_RULES = (
    # Only nested path gems with just `*.gemspec` files are covered.
    bundle_rule(
        "bundler",
        [{"gemfile", "gemfile.lock"}, {"gems.rb", "gems.locked"}],
        own=["gemfile", "gemfile.lock", "gems.locked", "gems.rb"],
    ),
    bundle_rule("cargo", [{"cargo.toml", "cargo.lock"}], own=["cargo.lock"]),
    bundle_rule("gomod", [{"go.work"}], own=["go.sum"]),
    bundle_rule(
        "gradle",
        [
            {"settings.gradle", "gradle/libs.versions.toml"},
            {"settings.gradle.kts", "gradle/libs.versions.toml"},
        ],
    ),
    bundle_rule("maven", [{"pom.xml"}]),
    bundle_rule("mix", [{"mix.exs", "mix.lock"}], own=["mix.lock"]),
    bundle_rule(
        "npm",
        [
            {"package.json", "bun.lock"},
            {"package.json", "package-lock.json"},
            {"package.json", "yarn.lock"},
            {"pnpm-workspace.yaml", "pnpm-lock.yaml"},
        ],
        own=[
            "bun.lock",
            "package-lock.json",
            "pnpm-lock.yaml",
            "yarn.lock",
        ],
    ),
    bundle_rule("nuget", [{"directory.packages.props"}]),
    bundle_rule(
        "pip",
        [{"pyproject.toml", "uv.lock"}],
        own=[
            "pdm.lock",
            "pipfile.lock",
            "poetry.lock",
            "pylock.toml",
            "uv.lock",
        ],
    ),
    bundle_rule(
        "pub", [{"pubspec.yaml", "pubspec.lock"}], own=["pubspec.lock"]
    ),
)

# Lowercase names of all files in BUNDLE_RULES, for find_ecosystems() to track.
BUNDLE_FILES = frozenset(
    basename(name)
    for rule in BUNDLE_RULES
    for name in (*rule.own, *(name for root in rule.roots for name in root))
)

TESTDIR = b"testdir"  # dead:disable
TEST_CONFIGURED = b"configured"  # dead:disable
TEST_GIT = b"git"  # dead:disable
TEST_GITHUB = b"github"  # dead:disable
TEST_NOT_DIR = b"not-dir"  # dead:disable
TEST_NOT_GIT = b"not-git"  # dead:disable
TEST_WORKTREE = b"worktree"  # dead:disable
TEST_WORKTREE_BAD_PREFIX = b"worktree-bad-prefix"  # dead:disable
TEST_WORKTREE_MISSING = b"worktree-missing"  # dead:disable

TRUTHY = {"false": 0, "off": 0, "on": 1, "true": 1}

U_FFFC = "\ufffc"  # Unicode object replacement character

# De-duplication keys already warned about in the current run (a set made by
# warning_scope(), unset outside any scope); the ContextVar itself is constant.
WARN_KEYS: ContextVar[set[str]] = ContextVar("WARN_KEYS")


# pylint: disable=global-statement,import-outside-toplevel
def init_regex_engine(
    *, force_re: bool = False, self_testing: bool = False
) -> None:
    """Select the regular expression engine and compile this module's regexes.

    Deferred from import time to avoid side effects. `main()` calls this first;
    multiple calls are harmless. External callers that don't run main() must
    call this function first, before any reliabot functions that use regexes,
    or any attempt to use the compiled regular expressions.

    Uses the 're2' package if it can be imported, unless *force_re* is true.

    :param force_re: use the system 're' without trying 're2' (`--re` option).
    :param self_testing: running the self-test, so a regex failure is diagnosed by
        the tests rather than exiting (`--self-test` option).

    >>> [key for key in ECOS.keys() if re.search("[^a-zA-Z0-9_]", key)]
    ... # keys in ECOS must be valid identifiers, use `_` instead of `-`
    []
    >>> init_regex_engine(force_re=True, self_testing=True)
    >>> RE_INITIALIZED and ECOSYSTEM_RE2 is not None
    True
    """
    # noinspection global-undefined
    global re, RE_INITIALIZED  # noqa: PLW0603
    global COMMENT_PREFIX_MATCH  # noqa: PLW0603
    global DOT_YML_RE, ECOSYSTEM_RE2  # noqa: PLW0603
    global DOCTEST_OPTION_FLAGS  # noqa: PLW0603

    if RE_INITIALIZED:
        return
    RE_INITIALIZED = True

    if not force_re:
        try:  # to avoid terrible consequences for pathological RE matching.
            # noinspection unused-imports
            import re2  # noqa: PLC0415
        except ImportError:
            dedup_warn(
                f"Can't import 're2', falling back to 're'.{RE_WARNING}"
            )
        else:  # Generate fallback warning if re2 package can't handle regexp
            re2.set_fallback_notification(re2.FALLBACK_WARNING)
            re = re2

    COMMENT_PREFIX_MATCH = re.compile(rf"\s*{COMMENT_PREFIX}")
    DOT_YML_RE = re.compile(rf"{DOT_YML}$")
    try:  # It's easy to mess up the regexes. Don't let it break the self test.
        ECOSYSTEM_RE2 = re.compile(ECOSYSTEM_RE_MATCHER)
    except re.error:  # pragma: no cover
        print("Internal error - bad regex in ECOS map", file=sys.stderr)
        if self_testing:
            print(f"===\n{ECOSYSTEM_RE_MATCHER}\n===", file=sys.stderr)
        else:
            print(
                f"  Diagnose with {sys.argv[0]} {DOCTEST_OPT}", file=sys.stderr
            )
            sys.exit(int(Err.INTERNAL))
        # pylint: disable-next=import-outside-toplevel
        import doctest  # noqa: PLC0415

        # Reduce noise from broken tests
        DOCTEST_OPTION_FLAGS = doctest.FAIL_FAST


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command line arguments and options, in any order.

    Invalid arguments or option combinations exit with status 2 (`Err.USAGE`).

    :param argv: command name and arguments.
    :returns: namespace with `force_re`, `insecure`, `command` (None, or one of
        `OPT_UPDATE`, `OPT_UPDATE_PRE_COMMIT` or `DOCTEST_OPT`) and `git_repo`.

    >>> parse_args(["reliabot.py", "--insecure", "--re", "repo"])
    Namespace(force_re=True, insecure=True, command=None, git_repo='repo')
    >>> parse_args(["reliabot.py", "--", "-repo"]).git_repo
    '-repo'
    >>> parse_args(["reliabot.py", "--re", OPT_UPDATE]).command
    '--update'
    >>> parse_args(["reliabot.py", "--insecure", OPT_UPDATE]).insecure
    True
    >>> parse_args(["reliabot.py", DOCTEST_OPT, "--re"]).command
    '--self-test'
    >>> for bad in (
    ...     [],  # No repository.
    ...     ["repo", "repo2"],  # Too many arguments.
    ...     ["--unknown", "repo"],  # Unknown option.
    ...     ["--self_test"],  # Unknown option, with a hint to use dashes.
    ...     ["--update", DOCTEST_OPT],  # Mutually exclusive commands.
    ...     [OPT_UPDATE_PRE_COMMIT, DOCTEST_OPT],
    ...     [DOCTEST_OPT, "--insecure"],  # Internal command with an option.
    ... ):
    ...     try:
    ...         parse_args(["reliabot.py", *bad])
    ...     except SystemExit as exit_err:
    ...         print(exit_err.code)
    2
    2
    2
    2
    2
    2
    2
    """
    parser = argparse.ArgumentParser(
        prog=basename(argv[0]),
        usage=(
            "%(prog)s [-h] [--re] [--insecure]\n"
            "       [--update | --self-test] [--] [GIT_REPO]"
        ),
        description="Create or update Dependabot configuration in a Git repo.",
        epilog="Use '--' before GIT_REPO if its name starts with '-'.",
        allow_abbrev=False,  # Don't match --update as an abbreviation of others.
    )
    parser.add_argument(
        RE_OPTION,
        dest="force_re",
        action="store_true",
        help="use the system 're' package instead of trying 're2'",
    )
    parser.add_argument(
        OPT_INSECURE,
        action="store_true",
        help="follow symlinks and write the configuration file in place",
    )
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument(
        OPT_UPDATE,
        dest="command",
        action="store_const",
        const=OPT_UPDATE,
        help="exit code 4 if modified; GIT_REPO defaults to current directory",
    )
    commands.add_argument(
        OPT_UPDATE_PRE_COMMIT,
        dest="command",
        action="store_const",
        const=OPT_UPDATE_PRE_COMMIT,
        help=argparse.SUPPRESS,  # update patterns in .pre-commit-config.yaml
    )
    commands.add_argument(
        DOCTEST_OPT,
        dest="command",
        action="store_const",
        const=DOCTEST_OPT,
        help="run the self-diagnostics (doctests)",
    )
    parser.add_argument(
        "git_repo",
        metavar="GIT_REPO",
        nargs="?",
        help="path of the Git repository (parent of the '.git' directory)",
    )

    args, unknown = parser.parse_known_args(argv[1:])
    if unknown:
        msg = f"unrecognized arguments: {' '.join(unknown)}"
        for arg in unknown:
            if arg.startswith("-") and "_" in arg:  # an easy error to make
                msg += f"\n  Did you mean '{arg.replace('_', '-')}' (dashes)?"
        parser.error(msg)
    if args.command is None:
        if args.git_repo is None:
            parser.error("GIT_REPO is required")
    elif args.command != OPT_UPDATE and args.git_repo is not None:
        parser.error(f"{args.command} does not take a GIT_REPO argument")
    elif args.command != OPT_UPDATE and args.insecure:
        parser.error(f"{args.command} cannot be used with {OPT_INSECURE}")
    return args


def main(optargv: list[str] | None = None) -> int:
    """Create or update Dependabot configuration in a Git repo.

    This function parses arguments and options and handles exceptions,
    calling other functions to do the real work.

    :param optargv: command name and arguments.
    :returns: exit code – 0 for success, 1–9 for different failures.

    >>> sys.argv = ["--"]
    >>> main()
    Traceback (most recent call last):
    ...
    SystemExit: 2
    >>> main(
    ...     ["reliabot.py", OPT_UPDATE]
    ... )  # Updated dependabot config required,
    0
    >>> main(["reliabot.py", OPT_UPDATE_PRE_COMMIT])  # also pre-commit config.
    0
    >>> test_dir = "testdir/github/"
    >>> test_conf = f"{test_dir}/.github/{fsdecode(DEPENDABOT_CONFIG)}"
    >>> if exists(test_conf):
    ...     os.unlink(test_conf)
    >>> os.chdir(test_dir)
    >>> main(["reliabot.py", OPT_UPDATE])
    4
    >>> os.chdir("../..")
    >>> if exists(test_conf):
    ...     os.unlink(test_conf)
    >>> WARN_KEYS.get(None) is None  # No de-duplication state outlives a run.
    True
    """
    with warning_scope():
        return _run(optargv)


# FIXME: Too many branches (22/15) Ruff limit is 12
# FIXME: Too many local variables (32/15) Ruff limit is >=32 ?
# FIXME: Too many return statements (10/6)
# FIXME: Too many statements (97/60) Ruff limit is 50 but counts 92 statements
# pylint: disable=too-many-branches,too-many-locals,too-many-return-statements,too-many-statements
def _run(optargv: list[str] | None) -> int:
    """Implement `main()` (see there) inside its warning scope."""
    modified = False
    update_status = "Updating"
    conf: CommentedMap | dict = {}

    args = parse_args(list(optargv or sys.argv))
    # Regex setup needs the parsed options, so it can't be done any sooner.
    init_regex_engine(
        force_re=args.force_re, self_testing=args.command == DOCTEST_OPT
    )
    if args.command in X_OPTION_MAP:
        return X_OPTION_MAP[args.command]()
    check = args.command == OPT_UPDATE
    secure = not args.insecure

    if not sys.warnoptions:
        warnings.simplefilter("ignore")

    repo_dir = (args.git_repo or ".").encode(FS_ENCODING, "surrogatepass")
    dconf = join(repo_dir, GITHUB_DEPENDABOT)
    d_name = fsdecode(dconf)

    action = "read"
    new = False
    try:
        check_git_repository(repo_dir)  # Necessary for git ls-files to work.
        try:
            conf = load_dependabot_config(dconf)
        except (FileNotFoundError, NotADirectoryError) as missing_err:
            if exists(missing_err.filename):
                raise
            update_status = "Creating"
            new = True
        except (
            NotImplementedError,  # comment handling corner cases
            ReaderError,  # empty (or short?) strings
            ValueError,  # unparsable numerics (like ".")
            YAMLError,  # many invalid YAML cases
        ) as ruamel_err:
            err_msg = (
                ruamel_err.args[0]
                if (ruamel_err.args and ruamel_err.args[0] is not None)
                else getattr(ruamel_err, "problem", None) or "Invalid YAML"
            )
            dedup_warn(err_msg)
            return Err.CONFIG
        except AssertionError:
            # AssertionError raised when unable to move old comment
            dedup_warn("YAML parser unable to track comments for this file")
            return Err.CONFIG
        except IndexError:
            # IndexError raised from an empty string for processing version
            dedup_warn("Configuration parse error (bad YAML version?)")
            return Err.CONFIG
        except RecursionError:
            # RecursionError can occur when there is an anchor loop
            dedup_warn("Configuration parse error (YAML anchor loop?)")
            return Err.CONFIG
        except TypeError:
            # TypeError occurs if top-level is unhashable, like CommentedSeq
            dedup_warn("Configuration parse error (bad top level?)")
            return Err.CONFIG

        settings = extract_settings(
            conf, EMITTER_SETTINGS | {key: set() for key in EXCLUSIONS}
        )

        exclude = configure_exclusions(settings)

        ecosystems = find_ecosystems(repo_dir, exclude.matcher("ignore"))

        keep = exclude.matcher("keep")
        indent = config_emitter(YAML(pure=PURE), settings)["sequence"]
        if update_dependabot_config(conf, ecosystems, keep, indent):
            modified = True
            action = "write"
            dedup_warn(f"{update_status} '{d_name}'...")
            os.makedirs(dirname(dconf), exist_ok=True)
            if secure:
                temp_dir = dirname(dconf) or b"."
                temp_path = None
                try:
                    # py < 3.14: https://github.com/python/cpython/issues/66305
                    with time_limit(2.0):
                        fd, temp_path = tempfile.mkstemp(
                            dir=temp_dir,
                            prefix=b".reliabot-",
                            suffix=b".tmp",
                        )
                    with open(fd, "w", encoding="utf-8") as dfile:
                        safe_dump(conf, settings, dfile)
                    try:
                        orig_mode = os.stat(dconf).st_mode & SECURE_MAX_MODE
                    except OSError:  # probably file doesn't exist yet
                        current_umask = os.umask(0o177)  # securest sane umask
                        os.umask(current_umask)  # restore original umask fast
                        orig_mode = SECURE_MAX_MODE & ~current_umask
                    os.chmod(temp_path, orig_mode)
                    os.replace(temp_path, dconf)
                except BaseException as exc:
                    err = str(exc)
                    if temp_path is not None and exists(temp_path):
                        try:
                            os.remove(temp_path)
                        except OSError:
                            tmp_name = fsdecode(temp_path)
                            dedup_warn(f"Failed to remove '{tmp_name}'")
                    dedup_warn(
                        f"Could not securely {action} '{d_name}':{NLSP}{err}"
                    )
                    dedup_warn("Fix permissions or try with --insecure")
                    raise
            else:
                mode = "w+" if new else "r+"
                with open(dconf, mode, encoding="utf-8") as dfile:
                    safe_dump(conf, settings, dfile)
    except (OSError, TimeLimitError) as os_exc:
        if isinstance(os_exc, OSError):
            d_name = fsdecode(os_exc.filename)
            err = f"{os_exc.strerror or 'OS Error'}"
        else:
            err = type(os_exc).__name__
        dedup_warn(err)
        cwd = ""
        if not d_name.startswith(os.pathsep):
            cwd = f" in '{os.getcwd()}'"
        err += f": '{d_name}'{cwd}"
        dedup_warn(f"Failed to {action} configuration file:{NLSP}{err}")
        return Err.RUNTIME
    except RuntimeError as rt_err:
        dedup_warn(str(rt_err))
        return Err.RUNTIME
    except ValueError as value_err:
        dedup_warn(value_err.args[0])
        return Err.CONFIG

    return int(Err.UPDATED) if check and modified else 0


def resolve_gitdir_file(git_file: bytes, repo_path: bytes) -> bytes:
    """Resolve the real Git directory referenced by a worktree `.git` file.

    In a Git worktree checkout, `.git` is a *file* (not a directory)
    containing a single newline-terminated line of the form
    ``gitdir: <path>``, pointing at the real Git directory for that worktree
    (normally under the main repository's ``.git/worktrees/<name>``). A
    relative ``<path>`` is resolved relative to the directory containing
    `git_file`, matching Git's own behavior.

    :param git_file: Path of the (non-directory) `.git` entry to read.
    :param repo_path: Directory containing `git_file`, to resolve relative
        paths against.
    :returns: Resolved Git directory path, or None if `git_file` isn't a
        well-formed single-line ``gitdir:`` pointer file.

    >>> fsdecode(
    ...     resolve_gitdir_file(
    ...         join(TESTDIR, TEST_WORKTREE, GIT_DIR),
    ...         join(TESTDIR, TEST_WORKTREE),
    ...     )
    ... )
    'testdir/git/.git'
    >>> resolve_gitdir_file(join(TESTDIR, TEST_NOT_DIR), TESTDIR)  # empty file
    b''
    >>> resolve_gitdir_file(join(TESTDIR, TEST_GIT), TESTDIR)  # a directory
    b''
    """
    try:
        with open(git_file, "rb") as gitdir_file:
            lines = gitdir_file.readlines()
    except OSError:
        return b""
    if len(lines) != 1 or not lines[0].endswith(b"\n"):
        return b""
    line = lines[0][:-1]
    if not line.startswith(GITDIR_PREFIX):
        return b""
    target = line[len(GITDIR_PREFIX) :].strip()
    if not target:
        return b""
    if not isabs(target):
        target = join(repo_path, target)
    return normpath(target)


def check_git_repository(path: bytes) -> None:
    """Check that path argument is a Git repository.

    This only does a basic sanity check and doesn't actually verify the index.
    In a Git worktree, `.git` is a file rather than a directory; that case is
    followed to the real Git directory via `resolve_gitdir_file` and checked
    the same way as an ordinary `.git` directory.

    :param path: filesystem path.
    :raises RuntimeError: if path that doesn't have a `.git` subdirectory, or
        a `.git` file pointing to one (as in a Git worktree).

    >>> check_git_repository(join(TESTDIR, b"git/"))
    >>> stderr = sys.stderr
    >>> sys.stderr = sys.stdout  # also capture dedup_warn() worktree notice
    >>> check_git_repository(
    ...     join(TESTDIR, TEST_WORKTREE)
    ... )  # doctest: +ELLIPSIS
    On worktree 'testdir/worktree' of 'testdir/git/.git'
    >>> sys.stderr = stderr
    """
    path_str = fsdecode(path)
    msg = f"'{path_str}' "
    if not exists(path):
        msg += "does not exist."
        raise RuntimeError(msg)
    if not isdir(path):
        msg += "is not a directory."
        raise RuntimeError(msg)
    git_dir = join(path, GIT_DIR)
    if not exists(git_dir):
        msg += "is not a Git repository."
        raise RuntimeError(msg)
    if not isdir(git_dir):
        if real_git_dir := resolve_gitdir_file(git_dir, path):
            real_git_str = fsdecode(real_git_dir)
            dedup_warn(f"On worktree '{path_str}' of '{real_git_str}'")
            if isdir(real_git_dir):
                return
            msg = (
                f"Bad Git repo '{path_str}': worktree gitdir "
                f"'{real_git_str}' is not a directory."
            )
            raise RuntimeError(msg)
        git_str = fsdecode(git_dir)
        msg = f"Bad Git repo '{path_str}': '{git_str}' is not a directory."
        raise RuntimeError(msg)


def load_dependabot_config(config_yml: bytes) -> CommentedMap | dict:
    """Load `dependabot.yml` configuration file, if present.

    Using ruamel.yaml, this preserves YAML comments and vertical whitespace.
    See https://yaml.readthedocs.io/en/latest/example.html for details.

    TODO: Convert to Dependabot class static method (generator).

    :param config_yml: Path name of Dependabot configuration.
    :returns: YAML dict with all configuration from `dependabot.yml`.
    :raises ValueError: if the file has YAML aliases, or is not a mapping.

    >>> dependabot_yml = join(TESTDIR, b"configured", GITHUB_DEPENDABOT)
    >>> load_dependabot_config(dependabot_yml)  # doctest: +ELLIPSIS
    {'version': 2, 'updates': [{'directory': '/', ...
    """
    with open(config_yml, encoding="utf-8") as dependabot_file:
        try:
            with time_limit(15.0):
                for event in YAML(pure=PURE).parse(dependabot_file):
                    if isinstance(event, AliasEvent):
                        line = event.start_mark.line + 1
                        msg = f"YAML alias '*{event.anchor}' on line {line}"
                        msg = f"{msg}: Dependabot doesn't support aliases"
                        raise ValueError(msg)
                dependabot_file.seek(0)
                config = YAML(pure=PURE).load(dependabot_file)
        except TimeLimitError:
            # decode bytes filename for f-string
            msg = f"Configuration parse timed out for '{fsdecode(config_yml)}'"
            raise ValueError(msg) from None
    if not isinstance(config, (CommentedMap, dict)):
        msg = f"'{fsdecode(config_yml)}' is a {type(config).__name__}, not map"
        raise ValueError(msg)
    return config


# noinspection type-hints
def extract_settings(
    config: CommentedMap | CommentedSeq | dict, defaults: dict[str, Any]
) -> dict[str, Any]:
    """Extract settings from Reliabot YAML comments in ruamel.yaml config.

    Reliabot comments start with "# reliabot: " (possibly indented) and end
    with a newline or a '#' following a space. All settings are given as
    "name=value" with no escapes or quotation, and are separated by spaces
    without any punctuation. So " foo=bar, baz=quuz" sets foo to "bar,".

    :param config: Parsed YAML configuration.
    :param defaults: Default values for all settings.
    :returns: Settings extracted from the comments
    """
    settings = dict(defaults)
    has_config = False
    try:
        if config.ca.comment is not None:  # type: ignore[union-attr]
            has_config = True
        # fmt: off
        comments = [comment.value for comment  # attribute/type errors handled
                    in config.ca.comment[1]]  # type: ignore[union-attr]
        # fmt: on
    except (AttributeError, IndexError, TypeError):
        if has_config:
            warnings.warn(
                f"{NLSP} extract_settings() couldn't get comments"
                f"{NLSP}{traceback.format_exc()}",
                stacklevel=1,
            )
        return settings

    for comment in comments:
        if match := COMMENT_PREFIX_MATCH.match(comment):
            get_comment_settings(settings, comment[match.end() :])
    return settings


def get_comment_settings(settings: dict, comment: str) -> None:
    """Extract settings from one Reliabot YAML comment.

    Reliabot comments end with a newline or a '#' following a space. Settings
    are space-separated "key=value" without punctuation, escapes, or quotation.
    So "foo=bar, baz=quux" sets foo to "bar," (including the comma).

    :param settings: Reliabot configuration settings.
    :param comment: Reliabot comment (without prefix).
    """
    setting = f"'{COMMENT_PREFIX}' setting"
    bad_setting = f"Bad {setting}"
    for word in comment.split():
        if word.startswith("#"):
            break
        if "=" not in word:
            dedup_warn(f"{bad_setting}: must be X=Y: '{word}'", "=")
            continue
        key, value = word.split("=", 1)
        if key in settings:
            if isinstance(settings[key], bool):
                value = value.lower()
                if value in TRUTHY:
                    settings[key] = bool(TRUTHY[value])
                else:
                    dedup_warn(f"{bad_setting}: '{word}'", key)
            elif isinstance(settings[key], set):
                settings[key].add(value)
            elif isinstance(settings[key], int):
                try:
                    settings[key] = int(value)
                except ValueError:
                    dedup_warn(f"{bad_setting}: '{word}'", key)
            else:
                vtyp = str(type(settings[key]))
                dedup_warn(f"{bad_setting} type: {vtyp}", vtyp)
        else:
            dedup_warn(f"Unknown {setting}: '{word}'", key)


def configure_exclusions(settings: dict[str, Any]) -> Exclusions:
    r"""Handle reliabot configuration options given as initial YAML comments.

    :param settings: Reliabot settings extracted from YAML comments.
    :returns: Exclusion sets for ignoring and keeping.

    >>> test_settings = {
    ...     "ignore": ["archived", "tests"],
    ...     "keep": ["archived"],
    ...     "mapping": "1",
    ...     "offset": "2",
    ... }
    >>> str(configure_exclusions(test_settings))
    "{'ignore': {'archived', 'tests'}, 'keep': {'archived'}}"
    """
    exclusions = Exclusions(EXCLUSIONS)
    for key, value in settings.items():
        if key in exclusions:
            for val in value:
                exclusions.add(key, val)
    return exclusions


class Exclusions:
    """Collection of sets of directory paths to exclude."""

    def __init__(self, keys: Iterable[str]) -> None:
        """Create a dict of named sets of strings."""
        # Sets of exact match strings for directory paths.
        self.match: dict[str, set[str]] = {key: set() for key in keys}
        # Sets of prefix match strings for directory paths.
        self.prefix: dict[str, set[str]] = {key: set() for key in keys}
        # Sets of path specifiers exactly as added.
        self.specs: dict[str, set[str]] = {key: set() for key in keys}

    def __getitem__(self, key: str) -> set[str]:
        return self.specs[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.specs)

    def __repr__(self) -> str:
        return f"({self.specs!r}, {self.match!r}, {self.prefix!r}"

    def __str__(self) -> str:
        """Generate dict repr with sorted keys and set values for doctests."""
        set_vals = []
        for key in sorted(self.specs.keys()):
            vals = ", ".join([repr(val) for val in sorted(self.specs[key])])
            set_vals.append(f"{key!r}: {{{vals}}}")
        return f"{{{', '.join(set_vals)}}}"

    def add(self, key: str, path_spec: str) -> None:
        """Add a path specifier to an exclusion set.

        - The paths `*` and `./*` match all subdirectories but not the root.
        - The path `.` matches the root directory only.
        - The paths `/` and `./` match all directories.
        - Other paths with `.` only match dirs containing `.`.
        - Paths with `//` won't match anything.
        - Other leading `/` in paths are ignored.
        - Paths that don't end with `*` or `/` only match directories exactly.
        - Paths ending in `*` match as a prefix, but not exactly.
        - Paths with `*` anywhere but the end only match dirs containing `*`.
        - Paths ending in `/*` match subdirectories only.
        - Paths ending in `/` match the directory and all subdirectories.

        :param key: Exclusion set name.
        :param path_spec: Path specifier to add to the exclusion set.
        """
        self.specs[key].add(path_spec)
        if path_spec == ".":  # "." matches root directory only.
            path_spec = ""
        elif path_spec in ("/", "./"):  # "./" is the same as "/"
            path_spec = "/"  # "/" matches everything (empty prefix)
        elif path_spec.startswith("/"):  # and path_spec != "//":
            path_spec = path_spec[1:]  # Strip leading "/" before path.
        elif path_spec.startswith("./"):
            path_spec = path_spec[2:]  # Strip leading "./" before path.
        if path_spec.endswith("*"):  # Trailing '*' is a general prefix.
            path_spec = path_spec[: len(path_spec) - 1]
            self.prefix[key].add(path_spec)
            return  # Paths ending in '*' only match as prefix, not exactly.
        if path_spec.endswith("/"):  # Trailing '/' is a directory prefix.
            self.prefix[key].add(path_spec)
            path_spec = path_spec[: len(path_spec) - 1]
        self.match[key].add(path_spec)

    def match_path(self, key: str, dir_path: str) -> bool:
        """Check whether an exclusion set matches a path.

        :param key: Exclusion set name.
        :param dir_path: Directory path to check against the exclusion set.
        :returns: True if the path matches the exclusion set, otherwise False.
        """
        dir_path = dir_path.removeprefix("/")
        matched = dir_path in self.match[key]
        if not matched:
            for prefix in self.prefix[key]:
                if dir_path.startswith(prefix) and dir_path != prefix:
                    matched = True
                    break
        return matched

    def matcher(self, key: str) -> Callable[[str], bool]:
        """Return a bound matcher function for one of the sets."""
        return lambda path: self.match_path(key, path)


def devcontainer_dir(dir_name: str) -> str:
    """Get the directory that Dependabot expects for a dev container file.

    Files in `.devcontainer`, or in a direct subdirectory, belong to the
    directory containing `.devcontainer`.

    :param dir_name: relative path of the directory with the devcontainer file.
    :returns: relative path of the directory to configure.

    >>> devcontainer_dir(".devcontainer")
    ''
    >>> devcontainer_dir("app/.devcontainer")
    'app'
    >>> devcontainer_dir("app/.devcontainer/python")
    'app'
    >>> # TODO: is there a reason to limit this to direct subdirectories?
    >>> devcontainer_dir("app/.devcontainer/app/another")
    'app/.devcontainer/app/another'
    >>> devcontainer_dir("app")
    'app'
    """
    parts = dir_name.split("/")
    for index in (len(parts) - 1, len(parts) - 2):
        if index >= 0 and parts[index] == ".devcontainer":
            return "/".join(parts[:index])
    return dir_name


def config_dir_for(eco: str, dir_name: str, filename: str) -> str:
    """Get the directory to configure for a file found by an ecosystem.

    :param eco: package ecosystem name.
    :param dir_name: relative path of the directory with the file.
    :param filename: name of the file.
    :returns: relative path of the directory to configure.

    >>> config_dir_for(
    ...     "devcontainers", "app/.devcontainer", "devcontainer.json"
    ... )
    'app'
    >>> config_dir_for("gradle", "app/gradle", "libs.versions.toml")
    'app'
    >>> config_dir_for("gradle", "app/gradle", "build.gradle")
    'app/gradle'
    >>> config_dir_for(
    ...     "swift",
    ...     "a/X.xcodeproj/project.xcworkspace/xcshareddata/swiftpm",
    ...     "Package.resolved",
    ... )
    'a'
    >>> config_dir_for(
    ...     "swift", "X.xcworkspace/xcshareddata/swiftpm", "Package.resolved"
    ... )
    ''
    >>> config_dir_for("swift", "a/swiftpm", "Package.resolved")
    'a/swiftpm'
    >>> config_dir_for("nuget", "app/.config", "dotnet-tools.json")
    'app'
    >>> config_dir_for("nuget", ".config", "dotnet-tools.json")
    ''
    >>> config_dir_for("nuget", ".config/app", "packages.config")
    '.config/app'
    >>> config_dir_for("npm", "app/.config", "package.json")
    'app/.config'
    """
    parts = dir_name.split("/")
    if eco == "devcontainers":
        return devcontainer_dir(dir_name)
    # Dependabot reads `.config/dotnet-tools.json` from the parent directory.
    if eco == "nuget" and parts[-1].lower() == ".config":
        return "/".join(parts[:-1])
    is_catalog = filename.lower() == "libs.versions.toml"
    if eco == "gradle" and is_catalog and parts[-1] == "gradle":
        return "/".join(parts[:-1])
    if eco == "swift" and parts[-2:] == ["xcshareddata", "swiftpm"]:
        for index, part in enumerate(parts):
            if part.endswith((".xcodeproj", ".xcworkspace")):
                return "/".join(parts[:index])
    return dir_name


def parent_dirs(dir_path: str) -> Iterator[str]:
    """Generate the parents of a directory, nearest first.

    :param dir_path: absolute path of a directory, `/` for the root.
    :returns: absolute paths of the parent, grandparent, up to the root `/`.

    >>> list(parent_dirs("/a/b/c"))
    ['/a/b', '/a', '/']
    >>> list(parent_dirs("/a"))
    ['/']
    >>> list(parent_dirs("/"))
    []
    """
    while dir_path != "/":
        dir_path = dirname(dir_path)
        yield dir_path


def has_file(files: dict[str, set[str]], dir_path: str, name: str) -> bool:
    """Check whether a directory has a file, named by a relative path.

    :param files: map of directory paths to the names of files in them.
    :param dir_path: absolute path of the directory to check.
    :param name: file name, or path of the file relative to the directory.
    :returns: True if the directory has the file, otherwise False.

    >>> files = {"/": {"a.toml"}, "/b": {"c.toml"}, "/b/d": {"c.toml"}}
    >>> has_file(files, "/", "a.toml"), has_file(files, "/", "c.toml")
    (True, False)
    >>> has_file(files, "/", "b/c.toml"), has_file(files, "/b", "d/c.toml")
    (True, True)
    >>> has_file(files, "/b/d", "d/c.toml")
    False
    """
    subdir, filename = split(name)
    if subdir:  # Not os.path.join(), as paths always use "/" (even on Windows)
        dir_path = f"{dir_path.rstrip('/')}/{subdir}"
    return filename in files.get(dir_path, ())


def bundle_subdirs(
    ecosystems: dict[str, set[str]], files: dict[str, set[str]]
) -> None:
    """Remove entries covered by a workspace or lockfile in a parent directory.

    A parent covers a subdirectory for an ecosystem if it has all the files
    in one of the roots of a BUNDLE_RULES entry for that ecosystem. A covered
    subdirectory keeps its entry if it has one of that rule's own files, such
    as its own lockfile. See MULTI-PACKAGE.md for the reasoning behind the
    rules. Coverage depends only on `files`, not on the order of `ecosystems`.

    :param ecosystems: map of paths to ecosystem names, modified.
    :param files: map of paths to the BUNDLE_FILES (lowercase) in them.

    >>> def bundled(found, files):
    ...     bundle_subdirs(found, files)
    ...     return {path: sorted(names) for path, names in found.items()}

    A parent with `package.json` and a lockfile covers all its subdirectories
    that don't have a lockfile of their own:

    >>> found = {
    ...     "/": {"npm"},
    ...     "/a": {"npm"},
    ...     "/b": {"npm", "docker"},
    ...     "/b/c": {"npm"},
    ...     "/d": {"npm"},
    ... }
    >>> files = {
    ...     "/": {"package.json", "package-lock.json"},
    ...     "/d": {"package.json", "yarn.lock"},
    ... }
    >>> bundled(found, files)
    {'/': ['npm'], '/b': ['docker'], '/d': ['npm']}

    A lockfile alone doesn't make a workspace root, `bun` needs `package.json`:

    >>> found = {"/": {"bun"}, "/a": {"npm"}}
    >>> bundled(found, {"/": {"bun.lock"}})
    {'/': ['bun'], '/a': ['npm']}
    >>> bundled(found, {"/": {"bun.lock", "package.json"}})
    {'/': ['bun']}

    Some rules need files in a subdirectory of the parent, and others have no
    exceptions for subdirectories with their own files:

    >>> found = {"/": {"gradle", "maven"}, "/a": {"gradle", "maven"}}
    >>> bundled(found, {"/": {"settings.gradle", "pom.xml"}})
    {'/': ['gradle', 'maven'], '/a': ['gradle']}
    >>> found = {"/": {"gradle", "maven"}, "/a": {"gradle", "maven"}}
    >>> files = {
    ...     "/": {"settings.gradle.kts", "pom.xml"},
    ...     "/gradle": {"libs.versions.toml"},
    ...     "/a": {"pom.xml", "settings.gradle"},
    ... }
    >>> bundled(found, files)
    {'/': ['gradle', 'maven']}

    The ecosystem that is covered depends on the rule, not on the lockfile:

    >>> found = {"/": {"uv"}, "/a": {"pip"}, "/b": {"pip"}, "/c": {"cargo"}}
    >>> files = {"/": {"pyproject.toml", "uv.lock"}, "/b": {"poetry.lock"}}
    >>> bundled(found, files)
    {'/': ['uv'], '/b': ['pip'], '/c': ['cargo']}

    Only subdirectories with just gemspecs are covered by a parent `Gemfile`:

    >>> found = {"/": {"bundler"}, "/a": {"bundler"}, "/b": {"bundler"}}
    >>> files = {"/": {"gemfile", "gemfile.lock"}, "/b": {"gemfile"}}
    >>> bundled(found, files)
    {'/': ['bundler'], '/b': ['bundler']}

    Dependabot doesn't support `npm-shrinkwrap.json`, so it never counts:

    >>> found = {"/": {"npm"}, "/a": {"npm"}, "/b": {"npm"}}
    >>> files = {"/": {"package.json", "npm-shrinkwrap.json"}}
    >>> bundled(found, files)
    {'/': ['npm'], '/a': ['npm'], '/b': ['npm']}
    >>> files = {
    ...     "/": {"package.json", "yarn.lock"},
    ...     "/b": {"npm-shrinkwrap.json"},
    ... }
    >>> bundled(found, files)
    {'/': ['npm']}
    """
    for subdir, names in ecosystems.items():
        for rule in BUNDLE_RULES:
            if rule.eco not in names:
                continue
            if any(has_file(files, subdir, name) for name in rule.own):
                continue
            if any(
                all(has_file(files, parent, name) for name in root)
                for parent in parent_dirs(subdir)
                for root in rule.roots
            ):
                names.discard(rule.eco)
    for subdir in [path for path, names in ecosystems.items() if not names]:
        del ecosystems[subdir]


def find_ecosystems(
    path: bytes, ignored: Callable[[str], bool]
) -> dict[str, set[str]]:
    """Find all Dependabot ecosystems in a Git repository.

    :param path: Git repository (parent of `.git` directory) path.
    :param ignored: Matching function that returns whether a path is ignored.
    :returns: A map of relative directory paths to sets of ecosystem types.

    >>> ECOSYSTEM_RE2 is not None  # Regex fail check for FAIL_FAST self-test
    True
    >>> config_dir = join(TESTDIR, b"configured")
    >>> dont_ignore = lambda dir_path: False
    >>> find_ecosystems(config_dir, dont_ignore)  # doctest: +ELLIPSIS
    defaultdict(<class 'set'>, {'/': {'github-actions'}, ...})
    """
    ecosystems = defaultdict(set)
    files = defaultdict(set)  # Files that cover subdirectories (BUNDLE_FILES)
    workflows = GITHUB_WORKFLOWS.decode("utf-8")
    any_files = False
    for file in subprocess.check_output(GIT_LS, cwd=path).splitlines():
        any_files = True
        dir_name, filename = split(file.decode("utf-8"))  # Use fsdecode()?
        if ignored(dir_name):
            continue
        if (lower_name := filename.lower()) in BUNDLE_FILES:
            files[join("/", dir_name)].add(lower_name)
        if match := ECOSYSTEM_RE2.fullmatch(filename):
            # debug print(f"ECOS: {filename} -> {match}", file=sys.stderr)
            for key, val in match.groupdict().items():
                if val is None:
                    continue
                eco = key.replace("_", "-")
                subdir = config_dir_for(eco, dir_name, filename)
                if subdir != dir_name and ignored(subdir):
                    continue
                ecosystems[join("/", subdir)].add(eco)
        if DOT_YML_RE.search(filename.lower()) and dir_name == workflows:
            ecosystems["/"].add(fsdecode(GITHUB_ACTIONS))
    if not any_files:
        msg = f"'{fsdecode(path)}' has no files tracked by Git."
        raise RuntimeError(msg)
    # Checking `winner` presence in a copy of the names set keeps results from
    # being ordering-dependent, init-time SUPPRESSES check prevents cycles.
    for names in ecosystems.values():
        all_names = names.copy()
        for winner, loser in SUPPRESSES.items():
            if winner in all_names:
                names.discard(loser)
    bundle_subdirs(ecosystems, files)
    return ecosystems


# FIXME: Too many local variables (17/15)
# pylint: disable=too-many-locals
def update_dependabot_config(
    config: dict,
    ecosystems: dict[str, Any],
    kept: Callable[[str], bool],
    indent: int = 4,
) -> bool:
    """Update Dependabot configuration with discovered ecosystems.

    Existing configuration is preserved to the greatest extent possible,
    removing entries only if not matched in keepers or found ecosystems.

    :param config: YAML object, with parsed YAML, comments, etc. for updating.
    :param ecosystems: Mapping of paths to package ecosystem names.
    :param kept: Matching function that returns whether path is kept.
    :param indent: column of the keys in an update entry, for comments.
    :returns: True if this function makes changes to the configuration.
    :raises ValueError: if configuration is invalid or is an unknown version.

    >>> (yaml := YAML()).indent(mapping=2, sequence=4, offset=2)
    >>> pp = lambda d: yaml.dump(d, sys.stdout)
    >>> test_conf = {}
    >>> ecos = {"/": {"npm"}}
    >>> dont_keep = lambda dir_path: False
    >>> update_dependabot_config(test_conf, ecos, dont_keep)
    True
    >>> test_conf["version"]
    2
    >>> len(test_conf["updates"])
    1
    >>> list(test_conf["updates"][0].keys())
    ['directory', 'package-ecosystem', 'schedule', 'cooldown']
    >>> update_dependabot_config(test_conf, ecos, dont_keep)
    False
    >>> ecos2 = {
    ...     "/": {"pip"},
    ...     "/test": {"npm"},
    ... }
    >>> update_dependabot_config(test_conf, ecos2, dont_keep)
    True
    >>> pp(test_conf["updates"][1])
    directory: /test
    package-ecosystem: npm
    schedule:
      interval: monthly
    cooldown:
      default-days: 7
    >>> ecos3 = {"/": {"pub"}}
    >>> exclusions = Exclusions(keys=["kept"])
    >>> exclusions.add("kept", "/tes*")
    >>> update_dependabot_config(test_conf, ecos3, exclusions.matcher("kept"))
    True
    >>> pp(test_conf["updates"][0])
    directory: /test
    package-ecosystem: npm
    schedule:
      interval: monthly
    cooldown:
      default-days: 7
    >>> pp(test_conf["updates"][1])
    directory: /
    package-ecosystem: pub
    schedule:
      interval: monthly
    cooldown:
      default-days: 7
    >>> len(test_conf["updates"])
    2
    """
    if config == {}:
        config["version"] = 2
        config["updates"] = create_dependabot_config(ecosystems, indent)
        empty = len(config["updates"]) == 0
        if empty:
            dedup_warn("Not creating Dependabot config that would be empty.")
        return not empty

    validate_dependabot_config(config)
    confs = config["updates"]

    try:
        added = add_missing_confs(config, ecosystems, indent)
        removed = remove_obsolete_confs(confs, ecosystems, kept)
    except (KeyError, TypeError) as config_err:
        msg = "Invalid Dependabot configuration"
        raise ValueError(msg) from config_err
    return added or removed


def add_missing_confs(
    config: dict, ecosystems: dict[str, Any], indent: int = 4
) -> bool:
    """Add configuration for ecosystem directories that no entry covers.

    If an ecosystem has exactly one entry and it uses `directories`, new
    directories join that list. A new ecosystem found in several directories
    gets one `directories` entry. Otherwise each directory gets its own entry.

    :param config: parsed Dependabot configuration.
    :param ecosystems: Mapping of paths to package ecosystem names.
    :param indent: column of the keys in an update entry, for comments.
    :returns: True if this function makes changes to the configuration.
    """
    confs = config["updates"]
    missing = [
        (directory, eco)
        for directory, names in sorted(ecosystems.items())
        for eco in sorted(names)
        if not find_conf(confs, directory, eco)
    ]
    existing: dict[str, list] = defaultdict(list)
    for conf in confs:
        existing[conf["package-ecosystem"]].append(conf)
    new_dirs: dict[str, list[str]] = defaultdict(list)
    for directory, eco in missing:
        new_dirs[eco].append(directory)

    for directory, eco in missing:
        same = existing.get(eco, [])
        if len(same) == 1 and "directories" in same[0]:
            dirs = same[0]["directories"]
            set_items(dirs, [*dirs, directory])
            dedup_warn(f"Added '{directory}' to '{eco}' directories")
        elif not same and len(new_dirs[eco]) > 1:
            if directory == new_dirs[eco][0]:
                add_directories_conf(config, new_dirs[eco], eco, indent)
        else:
            add_conf(config, directory, eco)
    return bool(missing)


def remove_obsolete_confs(
    confs: list, ecosystems: dict[str, Any], kept: Callable[[str], bool]
) -> bool:
    """Remove directories and entries that no longer match any ecosystem.

    A `directories` item stays if it is kept, or if it (or its glob) matches
    a directory with that ecosystem. An entry goes when no directory is left.

    :param confs: list of Dependabot update configurations.
    :param ecosystems: Mapping of paths to package ecosystem names.
    :param kept: Matching function that returns whether path is kept.
    :returns: True if this function makes changes to the configuration.
    """
    changed = False
    obsolete = []
    for conf in confs:
        eco = conf["package-ecosystem"]
        if "directories" not in conf:
            path = conf["directory"]
            if not (kept(path) or eco in ecosystems.get(path, ())):
                obsolete.append((conf, [path]))
            continue
        dirs = conf["directories"]
        found = [path for path, names in ecosystems.items() if eco in names]
        stale = [
            spec
            for spec in dirs
            if not kept(spec)
            and not any(directory_matches(spec, path) for path in found)
        ]
        if len(stale) == len(dirs):
            obsolete.append((conf, stale))
        elif stale:
            set_items(dirs, [spec for spec in dirs if spec not in stale])
            for spec in stale:
                dedup_warn(f"Removed obsolete '{spec}' from '{eco}' entry")
            changed = True
    # Separate removal loop necessary to avoid modifying live iterator.
    for conf, paths in obsolete:
        confs.remove(conf)
        names = "', '".join(paths)
        eco = conf["package-ecosystem"]
        dedup_warn(f"Removed obsolete '{eco}' entry in '{names}'")
        changed = True
    return changed


def is_glob(spec: str) -> bool:
    """Check whether Dependabot expands an item of `directories` as a glob.

    :param spec: directory name or glob from the configuration.
    :returns: True if `spec` has `*`, `?`, or paired `[..]` brackets.
    """
    return "*" in spec or "?" in spec or ("[" in spec and "]" in spec)


def warn_glob_braces(specs: Iterable[str]) -> None:
    r"""Warn about globs that rely on undocumented brace expansion.

    Dependabot only expands braces in globs, and may stop doing so. Reliabot
    may then drop support too.

    :param specs: items of a `directories` list.

    >>> stderr = sys.stderr
    >>> sys.stderr = sys.stdout
    >>> warn_glob_braces(["/a/{b,c}/*"])
    'directories' glob '/a/{b,c}/*' has a '{b,c}' brace expansion
     use separate items instead
    >>> warn_glob_braces(["/a/{backup}/*"])
    'directories' glob '/a/{backup}/*' has unescaped {} braces
     backslash-escape them or avoid glob
    >>> warn_glob_braces(["/a/{b,c}", r"/a/\{b\}/*", "/a/*"])
    >>> sys.stderr = stderr
    """
    for spec in specs:
        if is_glob(spec) and re.search(r"(^|[^\\])[{}]", spec):
            if match := re.search(r"\{[\w/.-]+,[\w/.,-]+\}", spec):
                braces = f"a '{match.group(0)}' brace expansion"
                remedy = "use separate items instead"
            else:
                braces = "unescaped {} braces"
                remedy = "backslash-escape them or avoid glob"
            msg = f"'directories' glob '{spec}' has {braces}\n {remedy}"
            dedup_warn(f"{msg}", msg)


def directory_matches(spec: str, path: str) -> bool:
    r"""Check whether an item of `directories` covers a directory.

    This follows dependabot-core, which treats items containing `*`, `?` or
    `[...]` as globs for Ruby's `Dir.glob` with `File::FNM_DOTMATCH`.

    The translation to a regular expression is done here because Reliabot uses
    RE2 when available. `wcmatch` generates lookaheads, and `glob.translate`
    (Python 3.13+) ends patterns with `\Z` before Python 3.14; RE2 rejects
    both. Neither follows all of the `Dir.glob` rules either.

    :param spec: directory name or glob from the configuration.
    :param path: directory found in the repository, starting with `/`.
    :returns: True if `spec` covers `path`.

    >>> directory_matches("apps/a/", "/apps/a")
    True
    >>> directory_matches("/[z-a]", "/b")
    False
    >>> paths = ["/", "/apps", "/apps/a", "/apps/.b", "/apps/a/c", "/lib"]
    >>> for spec in ("/apps/*", "/apps/**", "/apps/**/*", "**/apps/*", "*"):
    ...     print(spec, [p for p in paths if directory_matches(spec, p)])
    /apps/* ['/apps', '/apps/a', '/apps/.b']
    /apps/** ['/apps', '/apps/a', '/apps/.b']
    /apps/**/* ['/apps', '/apps/a', '/apps/.b', '/apps/a/c']
    **/apps/* ['/apps/a', '/apps/.b']
    * ['/', '/apps', '/lib']
    """
    # TODO: re-evaluate using bespoke match code after 3.13 support ends
    spec = spec.strip("/")
    path = path.strip("/")
    # Dependabot won't expand braces unless other glob characters are present
    if not is_glob(spec):
        return spec == path
    parts = path.split("/") if path else []
    try:
        return any(
            segments_match(glob.split("/"), parts)
            for glob in expand_braces(spec)
        )
    except re.error:  # e.g. a reversed range like [z-a]
        return False


def expand_braces(glob: str) -> list[str]:
    """Expand `{a,b}` alternatives, as `Dir.glob` does before matching.

    :param glob: glob pattern.
    :returns: the patterns without braces.

    >>> expand_braces("{a,b/c}/{d,e}")
    ['a/d', 'a/e', 'b/c/d', 'b/c/e']
    """
    if not (braces := re.search(r"[{]([^{}]*)[}]", glob)):
        return [glob]
    head, tail = glob[: braces.start()], glob[braces.end() :]
    return [
        expanded
        for choice in braces.group(1).split(",")
        for expanded in expand_braces(head + choice + tail)
    ]


def segments_match(
    globs: list[str], parts: list[str], *, literal: bool = True
) -> bool:
    """Match glob path segments against directory path segments.

    :param globs: `/`-separated segments of a pattern without braces.
    :param parts: `/`-separated segments of a directory path.
    :param literal: whether all earlier segments of the pattern were literal.
    :returns: True if they match.
    """
    if not globs:
        return not parts
    glob, rest = globs[0], globs[1:]
    if glob == "**" and rest:  # Zero or more directories.
        # With no directory consumed, only a wildcard can still match ".".
        zero = literal and any(char in rest[0] for char in "*?[")
        return segments_match(rest, parts, literal=zero) or (
            bool(parts) and segments_match(globs, parts[1:], literal=False)
        )
    magic = any(char in glob for char in "*?[")
    regex = re.compile(segment_regex(glob))
    # After a literal prefix, a wildcard also matches "." (the parent itself).
    if (
        magic
        and literal
        and regex.fullmatch(".")
        and segments_match(rest, parts, literal=False)
    ):
        return True
    return (
        bool(parts)
        and regex.fullmatch(parts[0]) is not None
        and segments_match(rest, parts[1:], literal=literal and not magic)
    )


def segment_regex(glob: str) -> str:
    """Translate one path segment of a glob into a regular expression.

    :param glob: pattern for a single file name.
    :returns: an equivalent regular expression.
    """
    parts = []
    for match in re.finditer(r"[*]+|[?]|\[[^]]+\]|.", glob):
        piece = match.group()
        if piece.startswith("*"):
            parts.append(".*")
        elif piece == "?":
            parts.append(".")
        elif len(piece) > 1 and piece.startswith("["):
            body = piece[1:-1].replace("\\", "\\\\")
            if body.startswith("!"):
                body = "^" + body[1:]
            parts.append(f"[{body}]")
        else:
            parts.append(re.escape(piece))
    return "".join(parts)


def set_items(seq: list, items: list[str]) -> None:
    """Replace the items of a YAML list, keeping comments where they belong.

    ruamel.yaml stores the comment lines and blank lines that follow an item
    with that item. Inline comments stay with their item, comment lines stay in
    place, and whatever follows the list stays after its new last item.

    :param seq: list to change in place.
    :param items: new items, in order.
    """
    if not isinstance(seq, CommentedSeq) or not seq.ca.items:
        seq[:] = items
        return

    old = list(seq)
    tokens = {index: entry[0] for index, entry in seq.ca.items.items()}
    inline: dict[str, str] = {}
    below: dict[str, str] = {}
    for index, token in tokens.items():
        if token is None:
            continue
        first, newline, rest = token.value.partition("\n")
        if first:
            inline[old[index]] = first
        below[old[index]] = rest if newline else ""
    tail = below.pop(old[-1], "")
    # Comment lines after a removed item move up to the previous survivor.
    survivor = None
    orphans = ""
    for item in old:
        if item in items:
            survivor = item
        else:
            lines = below.pop(item, "")
            if lines.strip():
                if survivor is None:
                    orphans += lines
                else:
                    below[survivor] += lines
    below[items[-1]] = below.get(items[-1], "") + tail

    seq[:] = items
    seq.ca.items.clear()
    template = next((token for token in tokens.values() if token), None)
    if orphans and template:  # They preceded what is now the first item.
        if seq.ca.comment and seq.ca.comment[1]:
            last = seq.ca.comment[1][-1]
            last.value += orphans
        else:
            token = copy.deepcopy(template)
            token.value = orphans.lstrip(" ")
            token.start_mark.column = len(orphans) - len(token.value)
            seq.ca.comment = [None, [token]]
    for index, item in enumerate(items):
        first = inline.get(item, "")
        rest = below.get(item, "")
        if template is None or not (first or rest):
            continue
        # Copy the item's own token, which records its inline comment column.
        token = copy.deepcopy(
            tokens.get(old.index(item) if item in old else -1) or template
        )
        token.value = f"{first}\n{rest}"
        seq.ca.items[index] = [token, None, None, None]


def check_directories(conf: CommentedMap | dict) -> str | None:
    """Check that an update has a valid `directory` or `directories`.

    :param conf: one entry of the Dependabot `updates` list.
    :returns: the end of an error message, or None if the entry is valid.
    :raises KeyError: if the entry has neither key.

    >>> check_directories({"directory": "/"})
    >>> check_directories({"directories": ["/a", "/b"]})
    >>> check_directories({"directories": "/a"})
    ": update 'directories' isn't a list of strings"
    >>> check_directories({"directory": "/", "directories": ["/a"]})
    ": update has both 'directory' and 'directories'"
    """
    if "directories" not in conf:
        if not isinstance(conf["directory"], str):
            return ": update 'directory' isn't a string"
        return None
    if "directory" in conf:
        return ": update has both 'directory' and 'directories'"
    dirs = conf["directories"]
    if not (
        isinstance(dirs, (CommentedSeq, list))
        and dirs
        and all(isinstance(item, str) for item in dirs)
    ):
        return ": update 'directories' isn't a list of strings"
    warn_glob_braces(dirs)
    return None


def validate_dependabot_config(config: CommentedMap | dict) -> None:
    """Sanity check parsed Dependabot configuration.

    This does not attempt to fully validate the dependabot.yml schema
    (you can use jsonschema and the schemastore dependabot JSON schema)
    but merely checks that required structure is present with correct types.

    :param config: Parsed Dependabot configuration.
    :raises ValueError: if the configuration fails basic sanity checks

    >>> minimal_conf = {
    ...     "version": 3,
    ...     "updates": [
    ...         {
    ...             "directory": "D",
    ...             "package-ecosystem": "P",
    ...             "schedule": {"interval": "I"},
    ...         }
    ...     ],
    ... }
    >>> validate_dependabot_config(minimal_conf)  # doctest: +ELLIPSIS
    Traceback (most recent call last):
    ...
    ValueError: ...Dependabot config... version ...
    >>> minimal_conf["version"] = 2
    >>> validate_dependabot_config(minimal_conf)
    """
    msg = None
    try:
        vers = config["version"]
        if vers != 2:
            msg = f"Dependabot config version '{vers}' – must be 2"
            raise ValueError(msg)
        confs = config["updates"]
        if not isinstance(confs, (CommentedSeq, list)):
            msg = ": 'updates' isn't a list"
        else:
            for conf in confs:
                if msg := check_directories(conf):
                    break
                if not isinstance(conf["package-ecosystem"], str):
                    msg = ": update 'package-ecosystem' isn't a string"
                    break
                if not isinstance(conf["schedule"], (CommentedMap, dict)):
                    msg = ": update 'schedule' isn't a dict"
                    break
                if not isinstance(conf["schedule"]["interval"], str):
                    msg = ": update 'schedule.interval' isn't a string"
                    break
    except TypeError:
        warnings.warn(f"{traceback.format_exc()}", stacklevel=1)
        msg = ""
    except KeyError as key:
        msg = f"Dependabot configuration lacks '{key.args[0]}'"
        raise ValueError(msg) from None
    if msg is not None:
        msg = f"Invalid Dependabot configuration{msg}"
        raise ValueError(msg)


def create_dependabot_config(
    ecosystems: dict[str, set], indent: int = 4
) -> list[dict]:
    """Create a new Dependabot configuration for discovered ecosystems.

    TODO: Use a template mechanism for configuring each ecosystem type

    :param ecosystems: mapping of paths to package ecosystem names.
    :param indent: column of the keys in an update entry, for comments.
    :returns: list of updates entries for parsed YAML Dependabot configuration.

    >>> (yaml := YAML()).indent(mapping=2, sequence=4, offset=2)
    >>> pp = lambda d: yaml.dump(d, sys.stdout)
    >>> updates = create_dependabot_config({"/test": {"npm", "docker"}})
    >>> pp(updates[0])
    directory: /test
    package-ecosystem: docker
    schedule:
      interval: monthly
    cooldown:
      default-days: 7
    >>> pp(updates[1])
    directory: /test
    package-ecosystem: npm
    schedule:
      interval: monthly
    cooldown:
      default-days: 7
    """
    config: dict[str, list[dict]] = {"updates": []}
    add_missing_confs(config, ecosystems, indent)
    return config["updates"]


# noinspection type-hints
def safe_dump(
    config: CommentedMap | CommentedSeq | dict | list,
    settings: dict[str, Any],
    config_stream: IO[Any],  # in practice, always TextIO, but mypy can't tell
) -> None:
    """Safely dump YAML configuration file.

    Dump file to string, and parse it again to ensure that settings are OK.

    If parse fails, dedup_warn and try again with default emitter settings.

    If parse with default settings fails, report an internal error.

    :param config: Parsed and updated YAML structure.
    :param settings: Reliabot settings extracted from YAML comments.
    :param config_stream: IO stream of YAML output file.
    :raises OSError: If there are errors writing the file.
    """
    io_string = StringIO()
    tries = 0
    while tries < 2:
        emitter = YAML(pure=True)
        indents = config_emitter(emitter, settings)
        reset(io_string)
        emitter.dump(config, io_string)
        io_string.seek(0, SEEK_SET)
        try:
            emitter.load(io_string)
        except ParserError as parser_err:
            mapping = indents["mapping"]
            offset = indents["offset"]
            sequence = indents["sequence"]
            indent = f"mapping={mapping} offset={offset} sequence={sequence}"
            if settings == EMITTER_SETTINGS:
                error(f"Can't re-parse YAML with default settings ({indent})")
            else:
                err = "YAML (indent?) error:"
                dedup_warn(f"{err} {indent}:{NLSP}{parser_err!s}")
                settings = EMITTER_SETTINGS
        else:
            emitter.dump(config, config_stream)
            config_stream.truncate()
            break
        tries += 1
    else:
        sys.exit(int(Err.INTERNAL))  # pragma: no cover # error() fail-safe.


def reset(stream: TextIO) -> None:
    """Empty stream (truncate to zero) and rewind to start.

    :param stream: IO stream to reset.
    """
    stream.seek(0, SEEK_SET)
    stream.truncate(0)


def find_conf(update_confs: list[dict], subdir: str, ecosystem: str) -> bool:
    """Find any update config with matching name and directory.

    :param update_confs: list of Dependabot update configurations.
    :param subdir: directory name to match in update configuration.
    :param ecosystem: package-ecosystem name to match in update.
    :returns: True if a matching update configuration is found, else False.
    """
    for uc in update_confs:  # pylint: disable=invalid-name
        if uc["package-ecosystem"] != ecosystem:
            continue
        if "directories" in uc:
            specs = uc["directories"]
            if any(directory_matches(spec, subdir) for spec in specs):
                return True
        elif uc["directory"] == subdir:
            return True
    return False


def add_conf(config: dict, subdir: str, eco: str) -> None:
    """Add new Dependabot config updates entry for directory and ecosystem.

    This adds the entry to the updates list unconditionally; caller should
    check first that this does not duplicate an existing entry.

    TODO: Add template support for additional configuration, like `assignees`.

    :param config: parsed Dependabot configuration.
    :param subdir: directory for Dependabot checks.
    :param eco: package ecosystem type.

    >>> (yaml := YAML()).indent(mapping=2, sequence=4, offset=2)
    >>> pp = lambda d: yaml.dump(d, sys.stdout)
    >>> conf = {"updates": []}
    >>> add_conf(conf, "/", "pub")
    >>> pp(conf["updates"])
      - directory: /
        package-ecosystem: pub
        schedule:
          interval: monthly
        cooldown:
          default-days: 7
    """
    config["updates"].append(
        {
            "directory": subdir,
            "package-ecosystem": eco,
            "schedule": {"interval": DEFAULT_INTERVAL},
            "cooldown": {"default-days": DEFAULT_DAYS},
        }
    )


def add_directories_conf(
    config: dict, subdirs: list[str], eco: str, indent: int = 4
) -> None:
    """Add one `directories` update entry for several directories.

    :param config: parsed Dependabot configuration.
    :param subdirs: directories for Dependabot checks.
    :param eco: package ecosystem type.
    :param indent: column of the keys in an update entry, for the comment.

    >>> conf = {"updates": []}
    >>> add_directories_conf(conf, ["/a", "/b"], "pub")
    >>> YAML().dump(conf, sys.stdout)  # doctest: +ELLIPSIS
    updates:
    - package-ecosystem: pub
        # All directories in one entry ...
        # (the open PR limit ...
        # To give them different options, ...
        # (a directory ...
        # Combining generated PRs ...
      directories:
      - /a
      - /b
      schedule:
        interval: monthly
      cooldown:
        default-days: 7
    """
    entry = CommentedMap()
    entry["package-ecosystem"] = eco
    entry["directories"] = CommentedSeq(subdirs)
    entry["schedule"] = {"interval": DEFAULT_INTERVAL}
    entry["cooldown"] = {"default-days": DEFAULT_DAYS}
    entry.yaml_set_comment_before_after_key(
        "directories", before=DIRECTORIES_COMMENT, indent=indent
    )
    config["updates"].append(entry)


def update_pre_commit_files(subdir: str = ".") -> int:
    """Update reliabot file patterns in pre-commit configurations.

    :param subdir: directory containing `.pre-commit-{config,hooks}.yaml`.
    :returns: one (1) if files were updated, otherwise zero (0).
    """
    modified = 0
    config_files = [PRE_COMMIT_CONFIG, PRE_COMMIT_HOOKS]
    for file in config_files:
        config_file = join(subdir, file)
        try:
            with open(config_file, "r+", encoding="utf-8") as pre_commit:
                if update_pre_commit_file_patterns(pre_commit):
                    dedup_warn(f"Updated '{config_file}'")  # TODO: test for it
                    modified = 1
        except (KeyError, TypeError) as config_err:
            warnings.warn(f"{traceback.format_exc()}", stacklevel=1)
            msg = f"Invalid pre-commit: '{file}'"
            raise ValueError(msg) from config_err
    return Err.UPDATED if modified else 0


def update_reliabot_file_pattern(hook: CommentedMap) -> bool:
    """Update reliabot file pattern in a pre-commit hook.

    :param hook: hook entry in a configuration file.
    :returns: True if it updates the hook, otherwise False.
    :raises KeyError: if the hook lacks 'id' or 'files'.
    """
    if hook["id"] == "reliabot" and hook["files"] != ECOSYSTEM_PATHS_PCRE:
        hook["files"] = ECOSYSTEM_PATHS_PCRE
        return True
    return False


def update_pre_commit_file_patterns(config_file: TextIO) -> bool:
    r"""Update reliabot file patterns in a pre-commit configuration file.

    :param config_file: configuration file text stream.
    :returns: True if the file was modified, otherwise False.
    :raises AttributeError: if file is empty.
    :raises KeyError: if list lacks 'id', map lacks 'repos', 'repo' or 'hooks'.

    >>> import re as pcre  # Python PCRE needed for (?x) in YAML configs.
    >>> _ = pcre.compile(ECOSYSTEM_PATHS_PCRE)
    >>> ECOSYSTEM_FILE_ACTIONS in ECOSYSTEM_PATHS_PCRE
    True
    >>> "?P<" not in ECOSYSTEM_PATHS_PCRE  # Ensure it doesn't have named groups.
    True
    >>> minimal = StringIO("- id: something-else\n")
    >>> update_pre_commit_file_patterns(minimal)
    False
    """
    modified = False
    config = YAML(pure=PURE).load(config_file)
    local = "local"
    if isinstance(config, CommentedMap):
        # Find reliabot hook in pre-commit-config
        repos = config["repos"]
        for repo in repos:
            if repo["repo"] == local:
                for hook in repo["hooks"]:
                    if update_reliabot_file_pattern(hook):
                        modified = True
                        break
                break
    elif isinstance(config, CommentedSeq):
        # Find reliabot hook in pre-commit-hooks
        for hook in config:
            if update_reliabot_file_pattern(hook):
                modified = True
                break
    else:
        unexpected_type = f"Unexpected type '{type(config).__name__}'"
        raise TypeError(unexpected_type)
    if modified:
        reset(config_file)
        settings = extract_settings(config, EMITTER_SETTINGS)
        safe_dump(config, settings, config_file)
    return modified


def config_emitter(emitter: YAML, settings: dict[str, Any]) -> dict[str, int]:
    r"""Apply reliabot YAML format settings to a YAML parser/emitter.

    :param emitter: A ruamel.yaml parser/emitter.
    :param settings: Emitter settings (indentation, width, etc.)
    :returns: dict with indentation settings (mapping, offset, sequence).

    >>> test_emitter = YAML(pure=PURE)
    >>> test_settings = {
    ...     "keep": ["archived"],
    ...     "mapping": 1,
    ...     "offset": 2,
    ...     "sequence": 3,
    ...     "width": 45,
    ...     "yaml-start": False,
    ... }
    >>> config_emitter(test_emitter, test_settings)
    {'mapping': 1, 'offset': 2, 'sequence': 3}
    >>> test_emitter.width
    45
    >>> test_emitter.explicit_start
    False
    """
    indents = dict(EMITTER_INDENTS)
    for key in indents:
        indents[key] = settings[key]
    emitter.explicit_end = False
    emitter.explicit_start = settings["yaml-start"]
    emitter.indent(**indents)
    emitter.preserve_quotes = True
    emitter.width = settings["width"]
    return indents


def fsdecode(path: bytes) -> str:
    """Safely decode filesystem paths, warning of invalid encodings.

    Returns decoded path, or if decoding raises an exception, the Unicode
    object replacement character \ufffc. Most systems that support non-ASCII
    filenames don't raise UnicodeDecodeError, but instead return surrogate
    characters (see PEP 383, https://peps.python.org/pep-0383/ for details).

    TODO: Remove this and refactor as `git ls-files` output is always UTF-8(?)
    The only other filenames used are provided in this code as constants so
    all(?) uses of bytes in this module could be converted to Unicode strings.

    :param path: file path to be decoded.
    :returns: Unicode path string, or U+FFFC if it could not be decoded.

    >>> invalid_bytes = bytes.fromhex("d800f5fd00d8")
    >>> decoded = fsdecode(invalid_bytes)
    >>> decoded == U_FFFC or os.fsencode(decoded) == invalid_bytes
    True
    """
    try:
        if b"/" in path:  # git ls-files output
            return path.decode("utf-8", errors="surrogateescape")
        return os.fsdecode(path)
    except UnicodeDecodeError:  # pragma: no cover
        dedup_warn(f"Bad encoding for '{path.decode(errors='replace')}'")
        return U_FFFC


def self_test() -> int:
    """Run doctests on this script.

    :returns: Zero (0) if all tests passed, otherwise one (1).
    """
    if not sys.warnoptions:
        warnings.simplefilter("default")  # Generate all warnings.
        os.environ["PYTHONWARNINGS"] = "default"  # Also affect subprocesses

    # pylint: disable=import-outside-toplevel,redefined-outer-name
    import doctest  # noqa: PLC0415

    flags = DOCTEST_OPTION_FLAGS
    mod = None
    # Run doctests in an empty context so they start outside any warning scope.
    (failed, tests) = Context().run(doctest.testmod, mod, optionflags=flags)
    if tests == 0:  # pragma: no cover
        # self_test from module wrapper __main__
        mod = sys.modules["reliabot"].reliabot
        (failed, tests) = Context().run(
            doctest.testmod, mod, optionflags=flags
        )
    print(f"Passed {tests - failed} of {tests} doctests.")
    return 1 if failed else 0


X_OPTION_MAP: dict[str, Callable] = {  # Mapping from options to functions.
    DOCTEST_OPT: self_test,
    OPT_UPDATE_PRE_COMMIT: update_pre_commit_files,
}

_CHECK_GIT_REPOSITORY = "check_git_repository"
_CONFIG_EMITTER = "config_emitter"
_EXCLUSIONS_MATCH = "Exclusions.match"
_FIND_ECOSYSTEMS = "find_ecosystems"
_GLOB_PATTERNS = "directory_matches"
_LOAD_ALIASES = "load_dependabot_config"
_MAIN = "main"
_MULTI_DIRECTORY = "update_dependabot_config_directories"
_SAFE_DUMP = "safe_dump"
_UPDATE_PRE_COMMIT_FILE_PATTERNS = "update_pre_commit_file_patterns"
_VALIDATE_DEPENDABOT_CONFIG = "validate_dependabot_config"

__test__ = {
    _CHECK_GIT_REPOSITORY: """
>>> check_git_repository(join(TESTDIR, TEST_NOT_DIR))  # doctest: +ELLIPSIS
Traceback (most recent call last):
...
RuntimeError: 'testdir/not-dir'...
>>> check_git_repository(join(TESTDIR, TEST_NOT_GIT))  # doctest: +ELLIPSIS
Traceback (most recent call last):
...
RuntimeError: 'testdir/not-git' ... Git...
>>> check_git_repository(join(TESTDIR, TEST_WORKTREE_BAD_PREFIX))  # doctest: +ELLIPSIS
Traceback (most recent call last):
...
RuntimeError: ... is not a directory.
>>> stderr = sys.stderr
>>> sys.stderr = sys.stdout  # also capture dedup_warn() worktree notice
>>> try:
...     check_git_repository(join(TESTDIR, TEST_WORKTREE_MISSING))
... except RuntimeError as rt_err:
...     print(rt_err)  # doctest: +ELLIPSIS
On worktree 'testdir/worktree-missing' of 'testdir/does-not-exist'
Bad Git repo ...: worktree gitdir ... is not a directory.
>>> sys.stderr = stderr
""",
    _CONFIG_EMITTER: r"""
>>> test_file = "testdir/github/action.yml"
>>> with open(test_file, "r", encoding="utf-8") as yaml_file:
...     config = YAML(pure=PURE).load(yaml_file)
>>> emitter = YAML(pure=PURE)
>>> # It doesn't seem possible to check stderr warnings from extract_settings.
>>> settings = extract_settings(config, EMITTER_SETTINGS)
>>> indents = config_emitter(emitter, settings)
>>> indents
{'mapping': 9, 'offset': 4, 'sequence': 7}
>>> emitter.width
50
>>> slop = emitter.width + indents["sequence"] / 2  # Wrapping is sloppy.
>>> io_string = StringIO()
>>> emitter.dump(config, io_string)
>>> output = io_string.getvalue()
>>> wrap_regex = "\n[^\n]{" + f"{slop}" + "}\n"
>>> re.compile(wrap_regex).search(output)  # Check width wrap.
""",
    _EXCLUSIONS_MATCH: r"""
>>> dirs = [
...     "",  # root
...     ".hidden-subdir",
...     ".hidden-subdir/sub-subdir",
...     "subdir",
...     "subdir*2",
...     "subdir/sub-subdir",
...     "subdir/sub-subdir2",
...     "subdir2",
...     "subdir2/sub2-subdir",
... ]
>>> hidden_subdirs = ["hidden/sub-subdir"]
>>> not_root = list(dirs).remove("")
>>> subdir2 = ["subdir2", "subdir2/sub2-subdir"]
>>> subdir_subdirs = ["subdir/sub-subdir", "subdir/sub-subdir2"]
>>> path_matches = {
...     "*": not_root,
...     "./*": not_root,
...     ".": [""],
...     "./": dirs,
...     ".hidden-subdir": [".hidden-subdir"],
...     ".hidden-subdir/*": hidden_subdirs,
...     "/": dirs,
...     "/.hidden-subdir//": [],
...     "//": [],
...     "//subdir": [],
...     "/subdir": ["subdir"],
...     "/subdir/": ["subdir"] + subdir_subdirs,
...     "subdir": ["subdir"],
...     "subdir*": subdir_subdirs + subdir2,
...     "subdir*/": [],
...     "subdir*2": ["subdir*2"],
...     "subdir/*": subdir_subdirs,
...     "subdir2/": subdir2,
... }
""",
    # Regex compilation failure test first, for FAIL_FAST self-diagnostic
    _FIND_ECOSYSTEMS: """
>>> for name, regex in ECOS.items():
...     try: _ = re.compile(regex)
...     except re.error as r: print(f"Bad ECOS[{name}] regex: {r}")
>>> dont_ignore = lambda dir_path: False
>>> find_ecosystems(join(TESTDIR, TEST_GIT), dont_ignore)  # doctest: +ELLIPSIS
Traceback (most recent call last):
...
RuntimeError: 'testdir/git' ... Git...
>>> find_ecosystems(fsdecode(join(TESTDIR, TEST_GITHUB)), dont_ignore)
defaultdict(<class 'set'>, {'/': {'github-actions'}})
>>> ecos = find_ecosystems(join(TESTDIR, TEST_CONFIGURED), dont_ignore)
>>> ecos["/"] == {"github-actions"}
True

Running on each fixture tree must not change its Dependabot config.

>>> for tree in (b"configured", b"config-alt", b"config-bis", b"config-ter"):
...     top = join(TESTDIR, tree)
...     conf = load_dependabot_config(join(top, GITHUB_DEPENDABOT))
...     want = {(u["directory"], u["package-ecosystem"]) for u in conf["updates"]}
...     found = find_ecosystems(top, dont_ignore)
...     got = {(path, eco) for path, names in found.items() for eco in names}
...     for path, eco in sorted(got - want):
...         print(f"{fsdecode(tree)}: unwanted '{eco}' in {path}")
...     for path, eco in sorted(want - got):
...         print(f"{fsdecode(tree)}: missing '{eco}' in {path}")
...     if update_dependabot_config(conf, found, dont_ignore):
...         print(f"{fsdecode(tree)}: configuration would be updated")

>>> ecos = find_ecosystems(join(TESTDIR, TEST_CONFIGURED), dont_ignore)
>>> for key in ECOS:
...     eco = key.replace("_", "-")
...     subdir = "/" + eco
...     if eco not in ecos[subdir]:
...         print(f"'{eco}' not found in {subdir}")

Check each fixture file, reporting any that don't match for their directory's
ecosystem (lockfiles, companion files, and names that should not match).

>>> for config in ("configured", "config-alt", "config-bis", "config-ter"):
...     top = join("testdir", config)
...     for path in subprocess.check_output(GIT_LS, cwd=top, text=True).split():
...         eco = path.split("/")[0]
...         match = ECOSYSTEM_RE2.fullmatch(basename(path))
...         key = eco.replace("-", "_")
...         if eco != ".github" and not (match and match.groupdict()[key]):
...             print(f"{config}/{path}")
configured/apm/apm.lock.yaml
configured/bun/package.json
configured/devcontainers/.devcontainer/devcontainer-lock.json
configured/helm/values.yaml
configured/julia/Manifest.toml
configured/opentofu/.terraform.lock.hcl
configured/pip/pylock.toml
configured/uv/pyproject.toml
config-alt/bun/package.json
config-alt/bun/packages/example/package.json
config-alt/conda/meta.yaml
config-alt/gradle/settings.gradle.kts
config-alt/pip/pylock.dev.toml
config-alt/swift/project.pbxproj
config-alt/uv/packages/example/pyproject.toml
config-alt/uv/pyproject.toml
config-bis/bun/package.json
config-bis/conda/recipe.yaml
config-bis/nuget/NuGetXConfig
config-bis/pip/pdm.lock
config-ter/bazel/MODULE.bazel.lock
config-ter/conda/spec-file.txt
""",
    _LOAD_ALIASES: r"""
>>> with tempfile.TemporaryDirectory() as temp:
...     path = os.path.join(temp, "dependabot.yml")
...     with open(path, "w", encoding="utf-8") as yml:
...         _ = yml.write("a: &dirs [/a]\nb: *dirs\n")
...     load_dependabot_config(os.fsencode(path))
Traceback (most recent call last):
...
ValueError: YAML alias '*dirs' on line 2: Dependabot doesn't support aliases
""",
    _MAIN: r"""
>>> stderr = sys.stderr
>>> sys.stderr = sys.stdout  # also capture dedup_warn() stderr messages
>>> main(["reliabot"])
Traceback (most recent call last):
...
SystemExit: 2
>>> main(["reliabot", "-not-a-valid-option"])
Traceback (most recent call last):
...
SystemExit: 2
>>> main(["reliabot", "--"])
Traceback (most recent call last):
...
SystemExit: 2
>>> main(["reliabot", "too-many", "args"])
Traceback (most recent call last):
...
SystemExit: 2
>>> main(["reliabot", "--", "too-many", "args"])
Traceback (most recent call last):
...
SystemExit: 2
>>> try:
...     os.remove("testdir/git/.github/dependabot.yml")
... except (FileNotFoundError, NotADirectoryError):
...     pass
>>> main(["reliabot", "--", "testdir/git"])
'testdir/git' has no files tracked by Git.
<Err.RUNTIME: 1>
>>> if not sys.warnoptions:
...     sys.warnoptions = ["default"]
>>> sys.warnoptions
['default']
>>> badlink = "testdir/badlink/.github/dependabot.yml"
>>> if os.path.exists(badlink) or os.path.islink(badlink):
...     os.unlink(badlink)
>>> os.symlink("notdir/notfile", badlink)
>>> main(["reliabot", "--insecure", "testdir/badlink"])  # doctest: +ELLIPSIS
Creating 'testdir/badlink/.github/dependabot.yml'...
No such file or directory
Failed to write configuration file:
 No such file or directory: 'testdir/badlink/.github/dependabot.yml' in ...
<Err.RUNTIME: 1>
>>> os.unlink(badlink)
>>> os.symlink("notdir/notfile", badlink)
>>> main(["reliabot", "testdir/badlink"])  # doctest: +ELLIPSIS
Creating 'testdir/badlink/.github/dependabot.yml'...
0
>>> os.path.islink(badlink)  # Broken symlink replaced with regular file
False
>>> os.unlink(badlink)
>>> target_file = "testdir/target.yml"
>>> with open(target_file, "w", encoding="utf-8") as tf:
...     lines = ["version: 2"]
...     lines.append("updates:")
...     lines.append("- directory: /")
...     lines.append("  package-ecosystem: npm")
...     lines.append("  schedule:")
...     lines.append("    interval: monthly")
...     lines.append("  cooldown:")
...     lines.append("    default-days: 7")
...     valid_target = "\n".join(lines)
...     _ = tf.write(valid_target)
>>> os.symlink("../../target.yml", badlink)
>>> main(["reliabot", "testdir/badlink"])  # doctest: +ELLIPSIS
Removed obsolete 'npm' entry in '/'
Updating 'testdir/badlink/.github/dependabot.yml'...
0
>>> os.path.islink(badlink)  # Symlink was replaced with a new regular file
False
>>> with open(target_file, "r", encoding="utf-8") as tf:
...     tf.read() == valid_target  # Target file was not modified
True
>>> os.unlink(badlink)
>>> os.symlink("../../target.yml", badlink)
>>> main(["reliabot", "--insecure", "testdir/badlink"])  # doctest: +ELLIPSIS
Removed obsolete 'npm' entry in '/'
Updating 'testdir/badlink/.github/dependabot.yml'...
0
>>> os.path.islink(badlink)  # Insecure update preserved symlink
True
>>> with open(target_file, "r", encoding="utf-8") as tf:
...     "package-ecosystem: terraform" in tf.read()  # Target file was modified
True
>>> os.unlink(badlink)
>>> os.unlink(target_file)
>>> env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
>>> for options in ([], ["--insecure"]):  # A missing .github gets created.
...     with tempfile.TemporaryDirectory() as repo:
...         _ = subprocess.check_output(["git", "init", "-q", repo], env=env)
...         open(join(repo, "package.json"), "w").close()
...         add = ["git", "-C", repo, "add", "package.json"]
...         _ = subprocess.check_output(add, env=env)
...         result = main(["reliabot", *options, repo])
...         print(result, exists(join(repo, ".github", "dependabot.yml")))
... # doctest: +ELLIPSIS
Creating '.../.github/dependabot.yml'...
0 True
Creating '.../.github/dependabot.yml'...
0 True
>>> invalid_file = "testdir/github/.github/dependabot.yml"
>>> bad_yaml = "secret_password_12345: {invalid_yaml\n"
>>> with open(invalid_file, "w", encoding="utf-8") as f:
...     _ = f.write(bad_yaml)
>>> main(["reliabot", "testdir/github"])  # doctest: +ELLIPSIS
while parsing a flow mapping
<Err.CONFIG: 3>
>>> with open(invalid_file, "r", encoding="utf-8") as f:
...     f.read() == bad_yaml  # No data written on parse error
True
>>> sys.stderr = stderr
>>> os.unlink(invalid_file)
""",
    # https://github.com/dupuy/reliabot/issues/584
    _MULTI_DIRECTORY: r"""
>>> yaml = YAML()
>>> yaml.indent(mapping=2, sequence=4, offset=2)
>>> conf = yaml.load('''\
... version: 2
... updates:
...   - package-ecosystem: terraform
...     directories:
...       - /old  # inline old
...       # about a
...       - /a  # inline a
...     schedule:
...       interval: weekly
...
...   # about npm
...   - package-ecosystem: npm
...     directory: /web
...     schedule:
...       interval: weekly
... ''')
>>> ecos = {"/a": {"terraform"}, "/b": {"terraform"}, "/web": {"npm"}}
>>> dont_keep = lambda path: False
>>> stderr = sys.stderr
>>> sys.stderr = sys.stdout
>>> update_dependabot_config(conf, ecos, dont_keep)
Added '/b' to 'terraform' directories
Removed obsolete '/old' from 'terraform' entry
True
>>> yaml.dump(conf, sys.stdout)
version: 2
updates:
  - package-ecosystem: terraform
    directories:
      # about a
      - /a  # inline a
      - /b
    schedule:
      interval: weekly
<BLANKLINE>
  # about npm
  - package-ecosystem: npm
    directory: /web
    schedule:
      interval: weekly
>>> update_dependabot_config(conf, ecos, dont_keep)
False

With several entries for an ecosystem, a new directory gets its own entry.
A glob covers new matching directories.

>>> globs = ["/apps/*", "/gone"]
>>> weekly = {"interval": "weekly"}
>>> conf = {"version": 2, "updates": [
...     {"package-ecosystem": "npm", "directories": list(globs), "schedule": weekly},
...     {"package-ecosystem": "pip", "directories": list(globs), "schedule": weekly},
...     {"package-ecosystem": "npm", "directory": "/web", "schedule": weekly},
... ]}
>>> ecos = {"/apps/a": {"npm"}, "/gone": {"pip"}, "/web": {"npm"},
...         "/tool": {"npm"}}
>>> update_dependabot_config(conf, ecos, dont_keep)
Removed obsolete '/gone' from 'npm' entry
Removed obsolete '/apps/*' from 'pip' entry
True
>>> [u.get("directories", u.get("directory")) for u in conf["updates"]]
[['/apps/*'], ['/gone'], '/web', '/tool']

An entry goes when none of its directories remain, unless "keep" matches.

>>> keep = Exclusions(["keep"])
>>> keep.add("keep", "apps/")
>>> update_dependabot_config(conf, {"/web": {"npm"}, "/tool": {"npm"}},
...                          keep.matcher("keep"))
Removed obsolete 'pip' entry in '/gone'
True
>>> sys.stderr = stderr
""",
    # Expected results were generated with Ruby 3.3.6, using
    # Dir.glob(pattern, File::FNM_DOTMATCH) and keeping only directories.
    _GLOB_PATTERNS: r"""
>>> paths = '''
... / /.github /.github/w /apps /apps/.b /apps/a /apps/a/c /apps/x1 /apps/x1/y
... /lib /libs /libs/z /x /x/apps /x/apps/q
... '''.split()
>>> expected = {  # matched directories: patterns
...     '''/ /.github /apps /lib /libs /x''':
...     '''* **''',
...     "":
...     '''x? x[!2] apps/lib* */c a/* a/** a/x? a/lib* a/[al]* a/.* a/x[!2]
...     x?/apps x?/* x?/** x?/a x?/x? x?/lib* x?/[al]* x?/{lib,apps} x?/.* x?/c
...     x?/x[!2] lib*/apps lib*/a lib*/x? lib*/lib* lib*/[al]* lib*/{lib,apps}
...     lib*/.* lib*/c lib*/x[!2] [al]*/apps [al]*/lib* [al]*/{lib,apps}
...     [al]*/c {lib,apps}/lib* .*/a .*/x? .*/c .*/x[!2] c/* c/** c/x? c/lib*
...     c/[al]* c/.* c/x[!2] x[!2]/apps x[!2]/* x[!2]/** x[!2]/a x[!2]/x?
...     x[!2]/lib* x[!2]/[al]* x[!2]/{lib,apps} x[!2]/.* x[!2]/c x[!2]/x[!2]
...     apps/apps/* apps/apps/** apps/apps/x? apps/apps/lib* apps/apps/[al]*
...     apps/apps/.* apps/apps/x[!2] apps/*/apps apps/*/lib* apps/*/{lib,apps}
...     apps/**/apps apps/**/lib* apps/**/{lib,apps} apps/a/x? apps/a/lib*
...     apps/a/[al]* apps/a/x[!2] apps/x?/apps apps/x?/a apps/x?/x?
...     apps/x?/lib* apps/x?/[al]* apps/x?/{lib,apps} apps/x?/.* apps/x?/c
...     apps/x?/x[!2] apps/lib*/apps apps/lib*/* apps/lib*/** apps/lib*/a
...     apps/lib*/x? apps/lib*/lib* apps/lib*/[al]* apps/lib*/{lib,apps}
...     apps/lib*/.* apps/lib*/c apps/lib*/x[!2] apps/[al]*/apps apps/[al]*/a
...     apps/[al]*/x? apps/[al]*/lib* apps/[al]*/[al]* apps/[al]*/{lib,apps}
...     apps/[al]*/.* apps/[al]*/x[!2] apps/{lib,apps}/* apps/{lib,apps}/**
...     apps/{lib,apps}/x? apps/{lib,apps}/lib* apps/{lib,apps}/[al]*
...     apps/{lib,apps}/.* apps/{lib,apps}/x[!2] apps/.*/apps apps/.*/lib*
...     apps/.*/{lib,apps} apps/.*/c apps/c/* apps/c/** apps/c/x? apps/c/lib*
...     apps/c/[al]* apps/c/.* apps/c/x[!2] apps/x[!2]/apps apps/x[!2]/a
...     apps/x[!2]/x? apps/x[!2]/lib* apps/x[!2]/[al]* apps/x[!2]/{lib,apps}
...     apps/x[!2]/.* apps/x[!2]/c apps/x[!2]/x[!2] */apps/apps */apps/lib*
...     */apps/{lib,apps} */apps/c */*/lib* */a/apps */a/a */a/x? */a/lib*
...     */a/[al]* */a/{lib,apps} */a/.* */a/x[!2] */x?/apps */x?/a */x?/x?
...     */x?/lib* */x?/[al]* */x?/{lib,apps} */x?/.* */x?/c */x?/x[!2]
...     */lib*/apps */lib*/a */lib*/x? */lib*/lib* */lib*/[al]*
...     */lib*/{lib,apps} */lib*/.* */lib*/c */lib*/x[!2] */[al]*/apps
...     */[al]*/lib* */[al]*/{lib,apps} */{lib,apps}/apps */{lib,apps}/lib*
...     */{lib,apps}/{lib,apps} */{lib,apps}/c */.*/apps */.*/a */.*/x?
...     */.*/lib* */.*/[al]* */.*/{lib,apps} */.*/.* */.*/c */.*/x[!2] */c/apps
...     */c/* */c/** */c/a */c/x? */c/lib* */c/[al]* */c/{lib,apps} */c/.*
...     */c/c */c/x[!2] */x[!2]/apps */x[!2]/a */x[!2]/x? */x[!2]/lib*
...     */x[!2]/[al]* */x[!2]/{lib,apps} */x[!2]/.* */x[!2]/c */x[!2]/x[!2]
...     **/apps/apps **/apps/lib* **/apps/{lib,apps} **/apps/c **/a/apps **/a/a
...     **/a/x? **/a/lib* **/a/[al]* **/a/{lib,apps} **/a/.* **/a/x[!2]
...     **/x?/apps **/x?/a **/x?/x? **/x?/lib* **/x?/[al]* **/x?/{lib,apps}
...     **/x?/.* **/x?/c **/x?/x[!2] **/lib*/apps **/lib*/a **/lib*/x?
...     **/lib*/lib* **/lib*/[al]* **/lib*/{lib,apps} **/lib*/.* **/lib*/c
...     **/lib*/x[!2] **/[al]*/apps **/[al]*/lib* **/[al]*/{lib,apps}
...     **/{lib,apps}/apps **/{lib,apps}/lib* **/{lib,apps}/{lib,apps}
...     **/{lib,apps}/c **/.*/a **/.*/x? **/.*/c **/.*/x[!2] **/c/apps **/c/*
...     **/c/** **/c/a **/c/x? **/c/lib* **/c/[al]* **/c/{lib,apps} **/c/.*
...     **/c/c **/c/x[!2] **/x[!2]/apps **/x[!2]/a **/x[!2]/x? **/x[!2]/lib*
...     **/x[!2]/[al]* **/x[!2]/{lib,apps} **/x[!2]/.* **/x[!2]/c
...     **/x[!2]/x[!2] a/apps/* a/apps/** a/apps/x? a/apps/lib* a/apps/[al]*
...     a/apps/.* a/apps/x[!2] a/*/apps a/*/* a/*/** a/*/a a/*/x? a/*/lib*
...     a/*/[al]* a/*/{lib,apps} a/*/.* a/*/c a/*/x[!2] a/**/apps a/**/*
...     a/**/** a/**/a a/**/x? a/**/lib* a/**/[al]* a/**/{lib,apps} a/**/.*
...     a/**/c a/**/x[!2] a/a/* a/a/** a/a/x? a/a/lib* a/a/[al]* a/a/.*
...     a/a/x[!2] a/x?/apps a/x?/* a/x?/** a/x?/a a/x?/x? a/x?/lib* a/x?/[al]*
...     a/x?/{lib,apps} a/x?/.* a/x?/c a/x?/x[!2] a/lib*/apps a/lib*/*
...     a/lib*/** a/lib*/a a/lib*/x? a/lib*/lib* a/lib*/[al]* a/lib*/{lib,apps}
...     a/lib*/.* a/lib*/c a/lib*/x[!2] a/[al]*/apps a/[al]*/* a/[al]*/**
...     a/[al]*/a a/[al]*/x? a/[al]*/lib* a/[al]*/[al]* a/[al]*/{lib,apps}
...     a/[al]*/.* a/[al]*/c a/[al]*/x[!2] a/{lib,apps}/* a/{lib,apps}/**
...     a/{lib,apps}/x? a/{lib,apps}/lib* a/{lib,apps}/[al]* a/{lib,apps}/.*
...     a/{lib,apps}/x[!2] a/.*/apps a/.*/* a/.*/** a/.*/a a/.*/x? a/.*/lib*
...     a/.*/[al]* a/.*/{lib,apps} a/.*/.* a/.*/c a/.*/x[!2] a/c/* a/c/**
...     a/c/x? a/c/lib* a/c/[al]* a/c/.* a/c/x[!2] a/x[!2]/apps a/x[!2]/*
...     a/x[!2]/** a/x[!2]/a a/x[!2]/x? a/x[!2]/lib* a/x[!2]/[al]*
...     a/x[!2]/{lib,apps} a/x[!2]/.* a/x[!2]/c a/x[!2]/x[!2] x?/apps/apps
...     x?/apps/* x?/apps/** x?/apps/a x?/apps/x? x?/apps/lib* x?/apps/[al]*
...     x?/apps/{lib,apps} x?/apps/.* x?/apps/c x?/apps/x[!2] x?/*/apps x?/*/*
...     x?/*/** x?/*/a x?/*/x? x?/*/lib* x?/*/[al]* x?/*/{lib,apps} x?/*/.*
...     x?/*/c x?/*/x[!2] x?/**/apps x?/**/* x?/**/** x?/**/a x?/**/x?
...     x?/**/lib* x?/**/[al]* x?/**/{lib,apps} x?/**/.* x?/**/c x?/**/x[!2]
...     x?/a/apps x?/a/* x?/a/** x?/a/a x?/a/x? x?/a/lib* x?/a/[al]*
...     x?/a/{lib,apps} x?/a/.* x?/a/c x?/a/x[!2] x?/x?/apps x?/x?/* x?/x?/**
...     x?/x?/a x?/x?/x? x?/x?/lib* x?/x?/[al]* x?/x?/{lib,apps} x?/x?/.*
...     x?/x?/c x?/x?/x[!2] x?/lib*/apps x?/lib*/* x?/lib*/** x?/lib*/a
...     x?/lib*/x? x?/lib*/lib* x?/lib*/[al]* x?/lib*/{lib,apps} x?/lib*/.*
...     x?/lib*/c x?/lib*/x[!2] x?/[al]*/apps x?/[al]*/* x?/[al]*/** x?/[al]*/a
...     x?/[al]*/x? x?/[al]*/lib* x?/[al]*/[al]* x?/[al]*/{lib,apps}
...     x?/[al]*/.* x?/[al]*/c x?/[al]*/x[!2] x?/{lib,apps}/apps
...     x?/{lib,apps}/* x?/{lib,apps}/** x?/{lib,apps}/a x?/{lib,apps}/x?
...     x?/{lib,apps}/lib* x?/{lib,apps}/[al]* x?/{lib,apps}/{lib,apps}
...     x?/{lib,apps}/.* x?/{lib,apps}/c x?/{lib,apps}/x[!2] x?/.*/apps x?/.*/*
...     x?/.*/** x?/.*/a x?/.*/x? x?/.*/lib* x?/.*/[al]* x?/.*/{lib,apps}
...     x?/.*/.* x?/.*/c x?/.*/x[!2] x?/c/apps x?/c/* x?/c/** x?/c/a x?/c/x?
...     x?/c/lib* x?/c/[al]* x?/c/{lib,apps} x?/c/.* x?/c/c x?/c/x[!2]
...     x?/x[!2]/apps x?/x[!2]/* x?/x[!2]/** x?/x[!2]/a x?/x[!2]/x?
...     x?/x[!2]/lib* x?/x[!2]/[al]* x?/x[!2]/{lib,apps} x?/x[!2]/.* x?/x[!2]/c
...     x?/x[!2]/x[!2] lib*/apps/apps lib*/apps/* lib*/apps/** lib*/apps/a
...     lib*/apps/x? lib*/apps/lib* lib*/apps/[al]* lib*/apps/{lib,apps}
...     lib*/apps/.* lib*/apps/c lib*/apps/x[!2] lib*/*/apps lib*/*/* lib*/*/**
...     lib*/*/a lib*/*/x? lib*/*/lib* lib*/*/[al]* lib*/*/{lib,apps} lib*/*/.*
...     lib*/*/c lib*/*/x[!2] lib*/**/apps lib*/**/a lib*/**/x? lib*/**/lib*
...     lib*/**/[al]* lib*/**/{lib,apps} lib*/**/.* lib*/**/c lib*/**/x[!2]
...     lib*/a/apps lib*/a/* lib*/a/** lib*/a/a lib*/a/x? lib*/a/lib*
...     lib*/a/[al]* lib*/a/{lib,apps} lib*/a/.* lib*/a/c lib*/a/x[!2]
...     lib*/x?/apps lib*/x?/* lib*/x?/** lib*/x?/a lib*/x?/x? lib*/x?/lib*
...     lib*/x?/[al]* lib*/x?/{lib,apps} lib*/x?/.* lib*/x?/c lib*/x?/x[!2]
...     lib*/lib*/apps lib*/lib*/* lib*/lib*/** lib*/lib*/a lib*/lib*/x?
...     lib*/lib*/lib* lib*/lib*/[al]* lib*/lib*/{lib,apps} lib*/lib*/.*
...     lib*/lib*/c lib*/lib*/x[!2] lib*/[al]*/apps lib*/[al]*/* lib*/[al]*/**
...     lib*/[al]*/a lib*/[al]*/x? lib*/[al]*/lib* lib*/[al]*/[al]*
...     lib*/[al]*/{lib,apps} lib*/[al]*/.* lib*/[al]*/c lib*/[al]*/x[!2]
...     lib*/{lib,apps}/apps lib*/{lib,apps}/* lib*/{lib,apps}/**
...     lib*/{lib,apps}/a lib*/{lib,apps}/x? lib*/{lib,apps}/lib*
...     lib*/{lib,apps}/[al]* lib*/{lib,apps}/{lib,apps} lib*/{lib,apps}/.*
...     lib*/{lib,apps}/c lib*/{lib,apps}/x[!2] lib*/.*/apps lib*/.*/*
...     lib*/.*/** lib*/.*/a lib*/.*/x? lib*/.*/lib* lib*/.*/[al]*
...     lib*/.*/{lib,apps} lib*/.*/.* lib*/.*/c lib*/.*/x[!2] lib*/c/apps
...     lib*/c/* lib*/c/** lib*/c/a lib*/c/x? lib*/c/lib* lib*/c/[al]*
...     lib*/c/{lib,apps} lib*/c/.* lib*/c/c lib*/c/x[!2] lib*/x[!2]/apps
...     lib*/x[!2]/* lib*/x[!2]/** lib*/x[!2]/a lib*/x[!2]/x? lib*/x[!2]/lib*
...     lib*/x[!2]/[al]* lib*/x[!2]/{lib,apps} lib*/x[!2]/.* lib*/x[!2]/c
...     lib*/x[!2]/x[!2] [al]*/apps/apps [al]*/apps/* [al]*/apps/**
...     [al]*/apps/a [al]*/apps/x? [al]*/apps/lib* [al]*/apps/[al]*
...     [al]*/apps/{lib,apps} [al]*/apps/.* [al]*/apps/c [al]*/apps/x[!2]
...     [al]*/*/apps [al]*/*/a [al]*/*/x? [al]*/*/lib* [al]*/*/[al]*
...     [al]*/*/{lib,apps} [al]*/*/.* [al]*/*/x[!2] [al]*/**/apps [al]*/**/lib*
...     [al]*/**/{lib,apps} [al]*/a/apps [al]*/a/a [al]*/a/x? [al]*/a/lib*
...     [al]*/a/[al]* [al]*/a/{lib,apps} [al]*/a/.* [al]*/a/x[!2] [al]*/x?/apps
...     [al]*/x?/a [al]*/x?/x? [al]*/x?/lib* [al]*/x?/[al]* [al]*/x?/{lib,apps}
...     [al]*/x?/.* [al]*/x?/c [al]*/x?/x[!2] [al]*/lib*/apps [al]*/lib*/*
...     [al]*/lib*/** [al]*/lib*/a [al]*/lib*/x? [al]*/lib*/lib*
...     [al]*/lib*/[al]* [al]*/lib*/{lib,apps} [al]*/lib*/.* [al]*/lib*/c
...     [al]*/lib*/x[!2] [al]*/[al]*/apps [al]*/[al]*/a [al]*/[al]*/x?
...     [al]*/[al]*/lib* [al]*/[al]*/[al]* [al]*/[al]*/{lib,apps}
...     [al]*/[al]*/.* [al]*/[al]*/x[!2] [al]*/{lib,apps}/apps
...     [al]*/{lib,apps}/* [al]*/{lib,apps}/** [al]*/{lib,apps}/a
...     [al]*/{lib,apps}/x? [al]*/{lib,apps}/lib* [al]*/{lib,apps}/[al]*
...     [al]*/{lib,apps}/{lib,apps} [al]*/{lib,apps}/.* [al]*/{lib,apps}/c
...     [al]*/{lib,apps}/x[!2] [al]*/.*/apps [al]*/.*/* [al]*/.*/** [al]*/.*/a
...     [al]*/.*/x? [al]*/.*/lib* [al]*/.*/[al]* [al]*/.*/{lib,apps}
...     [al]*/.*/.* [al]*/.*/c [al]*/.*/x[!2] [al]*/c/apps [al]*/c/* [al]*/c/**
...     [al]*/c/a [al]*/c/x? [al]*/c/lib* [al]*/c/[al]* [al]*/c/{lib,apps}
...     [al]*/c/.* [al]*/c/c [al]*/c/x[!2] [al]*/x[!2]/apps [al]*/x[!2]/a
...     [al]*/x[!2]/x? [al]*/x[!2]/lib* [al]*/x[!2]/[al]*
...     [al]*/x[!2]/{lib,apps} [al]*/x[!2]/.* [al]*/x[!2]/c [al]*/x[!2]/x[!2]
...     {lib,apps}/apps/* {lib,apps}/apps/** {lib,apps}/apps/x?
...     {lib,apps}/apps/lib* {lib,apps}/apps/[al]* {lib,apps}/apps/.*
...     {lib,apps}/apps/x[!2] {lib,apps}/*/apps {lib,apps}/*/lib*
...     {lib,apps}/*/{lib,apps} {lib,apps}/**/apps {lib,apps}/**/lib*
...     {lib,apps}/**/{lib,apps} {lib,apps}/a/x? {lib,apps}/a/lib*
...     {lib,apps}/a/[al]* {lib,apps}/a/x[!2] {lib,apps}/x?/apps
...     {lib,apps}/x?/a {lib,apps}/x?/x? {lib,apps}/x?/lib* {lib,apps}/x?/[al]*
...     {lib,apps}/x?/{lib,apps} {lib,apps}/x?/.* {lib,apps}/x?/c
...     {lib,apps}/x?/x[!2] {lib,apps}/lib*/apps {lib,apps}/lib*/*
...     {lib,apps}/lib*/** {lib,apps}/lib*/a {lib,apps}/lib*/x?
...     {lib,apps}/lib*/lib* {lib,apps}/lib*/[al]* {lib,apps}/lib*/{lib,apps}
...     {lib,apps}/lib*/.* {lib,apps}/lib*/c {lib,apps}/lib*/x[!2]
...     {lib,apps}/[al]*/apps {lib,apps}/[al]*/a {lib,apps}/[al]*/x?
...     {lib,apps}/[al]*/lib* {lib,apps}/[al]*/[al]*
...     {lib,apps}/[al]*/{lib,apps} {lib,apps}/[al]*/.* {lib,apps}/[al]*/x[!2]
...     {lib,apps}/{lib,apps}/* {lib,apps}/{lib,apps}/**
...     {lib,apps}/{lib,apps}/x? {lib,apps}/{lib,apps}/lib*
...     {lib,apps}/{lib,apps}/[al]* {lib,apps}/{lib,apps}/.*
...     {lib,apps}/{lib,apps}/x[!2] {lib,apps}/.*/apps {lib,apps}/.*/lib*
...     {lib,apps}/.*/{lib,apps} {lib,apps}/.*/c {lib,apps}/c/* {lib,apps}/c/**
...     {lib,apps}/c/x? {lib,apps}/c/lib* {lib,apps}/c/[al]* {lib,apps}/c/.*
...     {lib,apps}/c/x[!2] {lib,apps}/x[!2]/apps {lib,apps}/x[!2]/a
...     {lib,apps}/x[!2]/x? {lib,apps}/x[!2]/lib* {lib,apps}/x[!2]/[al]*
...     {lib,apps}/x[!2]/{lib,apps} {lib,apps}/x[!2]/.* {lib,apps}/x[!2]/c
...     {lib,apps}/x[!2]/x[!2] .*/apps/apps .*/apps/lib* .*/apps/{lib,apps}
...     .*/apps/c .*/*/lib* .*/*/c .*/a/apps .*/a/* .*/a/** .*/a/a .*/a/x?
...     .*/a/lib* .*/a/[al]* .*/a/{lib,apps} .*/a/.* .*/a/c .*/a/x[!2]
...     .*/x?/apps .*/x?/* .*/x?/** .*/x?/a .*/x?/x? .*/x?/lib* .*/x?/[al]*
...     .*/x?/{lib,apps} .*/x?/.* .*/x?/c .*/x?/x[!2] .*/lib*/apps .*/lib*/a
...     .*/lib*/x? .*/lib*/lib* .*/lib*/[al]* .*/lib*/{lib,apps} .*/lib*/.*
...     .*/lib*/c .*/lib*/x[!2] .*/[al]*/apps .*/[al]*/lib* .*/[al]*/{lib,apps}
...     .*/[al]*/c .*/{lib,apps}/apps .*/{lib,apps}/lib*
...     .*/{lib,apps}/{lib,apps} .*/{lib,apps}/c .*/.*/apps .*/.*/a .*/.*/x?
...     .*/.*/lib* .*/.*/[al]* .*/.*/{lib,apps} .*/.*/.* .*/.*/c .*/.*/x[!2]
...     .*/c/apps .*/c/* .*/c/** .*/c/a .*/c/x? .*/c/lib* .*/c/[al]*
...     .*/c/{lib,apps} .*/c/.* .*/c/c .*/c/x[!2] .*/x[!2]/apps .*/x[!2]/*
...     .*/x[!2]/** .*/x[!2]/a .*/x[!2]/x? .*/x[!2]/lib* .*/x[!2]/[al]*
...     .*/x[!2]/{lib,apps} .*/x[!2]/.* .*/x[!2]/c .*/x[!2]/x[!2] c/apps/*
...     c/apps/** c/apps/x? c/apps/lib* c/apps/[al]* c/apps/.* c/apps/x[!2]
...     c/*/apps c/*/* c/*/** c/*/a c/*/x? c/*/lib* c/*/[al]* c/*/{lib,apps}
...     c/*/.* c/*/c c/*/x[!2] c/**/apps c/**/* c/**/** c/**/a c/**/x?
...     c/**/lib* c/**/[al]* c/**/{lib,apps} c/**/.* c/**/c c/**/x[!2] c/a/*
...     c/a/** c/a/x? c/a/lib* c/a/[al]* c/a/.* c/a/x[!2] c/x?/apps c/x?/*
...     c/x?/** c/x?/a c/x?/x? c/x?/lib* c/x?/[al]* c/x?/{lib,apps} c/x?/.*
...     c/x?/c c/x?/x[!2] c/lib*/apps c/lib*/* c/lib*/** c/lib*/a c/lib*/x?
...     c/lib*/lib* c/lib*/[al]* c/lib*/{lib,apps} c/lib*/.* c/lib*/c
...     c/lib*/x[!2] c/[al]*/apps c/[al]*/* c/[al]*/** c/[al]*/a c/[al]*/x?
...     c/[al]*/lib* c/[al]*/[al]* c/[al]*/{lib,apps} c/[al]*/.* c/[al]*/c
...     c/[al]*/x[!2] c/{lib,apps}/* c/{lib,apps}/** c/{lib,apps}/x?
...     c/{lib,apps}/lib* c/{lib,apps}/[al]* c/{lib,apps}/.* c/{lib,apps}/x[!2]
...     c/.*/apps c/.*/* c/.*/** c/.*/a c/.*/x? c/.*/lib* c/.*/[al]*
...     c/.*/{lib,apps} c/.*/.* c/.*/c c/.*/x[!2] c/c/* c/c/** c/c/x? c/c/lib*
...     c/c/[al]* c/c/.* c/c/x[!2] c/x[!2]/apps c/x[!2]/* c/x[!2]/** c/x[!2]/a
...     c/x[!2]/x? c/x[!2]/lib* c/x[!2]/[al]* c/x[!2]/{lib,apps} c/x[!2]/.*
...     c/x[!2]/c c/x[!2]/x[!2] x[!2]/apps/apps x[!2]/apps/* x[!2]/apps/**
...     x[!2]/apps/a x[!2]/apps/x? x[!2]/apps/lib* x[!2]/apps/[al]*
...     x[!2]/apps/{lib,apps} x[!2]/apps/.* x[!2]/apps/c x[!2]/apps/x[!2]
...     x[!2]/*/apps x[!2]/*/* x[!2]/*/** x[!2]/*/a x[!2]/*/x? x[!2]/*/lib*
...     x[!2]/*/[al]* x[!2]/*/{lib,apps} x[!2]/*/.* x[!2]/*/c x[!2]/*/x[!2]
...     x[!2]/**/apps x[!2]/**/* x[!2]/**/** x[!2]/**/a x[!2]/**/x?
...     x[!2]/**/lib* x[!2]/**/[al]* x[!2]/**/{lib,apps} x[!2]/**/.* x[!2]/**/c
...     x[!2]/**/x[!2] x[!2]/a/apps x[!2]/a/* x[!2]/a/** x[!2]/a/a x[!2]/a/x?
...     x[!2]/a/lib* x[!2]/a/[al]* x[!2]/a/{lib,apps} x[!2]/a/.* x[!2]/a/c
...     x[!2]/a/x[!2] x[!2]/x?/apps x[!2]/x?/* x[!2]/x?/** x[!2]/x?/a
...     x[!2]/x?/x? x[!2]/x?/lib* x[!2]/x?/[al]* x[!2]/x?/{lib,apps}
...     x[!2]/x?/.* x[!2]/x?/c x[!2]/x?/x[!2] x[!2]/lib*/apps x[!2]/lib*/*
...     x[!2]/lib*/** x[!2]/lib*/a x[!2]/lib*/x? x[!2]/lib*/lib*
...     x[!2]/lib*/[al]* x[!2]/lib*/{lib,apps} x[!2]/lib*/.* x[!2]/lib*/c
...     x[!2]/lib*/x[!2] x[!2]/[al]*/apps x[!2]/[al]*/* x[!2]/[al]*/**
...     x[!2]/[al]*/a x[!2]/[al]*/x? x[!2]/[al]*/lib* x[!2]/[al]*/[al]*
...     x[!2]/[al]*/{lib,apps} x[!2]/[al]*/.* x[!2]/[al]*/c x[!2]/[al]*/x[!2]
...     x[!2]/{lib,apps}/apps x[!2]/{lib,apps}/* x[!2]/{lib,apps}/**
...     x[!2]/{lib,apps}/a x[!2]/{lib,apps}/x? x[!2]/{lib,apps}/lib*
...     x[!2]/{lib,apps}/[al]* x[!2]/{lib,apps}/{lib,apps} x[!2]/{lib,apps}/.*
...     x[!2]/{lib,apps}/c x[!2]/{lib,apps}/x[!2] x[!2]/.*/apps x[!2]/.*/*
...     x[!2]/.*/** x[!2]/.*/a x[!2]/.*/x? x[!2]/.*/lib* x[!2]/.*/[al]*
...     x[!2]/.*/{lib,apps} x[!2]/.*/.* x[!2]/.*/c x[!2]/.*/x[!2] x[!2]/c/apps
...     x[!2]/c/* x[!2]/c/** x[!2]/c/a x[!2]/c/x? x[!2]/c/lib* x[!2]/c/[al]*
...     x[!2]/c/{lib,apps} x[!2]/c/.* x[!2]/c/c x[!2]/c/x[!2] x[!2]/x[!2]/apps
...     x[!2]/x[!2]/* x[!2]/x[!2]/** x[!2]/x[!2]/a x[!2]/x[!2]/x?
...     x[!2]/x[!2]/lib* x[!2]/x[!2]/[al]* x[!2]/x[!2]/{lib,apps}
...     x[!2]/x[!2]/.* x[!2]/x[!2]/c x[!2]/x[!2]/x[!2]''',
...     '''/lib /libs''':
...     '''lib* */lib* **/lib* .*/lib* */**/lib* **/*/lib* **/**/lib*
...     **/.*/lib* .*/**/lib*''',
...     '''/apps /lib /libs''':
...     '''[al]* .*/[al]* **/.*/[al]*''',
...     '''/ /.github''':
...     '''.*''',
...     '''/apps /apps/.b /apps/a /apps/x1''':
...     '''apps/* apps/**''',
...     '''/apps/x1''':
...     '''apps/x? apps/x[!2] */x? */x[!2] **/x? **/x[!2] [al]*/x? [al]*/x[!2]
...     {lib,apps}/x? {lib,apps}/x[!2] apps/*/x? apps/*/x[!2] apps/**/x?
...     apps/**/x[!2] apps/.*/x? apps/.*/x[!2] */apps/x? */apps/x[!2] */*/x?
...     */*/x[!2] */**/x? */**/x[!2] */[al]*/x? */[al]*/x[!2] */{lib,apps}/x?
...     */{lib,apps}/x[!2] **/apps/x? **/apps/x[!2] **/*/x? **/*/x[!2] **/**/x?
...     **/**/x[!2] **/[al]*/x? **/[al]*/x[!2] **/{lib,apps}/x?
...     **/{lib,apps}/x[!2] [al]*/**/x? [al]*/**/x[!2] {lib,apps}/*/x?
...     {lib,apps}/*/x[!2] {lib,apps}/**/x? {lib,apps}/**/x[!2]
...     {lib,apps}/.*/x? {lib,apps}/.*/x[!2] .*/apps/x? .*/apps/x[!2] .*/*/x?
...     .*/*/x[!2] .*/**/x? .*/**/x[!2] .*/[al]*/x? .*/[al]*/x[!2]
...     .*/{lib,apps}/x? .*/{lib,apps}/x[!2]''',
...     '''/apps/a''':
...     '''apps/[al]* */a **/a [al]*/a [al]*/[al]* {lib,apps}/[al]* apps/*/a
...     apps/*/[al]* apps/**/a apps/**/[al]* apps/a/.* apps/.*/a apps/.*/[al]*
...     */apps/a */apps/[al]* */*/a */**/a */[al]*/a */[al]*/[al]*
...     */{lib,apps}/a */{lib,apps}/[al]* **/apps/a **/apps/[al]* **/*/a
...     **/**/a **/[al]*/a **/[al]*/[al]* **/{lib,apps}/a **/{lib,apps}/[al]*
...     [al]*/**/a [al]*/**/[al]* {lib,apps}/*/a {lib,apps}/*/[al]*
...     {lib,apps}/**/a {lib,apps}/**/[al]* {lib,apps}/a/.* {lib,apps}/.*/a
...     {lib,apps}/.*/[al]* .*/apps/a .*/apps/[al]* .*/*/a .*/**/a .*/[al]*/a
...     .*/[al]*/[al]* .*/{lib,apps}/a .*/{lib,apps}/[al]*''',
...     '''/apps /apps/.b''':
...     '''apps/.* apps/**/.*''',
...     '''/apps /x/apps''':
...     '''*/apps **/apps */**/apps **/*/apps **/**/apps .*/**/apps''',
...     '''/.github /.github/w /apps /apps/.b /apps/a /apps/x1 /lib /libs
...     /libs/z /x /x/apps''':
...     '''*/* */**''',
...     '''/apps /apps/a /lib /libs /x/apps''':
...     '''*/[al]* **/[al]* */**/[al]* **/*/[al]* **/**/[al]* .*/**/[al]*''',
...     '''/apps /lib /x/apps''':
...     '''*/{lib,apps} **/{lib,apps} */**/{lib,apps} **/*/{lib,apps}
...     **/**/{lib,apps} .*/**/{lib,apps}''',
...     '''/.github /apps/.b''':
...     '''*/.* */**/.* **/*/.* .*/**/.*''',
...     '''/ /.github /.github/w /apps /apps/.b /apps/a /apps/a/c /apps/x1
...     /apps/x1/y /lib /libs /libs/z /x /x/apps /x/apps/q''':
...     '''**/* **/** **/**/* **/**/**''',
...     '''/ /.github /apps/.b''':
...     '''**/.* **/**/.*''',
...     '''/apps/a/c''':
...     '''**/c apps/*/c apps/**/c apps/[al]*/* apps/[al]*/** apps/[al]*/c
...     */*/c */**/c */a/* */a/** */a/c */[al]*/c **/*/c **/**/c **/a/* **/a/**
...     **/a/c **/[al]*/c [al]*/*/c [al]*/**/c [al]*/a/* [al]*/a/** [al]*/a/c
...     [al]*/[al]*/* [al]*/[al]*/** [al]*/[al]*/c {lib,apps}/*/c
...     {lib,apps}/**/c {lib,apps}/[al]*/* {lib,apps}/[al]*/**
...     {lib,apps}/[al]*/c .*/**/c''',
...     '''/libs/z''':
...     '''lib*/* lib*/** */lib*/* */lib*/** **/lib*/* **/lib*/** lib*/**/*
...     lib*/**/** .*/lib*/* .*/lib*/**''',
...     '''/apps/.b /apps/a /apps/x1 /libs/z''':
...     '''[al]*/* [al]*/** .*/[al]*/* .*/[al]*/**''',
...     '''/apps/.b''':
...     '''[al]*/.* apps/*/.* apps/.*/.* */apps/.* */*/.* */[al]*/.*
...     */{lib,apps}/.* **/apps/.* **/[al]*/.* **/{lib,apps}/.* [al]*/**/.*
...     {lib,apps}/*/.* {lib,apps}/.*/.* .*/apps/.* .*/*/.* .*/[al]*/.*
...     .*/{lib,apps}/.*''',
...     '''/apps /apps/.b /apps/a /apps/x1 /lib''':
...     '''{lib,apps}/* {lib,apps}/**''',
...     '''/apps /apps/.b /lib''':
...     '''{lib,apps}/.* {lib,apps}/**/.*''',
...     '''/apps''':
...     '''.*/apps **/.*/apps''',
...     '''/.github /.github/w /apps /lib /libs /x''':
...     '''.*/* .*/** **/.*/* **/.*/**''',
...     '''/apps /lib''':
...     '''.*/{lib,apps} **/.*/{lib,apps}''',
...     '''/.github''':
...     '''.*/.* **/.*/.*''',
...     '''/apps/.b /apps/a /apps/a/c /apps/x1 /apps/x1/y''':
...     '''apps/*/* apps/*/** {lib,apps}/*/* {lib,apps}/*/**''',
...     '''/apps /apps/.b /apps/a /apps/a/c /apps/x1 /apps/x1/y''':
...     '''apps/**/* apps/**/**''',
...     '''/apps/a /apps/a/c''':
...     '''apps/a/* apps/a/** {lib,apps}/a/* {lib,apps}/a/**''',
...     '''/apps/x1/y''':
...     '''apps/x?/* apps/x?/** apps/x[!2]/* apps/x[!2]/** */x?/* */x?/**
...     */x[!2]/* */x[!2]/** **/x?/* **/x?/** **/x[!2]/* **/x[!2]/** [al]*/x?/*
...     [al]*/x?/** [al]*/x[!2]/* [al]*/x[!2]/** {lib,apps}/x?/*
...     {lib,apps}/x?/** {lib,apps}/x[!2]/* {lib,apps}/x[!2]/**''',
...     '''/apps/.b /apps/a /apps/x1''':
...     '''apps/.*/* apps/.*/** {lib,apps}/.*/* {lib,apps}/.*/** .*/apps/*
...     .*/apps/** .*/{lib,apps}/* .*/{lib,apps}/**''',
...     '''/apps/.b /apps/a /apps/x1 /x/apps/q''':
...     '''*/apps/* */apps/** */{lib,apps}/* */{lib,apps}/** **/apps/*
...     **/apps/** **/{lib,apps}/* **/{lib,apps}/**''',
...     '''/x/apps''':
...     '''*/*/apps */*/{lib,apps} .*/*/apps .*/*/{lib,apps}''',
...     '''/.github/w /apps/.b /apps/a /apps/a/c /apps/x1 /apps/x1/y /libs/z
...     /x/apps /x/apps/q''':
...     '''*/*/* */*/**''',
...     '''/apps/a /x/apps''':
...     '''*/*/[al]* .*/*/[al]*''',
...     '''/.github /.github/w /apps /apps/.b /apps/a /apps/a/c /apps/x1
...     /apps/x1/y /lib /libs /libs/z /x /x/apps /x/apps/q''':
...     '''*/**/* */**/** **/*/* **/*/** .*/**/* .*/**/**''',
...     '''/apps/.b /apps/a /apps/a/c /apps/x1 /libs/z /x/apps/q''':
...     '''*/[al]*/* */[al]*/** **/[al]*/* **/[al]*/**''',
...     '''/.github/w''':
...     '''*/.*/* */.*/** .*/.*/* .*/.*/**''',
...     '''/apps/a/c /apps/x1/y''':
...     '''[al]*/*/* [al]*/*/**''',
...     '''/apps/.b /apps/a /apps/a/c /apps/x1 /apps/x1/y /libs/z''':
...     '''[al]*/**/* [al]*/**/**''',
...     '''/apps /apps/.b /apps/a /apps/a/c /apps/x1 /apps/x1/y /lib''':
...     '''{lib,apps}/**/* {lib,apps}/**/**''',
...     '''/.github/w /apps/.b /apps/a /apps/x1 /libs/z /x/apps''':
...     '''.*/*/* .*/*/**''',
... }
>>> for matched, patterns in expected.items():
...     for pattern in patterns.split():
...         got = [p for p in paths if directory_matches(pattern, p)]
...         if sorted(got) != sorted(matched.split()):
...             print(f"{pattern}: {got} != {matched.split()}")
>>> sum(len(patterns.split()) for patterns in expected.values())
1379
""",
    _SAFE_DUMP: r"""
>>> stderr = sys.stderr
>>> sys.stderr = sys.stdout  # also capture dedup_warn() stderr messages
>>> io_string = StringIO()
>>> test_config = load_dependabot_config(b".pre-commit-config.yaml")
>>> test_config = { "a": [{"b": 1, "c": {"d": 2}}], "e": 4}
>>> bad_defaults = {
...     "mapping": 2, "offset": 2, "sequence": 2,
...     "width": 76, "yaml-start": False
... }
>>> safe_dump(test_config, bad_defaults, io_string)
YAML (indent?) error: mapping=2 offset=2 sequence=2:
 while parsing a block collection
  in "<file>", line 2, column 3
expected <block end>, but found '?'
  in "<file>", line 3, column 3
>>> sys.stderr = stderr
>>> io_string.getvalue()  # Should be generated with fallback defaults.
'---\na:\n  - b: 1\n    c:\n        d: 2\ne: 4\n'
>>> test_file = "testdir/github/action.yml"
>>> with open(test_file, "r", encoding="utf-8") as yaml_file:
...     loaded = yaml_file.read()
...     _ = yaml_file.seek(0, SEEK_SET)
...     config = YAML(pure=PURE).load(yaml_file)
>>> settings = EMITTER_SETTINGS | {"width": 500}  # A new dict, not an alias.
>>> reset(io_string)
>>> spaces = re.compile(" +")
>>> safe_dump(config, settings, io_string)
>>> spaces.sub(" ", io_string.getvalue()) + "...\n" == spaces.sub(" ", loaded)
True
""",
    _UPDATE_PRE_COMMIT_FILE_PATTERNS: r"""
>>> err1 = StringIO()
>>> update_pre_commit_file_patterns(err1)
Traceback (most recent call last):
...
TypeError: Unexpected type 'NoneType'
>>> err2 = StringIO('key: value\n')
>>> update_pre_commit_file_patterns(err2)
Traceback (most recent call last):
...
KeyError: 'repos'
>>> err3 = StringIO('repos: string\n')
>>> update_pre_commit_file_patterns(err3)  # doctest: +IGNORE_EXCEPTION_DETAIL
Traceback (most recent call last):
...
TypeError: string indices must be integers, not 'str'
>>> pre_commits = ['''
... # pre-commit-hooks.yaml
... - id: reliabot
...   name: MUST_NOT_REMOVE
...   files: MUST_REPLACE
... ''', '''
... # pre-commit-config.yaml
... repos:
... - repo: https://example.com/
... - repo: local
...   hooks:
...   - id: reliabot-pre-commit-files
...     files: MUST_NOT_REMOVE
...   - id: reliabot
...     files: MUST_REPLACE
... ''']
>>> for hook in pre_commits:
...   print(hook.split('\n')[1])
...   config_str = StringIO(hook)
...   print(f"    update: {update_pre_commit_file_patterns(config_str)}")
...   result = config_str.getvalue()
...   print(f"    regex-seen: {ECOSYSTEM_PATHS_PCRE[:10] in result}")
...   print(f"    must-replace: {'MUST_REPLACE' not in result}")
...   print(f"    must-not-remove: {'MUST_NOT_REMOVE' in result}")
# pre-commit-hooks.yaml
    update: True
    regex-seen: True
    must-replace: True
    must-not-remove: True
# pre-commit-config.yaml
    update: True
    regex-seen: True
    must-replace: True
    must-not-remove: True
""",
    _VALIDATE_DEPENDABOT_CONFIG: """
>>> test_conf = {"version": 2}
>>> validate_dependabot_config(test_conf)  # doctest: +ELLIPSIS
Traceback (most recent call last):
...
ValueError: ...Dependabot config...
>>> test_conf["updates"] = [{}]
>>> validate_dependabot_config(test_conf)  # doctest: +ELLIPSIS
Traceback (most recent call last):
...
ValueError: ...Dependabot config...
>>> test_conf["updates"] = [{"directory": "example"}]
""",
}

if __name__ == "__main__":
    sys.exit(main(sys.argv))
