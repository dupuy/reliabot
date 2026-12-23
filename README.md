<!-- markdown-link-check-disable -->

[![Codacy coverage](https://app.codacy.com/project/badge/Coverage/4668d53bee4f45c394437197d2e20c01)](https://app.codacy.com/gh/dupuy/reliabot/dashboard?utm_source=gh&utm_medium=referral&utm_content=&utm_campaign=Badge_coverage)
[![Codacy grade](https://app.codacy.com/project/badge/Grade/4668d53bee4f45c394437197d2e20c01)](https://app.codacy.com/gh/dupuy/reliabot/dashboard?utm_source=gh&utm_medium=referral&utm_content=&utm_campaign=Badge_grade)
[![CodeQL status](https://github.com/dupuy/reliabot/workflows/CodeQL/badge.svg)](https://github.com/dupuy/reliabot/security/)
[![OpenSSF scorecard](https://api.securityscorecards.dev/projects/github.com/dupuy/reliabot/badge)](https://securityscorecards.dev/viewer/?uri=github.com/dupuy/reliabot)
\
[![pre-commit.ci status](https://results.pre-commit.ci/badge/github/dupuy/reliabot/main.svg)](https://results.pre-commit.ci/latest/github/dupuy/reliabot/main)
[![Average time to resolve an issue](http://isitmaintained.com/badge/resolution/dupuy/reliabot.svg)](http://isitmaintained.com/project/dupuy/reliabot "Average time to resolve an issue")
[![Percentage of issues still open](http://isitmaintained.com/badge/open/dupuy/reliabot.svg)](http://isitmaintained.com/project/dupuy/reliabot "Percentage of issues still open")
\
[![Python build workflow status](https://img.shields.io/github/actions/workflow/status/dupuy/reliabot/python-app.yaml)](https://github.com/dupuy/reliabot/actions/workflows/python-app.yaml)
[![Release workflow status](https://github.com/dupuy/reliabot/actions/workflows/publish.yaml/badge.svg)](https://github.com/dupuy/reliabot/actions/workflows/publish.yaml)
[![CI/CD status](https://img.shields.io/badge/CI%2FCD_status-8A2BE2)](https://mindful-scorpion-7323.statusgator.app)
[![PyPI version](https://img.shields.io/pypi/v/reliabot)](https://pypi.org/project/reliabot/)
[![GitHub release](https://img.shields.io/github/v/release/dupuy/reliabot)](https://github.com/dupuy/reliabot/releases)
\
[![GitHub license](https://img.shields.io/github/license/dupuy/reliabot)](LICENSE)
[![GitHub repository size](https://img.shields.io/github/repo-size/dupuy/reliabot)](https://github.com/dupuy/reliabot/graphs/code-frequency)
[![GitHub top language](https://img.shields.io/github/languages/top/dupuy/reliabot)](https://github.com/collections/programming-languages)
[![GitHub repository file+folder count](https://img.shields.io/github/directory-file-count/dupuy/reliabot)](https://githubtree.mgks.dev/repo/dupuy/reliabot/main/?ref=badge&sort=folder-az&style=classic)

<!-- markdown-link-check-enable -->

<!-- ![Lines of code](https://img.shields.io/tokei/lines/github/dupuy/reliabot) -->

<!-- ![Lines of code](https://tokei.rs/b1/github/dupuy/reliabot) -->

# Reliabot – Maintain Dependabot configuration

Reliabot is a tool that helps maintain Dependabot configurations in your GitHub
repository. This is especially helpful for [Terraform][1] “Infrastructure as
Code” repositories or any sort of "mono-repo" with many folders that may
require version updates.

> [_Quis renovatores ipsos renovat?_][2] :octocat::dependabot:🧑🏽‍🔧

<!-- mdformat-toc start --slug=github --no-anchors --maxlevel=3 --minlevel=2 -->

- [Usage](#usage)
  - [Examples](#examples)
- [Installation](#installation)
  - [From PyPI for direct use](#from-pypi-for-direct-use)
  - [As an executable script](#as-an-executable-script)
  - [As a `pre-commit` hook](#as-a-pre-commit-hook)
- [Pre-commit hook](#pre-commit-hook)
  - [Using with other pre-commit checks](#using-with-other-pre-commit-checks)
- [Reliabot script](#reliabot-script)
  - [Options](#options)
- [FAQ](#faq)
  - [Does Reliabot work with Renovate?](#does-reliabot-work-with-renovate)
  - [Can you install Reliabot with Homebrew?](#can-you-install-reliabot-with-homebrew)
  - [Can Reliabot generate a PR to update Dependabot configuration?](#can-reliabot-generate-a-pr-to-update-dependabot-configuration)
- [Configuring Reliabot behavior](#configuring-reliabot-behavior)
  - [Keeping Dependabot configuration](#keeping-dependabot-configuration)
  - [Ignoring directories for Reliabot](#ignoring-directories-for-reliabot)
  - [Multiple directories](#multiple-directories)
  - [Reliabot directory/glob matching](#reliabot-directoryglob-matching)
  - [Indentation](#indentation)
  - [Suppressing YAML start markers](#suppressing-yaml-start-markers)
  - [YAML version](#yaml-version)
- [Reliabot configuration summary](#reliabot-configuration-summary)

<!-- mdformat-toc end -->

GitHub's [Dependabot][3] can [automatically update dependency versions][4] in
your GitHub repositories. Enabling version updates requires a `dependabot.yml`
configuration file in your repository. While creating this file isn't so hard,
in a large repository with multiple applications or types of code, it’s easy to
forget to keep the `dependabot.yml` configuration file up to date with newly
added or removed code.

The `reliabot` Python script and its pre‑commit hook can automatically maintain
Dependabot configurations, adding and removing entries in the `updates` section
of `dependabot.yml` as you add or remove code in your repository.

You can run Reliabot directly to create a `dependabot.yml` configuration file
for your GitHub repository, but it's most convenient to run the reliabot hook
from the [pre‑commit][5] framework, or optionally, with the [pre-commit.ci][6]
continuous integration service.

## Usage

The `reliabot` script takes one argument: a Git repository path, and creates or
updates the `dependabot.yml` configuration file for the repository based on the
files tracked in Git, including both committed and staged files.

```console
reliabot$ ./reliabot/reliabot.py
usage: reliabot.py [-h] [--re] [--insecure]
       [--update | --self-test] [--] [GIT_REPO]
reliabot.py: error: GIT_REPO is required
```

<!-- $?=2 -->

### Examples

Here is the console output from running Reliabot on its own source sub-folder
to create a new configuration:

```console
reliabot$ rm -fr reliabot/.github && mkdir -p reliabot/.github reliabot/.git

reliabot$ ./reliabot/reliabot.py reliabot
Creating 'reliabot/.github/dependabot.yml'...
reliabot$ cat reliabot/.github/dependabot.yml
---
version: 2
updates:
  - directory: /
    package-ecosystem: pip
    schedule:
        interval: monthly
```

Here is the console output from running Reliabot to update an existing
configuration in a sub-folder of its own source (copied from the root folder).
Reliabot removes the `github-actions`, `docker`, and one `pip` entry because
the `/.github` and `/fuzz` directories are missing from the copy.

```console
reliabot$ rm -fr reliabot/.github && mkdir -p reliabot/.github reliabot/.git

reliabot$ grep -v keep= .github/dependabot.yml >reliabot/.github/dependabot.yml

reliabot$ ./reliabot/reliabot.py reliabot
Removed obsolete 'github-actions' entry in '/'
Removed obsolete 'docker' entry in '/fuzz'
Removed obsolete 'pip' entry in '/fuzz'
Updating 'reliabot/.github/dependabot.yml'...
reliabot$ cat -n reliabot/.github/dependabot.yml
     1	---
     2	# reliabot: mapping=2 offset=2 sequence=4
     3	# reliabot: ignore=./reliabot # already tracked in repository root
     4	# reliabot: ignore=testdir/
     5	version: 2
     6	updates:
     7	  - directory: /
     8	    package-ecosystem: pip
     9	    schedule:
    10	      interval: monthly
    11	    cooldown:
    12	      default-days: 7
    13	    groups:
    14	      python-tools:
    15	        patterns:
    16	          - pyrefly
    17	          - ruff
    18	          - tox
    19	          - tox-uv
```

## Installation

### From PyPI for direct use

Use `pip3` to install the `reliabot` Python script on your system or
virtualenv. (Omit `-q` to see progress and warnings.)

```console
reliabot$ pip3 install -q --disable-pip-version-check reliabot
```

If you use [`uv`][7], install Reliabot as an isolated command-line tool. `uv`
creates a dedicated virtual environment for it and puts the `reliabot` command
in its tool directory on your `PATH`:

```shell
uv tool install reliabot
```

To run Reliabot once without installing it, use `uvx` (a shortcut for
`uv tool run`):

```shell
uvx reliabot --help
```

To install Reliabot into the current virtual environment instead (like `pip`),
use `uv pip install reliabot`.

#### Installing with RE2

You can improve the reliability and performance of Reliabot, and prevent
warning messages, by installing a Python RE2 regular expression package. These
require installation of the C++ RE2 library (run `brew install re2`, or use
Linux/BSD tools to install the `re2` package).

```console
reliabot$ pip3 install -q --disable-pip-version-check 'reliabot[re2]'
```

With `uv`, use the same extra:

```shell
uv tool install 'reliabot[re2]'
```

or, to run it once without installing:

```shell
uvx --from 'reliabot[re2]' reliabot --help
```

> ⚠️The `re2` extra (which depends on [pyre2-updated][8]) only works for Python
> 3.11 to 3.13. If you have to use another Python version, use the
> [`--re` option][9] to turn off warnings about failure to load `re2`. With
> `uv` you can select a compatible Python for the tool, for example
> `uv tool install --python 3.12 'reliabot[re2]'`.

> Note: this extra was previously known as `re2-wheels` and that name is also
> maintained for compatibility, but the shorter name is now preferred.

Once installed, you can add the Python binary directory to your `PATH`. If
`uv tool install` warns that the tool directory is not on your `PATH`, run
`uv tool update-shell` and restart your shell.

### As an executable script

Although it's not ideal, you can also put the `reliabot.py` script into any
directory in your PATH (with or without the `.py` extension), mark it as
executable, and run it directly. This _requires_ installing `ruamel.yaml` in
the (default) Python environment, but can be convenient for _ad hoc_ use. The
`pyre2-updated` package and RE2 C library are **not** required, but you'll have
to use `--re` to suppress warnings about failure to load RE2 if missing.

With `uv`, you can skip installing `ruamel.yaml` and run the script in a
temporary environment that `uv` creates for it:

```shell
uv run --with ruamel.yaml reliabot.py --help
```

### As a `pre-commit` hook

> Note: installation from PyPI is _not_ required for use as a `pre‑commit`
> hook. The `pre‑commit` command takes care of installing Reliabot in a Python
> virtual environment for executions from Git hooks or the `pre‑commit`
> command.

The [pre‑commit documentation][10] has detailed instructions for installing and
configuring `pre‑commit`. After you:

1. install `pre‑commit` (for example, with `pip install pre-commit` or
   `uv tool install pre-commit`; adding `--with pre-commit-uv` to the latter
   makes `pre‑commit` use `uv` to create hook environments),

2. add a `.pre‑commit-config.yaml` configuration, for example by running:

   ```shell
   pre-commit sample-config > .pre-commit-config.yaml
   ```

   and

3. install the Git hooks for your repository,

add the following to `repos` in `.pre‑commit‑config.yaml`
([Installing with RE2][11] explains the motivation for the
`additional_dependencies` line, which also requires the C++ RE2 library):

```yaml
  - repo: https://github.com/dupuy/reliabot
    rev: v0.5.2 # Specify any revision you want
    hooks:
      - id: reliabot
        additional_dependencies: [pyre2-updated] # or just `pyre2` or omit this
```

After that, Reliabot runs automatically on any Git commit that involves
`dependabot.yml` or files where Dependabot could update their dependencies.

## Pre-commit hook

After installing and configuring pre‑commit with a Reliabot entry, you can run
Reliabot with `pre-commit run --all reliabot`. You'll rarely need to do so,
since any Git commit that could require an update to the Dependabot
configuration should invoke Reliabot automatically.

### Using with other pre-commit checks

If you also configure a YAML checker in `.pre-commit-config.yaml`, it should
come _before_ Reliabot. And if you configure a YAML formatter, it should come
_after_ Reliabot. Pre-commit processes all hooks in the order they appear in
the configuration, and the following order helps avoid endless formatting
loops:

1. YAML checker
2. Reliabot
3. YAML formatter

It's helpful, though not strictly required, to adjust the reliabot settings in
`dependabot.yml` to match indentation and other settings of the YAML formatter.

## Reliabot script

### Options

- `--insecure` – This option turns off the _new_ Reliabot output behavior
  (creating a temporary file in the target directory and renaming it to
  `dependabot.yml`) and restores the _old_ behavior of overwriting an existing
  `dependabot.yml` file. The old behavior risks configuration loss on partial
  write failures (full filesystems, etc.) and could be vulnerable to exploits
  if Reliabot is running with elevated privileges. This option is provided for
  backward compatibility with symlinks or directories without write access, and
  is **not recommended** for general use.

- `--re` – This option disables any attempt to use RE2, along with error or
  warning messages when those attempts fail. This option is no longer required
  to be the first one.

- `--self-test` – This option runs the `doctest` self-diagnostic tests, and
  does not take a `GIT_REPO` argument.

- `--update` – This option defaults to the current directory when there is no
  `GIT_REPO` argument and returns exit code 4 if it makes any changes to the
  `dependabot.yml` file.

- `-h`, `--help` – Show usage and option help, then exit.

## FAQ

### Does Reliabot work with Renovate?

No. [Renovate][12] detects all supported dependency information in repositories
and manages them unless `packageRules` configure it to ignore them, so Reliabot
isn't needed. As [Renovate configuration][13] is quite complex, creating a tool
to manage that would be challenging.

### Can you install Reliabot with Homebrew?

There is no [Homebrew][14] formula for Reliabot yet, but any contributions for
one are welcome. To install it for the command line, use `pip`, `uv`, `poetry`
or any other Python package manager. If you only use it for `pre-commit`
checks, you don't need to install anything, just add it to
`.pre-commit-config.yaml`.

### Can Reliabot generate a PR to update Dependabot configuration?

Generally, it's better to update the Dependabot configuration in the same PR
that makes dependency management changes, so Reliabot just makes changes that
you can add to the current PR. The pre-commit.ci continuous integration service
does that if you configure Reliabot in `.pre-commit-config.yaml`. A GitHub
Action could create a separate PR, and any contributions for such an action are
also welcome.

## Configuring Reliabot behavior

Reliabot uses the `ruamel.yaml` parser to read and write `dependabot.yml`,
preserving comments when updating it. You can add YAML comments starting with
`# reliabot:` to configure Reliabot and `ruamel.yaml` settings when updating
Dependabot configuration.

> ⚠️**Important**: Reliabot only checks comments _after_ any explicit “document
> start” line (`‑‑‑`) and _before_ the first line with YAML data, such as
> `version: 2`.

> ⚠️**Important**: Dependabot doesn't support YAML aliases (like `*name`), so
> Reliabot reports an error and leaves a `dependabot.yml` that has them
> unchanged. Replace each alias with a copy of the value it refers to.

### Keeping Dependabot configuration

If Reliabot removes your Dependabot configuration for a directory for any
reason, such as a new package ecosystem it doesn't yet support, you can prevent
that by adding a Reliabot comment with `keep=`_directory_ to `dependabot.yml`,
as in this example:

```
---
# reliabot: keep=example_dir
version: 2
```

This keeps Reliabot from removing any Dependabot configuration for
`example_dir`. To also keep Reliabot from removing configuration in
subdirectories of `example_dir`, use `keep=example_dir/`. To keep Reliabot from
removing _any_ Dependabot configuration in your repository, use `keep=/`.

> ⭐️**Note**: A "keep" comment doesn't prevent Reliabot from _adding_
> Dependabot configuration for the directory.

### Ignoring directories for Reliabot

If Reliabot generates Dependabot configuration entries for directories that you
don't want Dependabot to update, you can prevent this by adding a Reliabot
comment with `ignore=`_directory_ to `dependabot.yml`:

```
# reliabot: ignore=testdir/example
```

> ⚠️**Important**: Reliabot **removes** any existing Dependabot configuration
> for ignored directories unless you turn that off with a matching "keep"
> comment, like the following:

```
# reliabot: ignore=archive/ keep=archive/
```

This prevents Reliabot from modifying any Dependabot configuration for
directories in or under the `archive` directory.

> ⭐️**Note**: You can put Reliabot settings on separate lines or together.
> Reliabot combines multiple `ignore` and `keep` settings, ignoring or keeping
> all matched directories.

### Multiple directories

Dependabot entries in `updates` can list multiple `directories`, and these
combined entries share their configuration options. To configure some
directories differently, move them to another (possibly new) entry in
`updates`. If a directory matches multiple entries for the same ecosystem and
target-branch Dependabot rejects the configuration with an error:

```
Update configs must have a unique combination of 'package-ecosystem',
'directory', and 'target-branch'.
```

Reliabot supports Dependabot configurations with multiple `directories`,
including ones using glob patterns such as `/apps/*`. However, Reliabot won't
generate or modify glob patterns; configure those yourself if you want them,
removing any overlapping entries.

When Reliabot finds new ecosystem directories that no entry covers:

- if the ecosystem has **exactly one entry**, and it uses `directories`,
  Reliabot adds any new ecosystem directories to the `directories` list.
- if the ecosystem has **no entries**, and Reliabot finds the ecosystem in
  **more than one directory**, Reliabot creates a single entry with a
  `directories` list that includes them all.
- **otherwise**, Reliabot creates separate `directory` entries for all new
  ecosystem directories.

> ⚠️**Important**: Any `ignore` settings are matched against new ecosystem
> directory paths and prevent their addition to a `directories` list, but
> Reliabot doesn't modify or remove glob patterns based solely on `ignore`
> settings. As a result, if a glob pattern matches any ecosystem directories
> that are _not_ ignored, Reliabot would not remove that pattern. In that case,
> _Dependabot_ can potentially match that pattern on directories with a
> Reliabot `ignore` setting and generate version or security update PRs for
> them.

Reliabot removes from the `directories` list any directory or pattern that
doesn't match a directory with the specified ecosystem and removes any entry
that has an empty `directories` list.

Any `keep` settings are matched against the entries exactly as they appear in
the `directories` list (including glob patterns). A `keep` setting with a
directory name does _not_ prevent the removal of any pattern that matches it.

> ⛔️**Warning**: Dependabot expands `{a,b}` braces in `directories` lists if a
> path contains other glob characters (`*`, `?`, or paired `[..]` brackets).
> This undocumented Dependabot behavior may not be supported in the future.
> Reliabot warns if these are present, split brace patterns like this instead:
>
> ```YAML
>     directories:
>       - some/path/{one,two}/*
> ```
>
> ```YAML
>     directories:
>       - some/path/one/*
>       - some/path/two/*
> ```

#### Grouping pull requests

A `directories` entry shares options, but Dependabot still needs `groups` to
combine updates into fewer pull requests. To have Reliabot add `groups` to each
`directories` entry that it creates, add a comment like this:

```yaml
# reliabot: grouping=by-deps
version: 2
```

| Value     | Group name                  | Pull requests                   |
| --------- | --------------------------- | ------------------------------- |
| `no`      | (no `groups`)               | for each directory + dependency |
| `by-deps` | _ecosystem_`-by-dependency` | for each ecosystem + dependency |
| `all`     | _ecosystem_`-all`           | for each ecosystem              |

Reliabot never adds or changes `groups` in existing entries. Both kinds of
group apply only to version updates, not to security updates.

### Reliabot directory/glob matching

In addition to the special meaning of trailing `/`, Reliabot directory matching
supports some other special cases:

- The path `*` matches all subdirectories but not the root.
- The path `.` matches the root directory only.
- The path `/` matches all directories.
- Paths ending in `*` match as a prefix, but not exactly.
- Paths ending in `/*` match subdirectories only.
- Paths ending in `/` match the directory and all subdirectories.

> ⚠️**Important**: For entries with `directories` lists with glob patterns, the
> preceding matching logic for `keep` is applied to the literal glob pattern as
> if it were a directory. Glob patterns in the list are _not_ matched against
> the `keep` settings.

Full details are in [the implementation][15].

### Indentation

Reliabot modifies the `ruamel.yaml` indentation settings to generate Dependabot
configuration that's mostly compatible with the `prettier` formatter. If you
prefer a different style, you can change the indentation with Reliabot comments
modifying `ruamel.yaml`’s `mapping`, `offset`, and `sequence` settings:

```
---
# reliabot: mapping=2
# reliabot: offset=2 sequence=4
```

> ⭐️**Note**: When configuring indentation settings, choose values so that
> `sequence` > `offset` or Reliabot may fail.

The `ruamel.yaml` indentation settings are hard to explain or understand, but
this reformatted copy of an example from GitHub Docs may help:

```
# reliabot: mapping=9 offset=4 sequence=7
# Use `allow` to specify which dependencies to maintain

version: 2
updates:
    -  package-ecosystem: npm
       directory: /
       schedule:
                interval: weekly
       allow:
      # Allow updates for Lodash
           -  dependency-name: lodash
      # Allow updates for React and any packages starting "react"
           -  dependency-name: react*
```

- `offset` sets the indent for the `-` sequence indicator under `updates`:

  ```
  ⎵⎵⎵⎵-  package-ecosystem: npm
  ```

- `sequence` sets the indent for the values in the `updates` sequence,
  including the first item:

  ```
  ⎵⎵⎵⎵-⎵⎵package-ecosystem: npm
  ⎵⎵⎵⎵⎵⎵⎵directory: /
  ```

- `mapping` sets the indent for the values in the `schedule` mapping:

  ```
         schedule:
         ⎵⎵⎵⎵⎵⎵⎵⎵⎵interval: weekly
  ```

If any indentation setting appears more than once, Reliabot uses the last one.

> ⚠️**Important**: Indentation settings are **ignored** for comment lines,
> which keep whatever indentation they already had. If you change indentation
> settings, you may have to correct the indentation of comments: manually or
> with a YAML formatter. This is one reason YAML formatters in your
> `.pre-commit-config.yaml` should come _after_ Reliabot.

If you need more control of the formatting of `.pre‑commit-config.yaml`, you
can configure pre-commit to use a YAML formatter like one of these:

- [prettier][16] (use mapping=2 offset=2 sequence=4 for compatibility)
- [Golang `yamlfmt`][17]
- [Python `yamlfmt`][18] (also uses `ruamel.yaml` and its configuration
  settings).

If you do use another formatter, it's helpful to adjust the reliabot settings
for indentation in `dependabot.yml` to match your formatter configuration.

> ⛔️**Warning**: Some combinations of indentation values can generate invalid
> YAML output that `ruamel.yaml` can't parse. Reliabot checks that it can parse
> the updated `dependabot.yml` contents. If not, it doesn't update the file and
> instead fails with an exit code of 3, printing an error message like the
> following:
>
> ```
> YAML (indent?) error: {'mapping': 2, 'offset': 2, 'sequence': 2}:
> while parsing a block collection ...
> ```

### Suppressing YAML start markers

YAML files can have a [“document start” line][19] with three hyphens (`---`)
before the YAML content of the file. This marks the start of a YAML document.
Although YAML checkers may complain if it's missing, it isn't required.
Reliabot adds this line to `dependabot.yml` if you leave it out—if that's a
problem, you can have Reliabot remove it instead, by adding a Reliabot comment
like the following at the start of `dependabot.yml`:

```
# reliabot: yaml-start=off
```

If the YAML start setting appears more than once, Reliabot uses the last one.

Reliabot always removes YAML “document end” lines with three dots (`...`) at
the end of a `dependabot.yml` file as these files have no reason to use one.

### YAML version

The `ruamel.yaml` parser [follows the YAML 1.2 specification][20], but if you
need to use YAML 1.1 features you can do so by specifying the YAML version
before the document start marker, like this:

```
%YAML 1.1
---
```

## Reliabot configuration summary

| Comment tag        | Affects           | Repeats  | Notes                  |
| ------------------ | ----------------- | :------: | ---------------------- |
| `grouping`=_value_ | new entries       | Override | `no`, `by-deps`, `all` |
| `ignore`=_path_    | adding entries    |  Append  | ignores `/` at start   |
| `keep`=_path_      | removing entries  |  Append  | ignores `/` at start   |
| `mapping`=_int_    | mapping indent    | Override | int>0 (default 4)      |
| `offset`=_int_     | seq. mark indent  | Override | int≥0 (default 2)      |
| `sequence`=_int_   | seq. value indent | Override | int>offset (default 4) |
| `width`=_int_      | line width wrap   | Override | + indent? (default 80) |
| `yaml-start`=`off` | initial `---`     | Override | or any "truthy" string |

[1]: https://www.terraform.io/use-cases/infrastructure-as-code
[2]: https://translate.google.com/?sl=la&tl=en&text=Quis%20renovatores%20ipsos%20renovat%3F&op=translate
[3]: https://docs.github.com/en/code-security/dependabot
[4]: https://docs.github.com/en/code-security/dependabot/dependabot-version-updates/about-dependabot-version-updates
[5]: https://pre-commit.com/
[6]: https://pre-commit.ci/
[7]: https://docs.astral.sh/uv/
[8]: https://pypi.org/project/pyre2-updated
[9]: #options
[10]: https://pre-commit.com/#quick-start
[11]: #installing-with-re2
[12]: https://docs.renovatebot.com/
[13]: https://docs.renovatebot.com/configuration-options
[14]: https://brew.sh/
[15]: https://github.com/dupuy/reliabot/blame/1a44935/reliabot/reliabot.py#L460-L470
[16]: https://prettier.io/docs/en/precommit#option-2-pre-commithttpsgithubcompre-commitpre-commit
[17]: https://github.com/google/yamlfmt
[18]: https://github.com/jumanjihouse/pre-commit-hook-yamlfmt
[19]: https://www.yaml.info/learn/document.html#start
[20]: https://yaml.dev/doc/ruamel.yaml/pyyaml/#Defaulting_to_YAML_1.2_support
