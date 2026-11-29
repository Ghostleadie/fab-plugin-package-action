# Fab Plugin Package

A GitHub Action that checks an Unreal Engine code plugin against the rules Fab's review enforces, then
zips it into the single-folder archive Fab expects. It runs on GitHub-hosted runners (Ubuntu, Windows or
macOS) in a couple of seconds. You don't need an engine install, a self-hosted runner or anything beyond
the runner's own Python.

It was written for [Cheat Manager Menu](https://www.ironfangstudio.co.uk/tools/cheat-manager-menu)
after its first Fab review came back with a list of packaging problems. Every check below is something
a Fab reviewer has asked a plugin to fix.

## What it does

1. Reads the `.uplugin` and `Config/FilterPlugin.ini`, and works out the files `RunUAT BuildPlugin`
   would stage from source: the `.uplugin`, `Source/`, `Resources/`, `Content/`, `Shaders/` and
   everything `FilterPlugin.ini` lists. `Config/FilterPlugin.ini` itself always goes in.
2. Runs the checks below. If any fail, it prints them as GitHub annotations on the offending files, writes
   them to the job summary, and fails the step without writing a zip.
3. Otherwise it writes `<out-dir>/<PluginName>_<VersionName>.zip`, containing one `<PluginName>/` folder,
   and sets the `zip`, `name` and `version` outputs. The zip is deterministic: the same files give the
   same bytes.

`Binaries/` and `Intermediate/` are never packaged, because Fab compiles the plugin itself.
`Binaries/ThirdParty/` is the exception: if `FilterPlugin.ini` lists it (for plugins that ship
prebuilt third-party DLLs), it is packaged.

## What it checks, and why

| Check | Why |
| --- | --- |
| `EngineVersion` is `MAJOR.MINOR.PATCH`, e.g. `5.8.0` | `BuildPlugin` writes it in this form, and Fab builds the plugin for the engine version it names. Catches `5.8`. |
| Every module has a `PlatformAllowList` or `PlatformDenyList` | Fab review: each module must declare its platforms; Cheat Manager Menu's first review failed on this. The UE4 names `WhitelistPlatforms`/`BlacklistPlatforms` are flagged too. |
| A module's `PlatformAllowList` only names platforms in `SupportedTargetPlatforms`, and runtime modules list all of them | Keeps each module's list in step with the platforms the plugin claims to support. Editor and developer modules may list fewer, since they only load on desktop hosts. |
| Every source file (`.h`, `.cpp`, `.inl`, `.cs` including `*.Build.cs`, `.usf`, `.ush`, ...) has a copyright notice with a year in its first 5 lines | Fab review: a copyright notice with the publisher name and year is required, and the 1.0 review flagged a `Build.cs` missing the year. Files under a `ThirdParty/` folder are skipped, since they carry their authors' notices. |
| `Config/FilterPlugin.ini` exists, and lists `Docs/` if the plugin has one | Fab review asked for `FilterPlugin.ini` to list `/Docs/` so the documentation ships with the plugin. |
| Every path in the zip, starting with the plugin folder, is 170 characters or less | Fab: "All file paths, starting with the overarching plugin folder, are 170 characters or less." |
| No `Binaries/` (except `Binaries/ThirdParty/`), `Build/`, `Intermediate/`, `Saved/` or `DerivedDataCache/` | Fab: the plugin folder must contain no unused or local folders. |
| No license files (`LICENSE`, `LICENCE`, `COPYING`, `EULA`, with or without an extension) | Fab review: remove all license files, because the Fab licence supersedes them and extra licence files confuse buyers. |
| No dotfiles or dot folders (`.gitignore`, `.gitattributes`, `.github/`, `.clang-format`, ...) | Fab review treated `.gitattributes` and `.gitignore` as unused files to remove. |
| Nothing matching `forbidden-files` | For files your plugin generates per project that must never ship. |
| `VersionName` matches the pushed tag (optional) | Stops a `1.2.0` tag shipping a descriptor that still says `1.1.0`. |
| `FabURL` is set (optional, `require-fab-url: true`) | Once a listing exists, the `.uplugin` should point at it. |
| Every file `FilterPlugin.ini` lists exists | Catches typos. A folder listed without a trailing `/` is an error too, because UAT then matches it as a file and packages nothing. |

Files that are never staged are not checked. A `LICENSE` or `.gitignore` at the root of your
repository is fine; it only fails if `FilterPlugin.ini` pulls it into the package.

## Usage

Check every pull request, and attach the zip to a GitHub release when you push a version tag:

```yaml
name: Package for Fab

on:
  pull_request:
  workflow_dispatch:
  push:
    tags: ["[0-9]+.[0-9]+.[0-9]+", "v[0-9]+.[0-9]+.[0-9]+"]

permissions:
  contents: read

jobs:
  package:
    runs-on: ubuntu-latest
    outputs:
      name: ${{ steps.fab.outputs.name }}
    steps:
      - uses: actions/checkout@v7

      - id: fab
        uses: Ghostleadie/fab-plugin-package-action@v1
        with:
          forbidden-files: |
            DefaultMyPlugin.ini

      # archive: false uploads the Fab zip as-is instead of wrapping it in another zip.
      - uses: actions/upload-artifact@v7
        with:
          path: ${{ steps.fab.outputs.zip }}
          archive: false
          if-no-files-found: error

  release:
    if: github.ref_type == 'tag'
    needs: package
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: actions/download-artifact@v8
        with:
          name: ${{ needs.package.outputs.name }}.zip
          # v8 unzips downloaded zips by default; keep the Fab zip as a file to attach.
          skip-decompress: true

      - env:
          GH_TOKEN: ${{ github.token }}
          GH_REPO: ${{ github.repository }}
          TAG: ${{ github.ref_name }}
          ZIP: ${{ needs.package.outputs.name }}.zip
        run: |
          if gh release view "$TAG" > /dev/null 2>&1; then
            gh release upload "$TAG" "$ZIP" --clobber
          else
            gh release create "$TAG" "$ZIP" --title "$TAG" --notes "Fab submission package."
          fi
```

For a plugin that lives in a subfolder of a project repository:

```yaml
      - uses: Ghostleadie/fab-plugin-package-action@v1
        with:
          plugin-dir: Plugins/MyPlugin
```

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `plugin-dir` | `.` | Folder holding the `.uplugin`, relative to the workspace. |
| `out-dir` | `dist` | Where to write the zip. If it is inside `plugin-dir`, it is never packaged. |
| `expect-version` | `auto` | Fail unless the `.uplugin` `VersionName` equals this. `auto` uses the pushed tag when it looks like a version (`1.2.0` or `v1.2.0`) and skips the check otherwise. `none` always skips it. |
| `forbidden-files` | (empty) | Patterns, one per line or comma-separated, for files that must never be packaged. Same syntax as `FilterPlugin.ini`; a pattern with no `/` matches in any folder. |
| `max-path-length` | `170` | Longest allowed path inside the zip. |
| `require-fab-url` | `false` | Fail if the `.uplugin` has no `FabURL`. |

## Outputs

| Output | Example |
| --- | --- |
| `zip` | `/home/runner/work/MyPlugin/MyPlugin/dist/MyPlugin_1.2.0.zip` |
| `name` | `MyPlugin_1.2.0` (the zip's file name without `.zip`, which is also the artifact name when uploaded with `archive: false`) |
| `version` | `1.2.0` |

## FilterPlugin.ini rules

Rules are read from the `[FilterPlugin]` section of `Config/FilterPlugin.ini`, plus
`Config/FilterPlugin<Platform>.ini` for each platform in `SupportedTargetPlatforms`. They are
expanded the same way UAT's `FileFilter` expands them:

- `/Docs/README.md`: a leading `/` is the plugin root.
- `*.pdb`: a pattern with no `/` matches in any folder.
- `/Docs/`: a trailing `/` means everything under that folder (same as `/Docs/...`).
- `*` matches any characters within one folder or file name, and `?` matches exactly one character.
- `...` matches any number of folders, including none: `/Binaries/ThirdParty/.../*.dll`.
- `-/Source/.../*.md`: a leading `-` excludes files. When rules overlap, the last matching rule wins.
- Matching is case-insensitive.
- Tagged rules (`{Tag} /Path`) are ignored, because `BuildPlugin` never passes tags.

Like `BuildPlugin`, the action excludes `/Tests/...` unless you list it, and always excludes the
restricted folders `NoRedist`, `NotForLicensees`, `LimitedAccess`, `CarefullyRedist` and
`EpicInternal`.

If a dotfile under `Source/` fails the check (`.clang-format`, `.editorconfig`), delete it or exclude
it with a rule such as `-.clang-format`.

## Limitations

- **It does not compile anything.** A plugin that passes every check here can still fail Fab's build.
  Build it yourself with `RunUAT BuildPlugin` for each engine version you list before you submit.
- It checks the rules Fab's reviewers have actually raised, not every item in Fab's technical
  requirements, and it can't check the listing, screenshots, descriptions or anything else reviewed
  outside the zip.
- Fab's rules change. If a review flags something this action missed, please open an issue.
- Folders for confidential console platforms, which `BuildPlugin` also excludes, aren't known to
  the action.
- Third-party libraries sometimes ship their own `LICENSE` files. Fab's review asked for all license
  files to be removed, so the action fails on them. Credit third-party code in your Fab listing instead.

## Running it locally

The action is one Python file that uses only the standard library (tested on Python 3.11 and 3.14):

```sh
python fab_package.py --plugin-dir path/to/MyPlugin --out-dir dist --check-only
python fab_package.py --help
```

Run the tests with `python -m pip install pytest` followed by `python -m pytest`.

## Made using Claude

This action, its tests and this README were made using [Claude Code](https://claude.com/claude-code),
Anthropic's AI coding assistant.

## License

[MIT](LICENSE). This licence covers the action itself, not the plugins you package with it.
