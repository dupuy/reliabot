# Dependabot configs in multi-package/mono-repo

Reliabot doesn't configure Dependabot for subdirectories that a parent
directory already covers, such as workspace members or nested modules, because
Dependabot updates them along with the parent. The `bundle_subdirs` function in
reliabot.py applies the rules set out below, which are kept in the
`BUNDLE_RULES` table.

Each rule names an ecosystem, the files that make a parent directory cover its
subdirectories (usually a manifest plus a lockfile), and the files that exempt
a subdirectory from that coverage (usually its own lockfile). Reliabot only
checks that these files exist. Reading the manifests to confirm that they
configure a workspace is a `TODO` for each ecosystem below. Suppression within
a single directory, such as `bun` over `npm`, is separate and uses the
`SUPPRESSES` map.

Dependabot doesn't support `npm-shrinkwrap.json`, so it is neither a root nor
an exempting file. There is a `TODO` to warn when Reliabot finds one.

## `bun` and `npm` packages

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

## `bundler` (Ruby gems)

The presence of `Gemfile` and `Gemfile.lock` (or `gems.rb` and `gems.locked`)
in a parent directory should suppress subdirectories with just `*.gemspec`
files and no `Gemfile`, `gems.rb`, or lock file.

## `cargo` (Rust crates)

`Cargo.toml` (with `[workspace]` but file read could just be a `TODO`) +
`Cargo.lock` in a directory suppresses subdirectories with just `Cargo.toml`
(no lock)

## `gomod` (Go modules)

`go.work` (plus optional root `go.mod`/`go.sum`) in a parent directory should
suppress subdirectories without `go.sum`.

## `gradle` (Java artifacts)

Root `settings.gradle(.kts)` + `gradle/libs.versions.toml` should suppress
`gradle` ecosystems in subdirectories.

## `maven` (Java artifacts)

Root `pom.xml` should suppress `maven` ecosystems in subdirectories.

## `mix` (Elixir packages)

`mix.exs` (with `apps_path: "apps"` but file read could just be a `TODO`) +
`mix.lock` in a parent directory should suppress subdirectories without
`mix.lock`.

## `nuget` (Windows packages)

`Directory.Packages.props` (Central Package Management) should suppress `nuget`
ecosystems in subdirectories (regardless of presence of `packages.lock,json` in
subdirectories).

## `pub` (Dart/Flutter packages)

`pubspec.yaml` (with `workspace: [...]` but file read could just be a `TODO`) +
`pubspec.lock` in a parent directory should suppress subdirectories without
`pubspec.lock`.

## `uv` (Python packages)

The presence of `uv.lock` in a parent directory suppresses `pip` ecosystem in
that directory and possibly in any subdirectories.

`pyproject.toml` (with `[tool.uv.workspace]` but file read could just be a
`TODO`) + `uv.lock` in a parent directory should suppress `pip` ecosystems in
subdirectories without `Pipfile.lock`, `pdm.lock`, `poetry.lock`, `pylock.toml`
or `uv.lock`.
