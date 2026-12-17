# Dependabot configs in multi-package/mono-repo

The `bundle_subdirs` function in reliabot.py isn't using the right logic for
suppressing subdirectories that are handled in a parent or at the repository
root directory. The code is using parent lockfiles and overloading the
SUPPRESSES map in a way that passes the current `testdirs/` fixtures, but it's
not reflecting the true mechanisms, set out below.

## `bun` and `npm`

The presence of `bun.lock` in a parent directory suppresses `npm` ecosystem in
the same directory, and possibly in any subdirectories.

Potential `npm` ecosystems in subdirectories of a lockfile-containing parent
directory:

- both `package.json` & `bun.lock` (Bun)
- both `package.json` & `package-lock.json` (NPM)
- both `pnpm-workspace.yaml` & `pnpm-lock.yaml` (PNPM)
- both `package.json` & `yarn.lock` (Yarn)

should be suppressed unless they have a lock file themselves. Note that
existence of a `package.json` file is not truly sufficient, it has to have a
`"workspaces"` entry, but file read could just be a `TODO` for now.

## `cargo` (Rust)

`Cargo.toml` (with `[workspace]` but file read could just be a `TODO`) +
`Cargo.lock` in a directory suppresses subdirectories with just `Cargo.toml`
(no lock)

## `gomod` (Go)

`go.work` (plus optional root `go.mod`/`go.sum`) in a parent directory should
suppress subdirectories without `go.sum`.

## `gradle` (Java)

Root `settings.gradle(.kts)` + `gradle/libs.versions.toml` should suppress
`gradle` ecosystems in subdirectories.

## `maven` (Java)

Root `pom.xml` should suppress `maven` ecosystems in subdirectories.

## `mix` (Elixir)

`mix.exs` (with `apps_path: "apps"` but file read could just be a `TODO`) +
`mix.lock` in a parent directory should suppress subdirectories without
`mix.lock`.

## `nuget` (Windows)

`Directory.Packages.props` (Central Package Management) should suppress `nuget`
ecosystems in subdirectories (regardless of presence of `packages.lock,json` in
subdirectories).

## `pub` (Dart/Flutter)

`pubspec.yaml` (with `workspace: [...]` but file read could just be a `TODO`) +
`pubspec.lock` in a parent directory should suppress subdirectories without
`pubspec.lock`.

## `uv` (Python)

The presence of `uv.lock` in a parent directory suppresses `pip` ecosystem in
that directory and possibly in any subdirectories.

`pyproject.toml` (with `[tool.uv.workspace]` but file read could just be a
`TODO`) + `uv.lock` in a parent directory should suppress `pip` ecosystems in
subdirectories without `Pipfile.local`, `pdm.lock`, `poetry.lock`,
`pylock.toml` or `uv.lock`.
