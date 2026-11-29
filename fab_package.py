#!/usr/bin/env python3
# Copyright (c) 2026 Iron Fang Studio. MIT License, see LICENSE.
"""Check an Unreal Engine code plugin against Fab's review rules and zip it for submission.

The zip holds a single <PluginName>/ folder with the files `RunUAT BuildPlugin` would stage from
source: the .uplugin, Source/, Resources/, Content/, Shaders/ and whatever Config/FilterPlugin.ini
lists, with FilterPlugin's "*", "?" and "..." wildcards and "-" exclude rules expanded the way UAT
expands them. Binaries/ and Intermediate/ are left out because Fab compiles the plugin itself;
Binaries/ThirdParty/ is packaged only when FilterPlugin.ini lists it.

No Unreal Engine is needed and nothing is compiled. Python standard library only.

Usage:
    python fab_package.py [--plugin-dir DIR] [--out-dir DIR] [--expect-version X.Y.Z|auto|none]
                          [--forbidden-files PATTERNS] [--max-path-length N] [--require-fab-url]

Exits non-zero, without writing a zip, if any check fails.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

# Fab: "All file paths, starting with the overarching plugin folder, are 170 characters or less."
DEFAULT_MAX_PATH_LENGTH = 170

# What BuildPlugin stages before reading FilterPlugin.ini (BuildPluginCommand.Automation.cs), minus
# the build products and generated headers, which Fab produces when it compiles the plugin, and minus
# /Binaries/ThirdParty/..., which this action packages only when FilterPlugin.ini asks for it.
DEFAULT_RULES = [
    ("/Resources/...", True),
    ("/Content/...", True),
    ("/Shaders/...", True),
    ("/Source/...", True),
    ("/Tests/...", False),
]

# BuildPlugin excludes these at any depth after all other rules, so nothing can include them.
RESTRICTED_FOLDERS = ["EpicInternal", "CarefullyRedist", "LimitedAccess", "NotForLicensees", "NoRedist"]

# Fab: "Plugin folder contains no unused or local folders (such as Binaries, Build, Intermediate, or
# Saved)." Binaries/ and Build/ are only checked at the plugin root (third-party libraries under Source/
# often have folders with those names); the generated ones below are rejected anywhere.
ANY_DEPTH_FORBIDDEN_DIRS = {"intermediate", "saved", "deriveddatacache"}

# Fab review: "Please remove all license files from your project. The FAB license supersedes any other
# license, and including additional license files may confuse buyers."
LICENSE_FILE = re.compile(r"^(LICEN[CS]E|COPYING|EULA)([._-].*)?$", re.IGNORECASE)

SOURCE_SUFFIXES = {".h", ".hh", ".hpp", ".hxx", ".c", ".cc", ".cpp", ".cxx", ".inl", ".cs", ".usf", ".ush"}
COPYRIGHT_SCAN_LINES = 5
YEAR = re.compile(r"\b(19|20)\d{2}\b")

# Module types that only load in the editor or tools, never in a packaged game.
HOST_ONLY_MODULE_TYPES = {
    "Editor", "EditorNoCommandlet", "EditorAndProgram", "Developer", "DeveloperTool", "UncookedOnly", "Program",
}

LEGACY_PLATFORM_KEYS = {"WhitelistPlatforms": "PlatformAllowList", "BlacklistPlatforms": "PlatformDenyList"}

TAG_VERSION = re.compile(r"^v?(\d+(?:\.\d+)*)$")


# --------------------------------------------------------------------------------------------------
# FilterPlugin.ini rules
# --------------------------------------------------------------------------------------------------

def normalize_pattern(pattern: str) -> list[str]:
    """Split a FilterPlugin pattern into per-folder tokens, the way UAT's FileFilter does.

    - A leading "/" anchors the pattern to the plugin root.
    - A pattern with no "/" at all (e.g. "*.pdb") matches in any folder.
    - A trailing "/" means everything under that folder.
    - "..." matches any number of folders (including none). Glued to a name it is split off, so
      "/Docs/...md" becomes "/Docs/.../*md".
    """
    p = pattern.strip().replace("\\", "/")
    if p.startswith("/"):
        p = p[1:]
    elif "/" not in p and not p.startswith("..."):
        p = ".../" + p
    if p.endswith("/"):
        p += "..."

    idx = p.find("...")
    while idx != -1:
        if idx > 0 and p[idx - 1] != "/":
            p = p[:idx] + "*/" + p[idx:]
            idx += 2
        idx += 3
        if idx < len(p) and p[idx] != "/":
            p = p[:idx] + "/*" + p[idx:]
            idx += 2
        idx = p.find("...", idx)
    return p.split("/")


def _token_regex(token: str) -> re.Pattern[str]:
    body = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in token)
    return re.compile(body, re.IGNORECASE | re.DOTALL)


def token_matches(pattern: str, name: str) -> bool:
    """Match one path component; "*" and "?" never cross a "/". Case-insensitive, as in UAT.

    A pattern ending in "." only matches names without an extension ("*." matches "README").
    """
    if pattern.endswith("."):
        return "." not in name and _token_regex(pattern[:-1]).fullmatch(name) is not None
    return _token_regex(pattern).fullmatch(name) is not None


def tokens_match(pattern: list[str], parts: tuple[str, ...], i: int = 0, j: int = 0) -> bool:
    if i == len(pattern):
        return j == len(parts)
    if pattern[i] == "...":
        return any(tokens_match(pattern, parts, i + 1, k) for k in range(len(parts), j - 1, -1))
    return j < len(parts) and token_matches(pattern[i], parts[j]) and tokens_match(pattern, parts, i + 1, j + 1)


def has_wildcard(pattern: str) -> bool:
    return "*" in pattern or "?" in pattern or "..." in pattern


@dataclass
class Rule:
    pattern: str
    include: bool
    origin: str = "default"
    tokens: list[str] = field(init=False)
    hits: int = 0

    def __post_init__(self) -> None:
        self.tokens = normalize_pattern(self.pattern)

    def matches(self, parts: tuple[str, ...]) -> bool:
        return tokens_match(self.tokens, parts)


def parse_rule_line(line: str) -> tuple[str, bool] | None:
    """One FilterPlugin.ini line to (pattern, include). None for lines BuildPlugin skips."""
    rule = line.strip()
    if rule.startswith("{"):
        # Tagged rules ("{Tag} /Path") only apply when the caller passes that tag; BuildPlugin passes
        # none, so it never applies them.
        return None
    if rule.startswith("-"):
        return rule[1:].strip(), False
    return rule, True


def read_filter_file(path: Path, rel: str, report: Report) -> list[Rule]:
    rules = []
    in_section = False
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("["):
            # UAT compares the section name case-sensitively.
            in_section = line == "[FilterPlugin]"
            continue
        if not in_section:
            continue
        parsed = parse_rule_line(line)
        if parsed is None:
            report.warning(f"'{line}' is a tagged rule; BuildPlugin ignores it, so it is ignored here too.",
                           file=rel, line=number)
            continue
        pattern, include = parsed
        if not pattern:
            continue
        if re.search(r"[^/\\]\.\.\.", pattern.lstrip("-")):
            report.warning(f"'{line}' glues '...' to a name; UAT expands that differently from this action. "
                           f"Put a '/' before '...' (for example '/Docs/...').", file=rel, line=number)
        rules.append(Rule(pattern, include, origin=f"{rel}:{number}"))
    return rules


# --------------------------------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------------------------------

@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    annotate: bool = False

    def _emit(self, level: str, message: str, file: str | None, line: int | None) -> None:
        if self.annotate:
            props = ",".join(p for p in (f"file={file}" if file else "", f"line={line}" if line else "") if p)
            print(f"::{level} {props}::{message}" if props else f"::{level}::{message}")
        else:
            where = f"{file}:{line}: " if file and line else f"{file}: " if file else ""
            print(f"{level.upper()}: {where}{message}")

    def error(self, message: str, file: str | None = None, line: int | None = None) -> None:
        self.errors.append(message)
        self._emit("error", message, file, line)

    def warning(self, message: str, file: str | None = None, line: int | None = None) -> None:
        self.warnings.append(message)
        self._emit("warning", message, file, line)


@dataclass
class Result:
    report: Report
    name: str = ""
    version: str = ""
    files: list[str] = field(default_factory=list)
    zip_path: Path | None = None

    @property
    def ok(self) -> bool:
        return not self.report.errors


# --------------------------------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------------------------------

def check_descriptor(descriptor: dict, expect_version: str | None, require_fab_url: bool, rel: str,
                     report: Report) -> None:
    engine_version = descriptor.get("EngineVersion", "")
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(engine_version)):
        report.error(f"EngineVersion must be MAJOR.MINOR.PATCH (e.g. 5.8.0); found '{engine_version}'.", file=rel)

    supported = descriptor.get("SupportedTargetPlatforms") or []
    if not supported:
        report.warning("SupportedTargetPlatforms is empty; Fab's review expects the plugin to list the "
                       "platforms it supports, and each module's PlatformAllowList is checked against it.",
                       file=rel)

    modules = descriptor.get("Modules") or []
    if not modules:
        report.error("The .uplugin declares no modules; a code plugin needs at least one.", file=rel)
    for module in modules:
        name = module.get("Name", "<unnamed>")
        for old, new in LEGACY_PLATFORM_KEYS.items():
            if old in module:
                report.error(f"Module '{name}' uses '{old}', which UE 5 renamed to '{new}'.", file=rel)
        allow = module.get("PlatformAllowList") or []
        deny = module.get("PlatformDenyList") or []
        if not allow and not deny:
            report.error(f"Module '{name}' has no PlatformAllowList or PlatformDenyList; Fab's review "
                         f"requires one on every module.", file=rel)
            continue
        if not allow or not supported:
            continue
        extra = sorted(set(allow) - set(supported))
        if extra:
            report.error(f"Module '{name}' PlatformAllowList has {extra}, which SupportedTargetPlatforms "
                         f"{sorted(supported)} does not list.", file=rel)
        missing = sorted(set(supported) - set(allow))
        if missing and module.get("Type", "Runtime") not in HOST_ONLY_MODULE_TYPES:
            report.error(f"Runtime module '{name}' PlatformAllowList {sorted(allow)} leaves out {missing} from "
                         f"SupportedTargetPlatforms; list the same platforms in both.", file=rel)

    version_name = str(descriptor.get("VersionName", ""))
    if expect_version and version_name != expect_version:
        report.error(f"Expected version {expect_version}, but the .uplugin VersionName is '{version_name}'.",
                     file=rel)

    if require_fab_url and not str(descriptor.get("FabURL", "")).strip():
        report.error("FabURL is empty; set it to the plugin's Fab listing "
                     "(com.epicgames.launcher://ue/Fab/product/<id>).", file=rel)


def check_files(plugin_name: str, plugin_dir: Path, files: list[str], forbidden: list[Rule], max_path_length: int,
                display_root: Path, report: Report) -> None:
    for rel in files:
        parts = tuple(rel.split("/"))
        archive_path = f"{plugin_name}/{rel}"
        shown = display_path(plugin_dir / rel, display_root)
        top = parts[0].lower()

        if len(archive_path) > max_path_length:
            report.error(f"{archive_path} is {len(archive_path)} characters; Fab allows {max_path_length}, "
                         f"counting from the plugin folder.", file=shown)

        if top == "binaries" and not (len(parts) > 2 and parts[1].lower() == "thirdparty"):
            report.error(f"{archive_path} is a build product; Fab compiles the plugin itself. Only "
                         f"Binaries/ThirdParty/ may ship.", file=shown)
        elif top == "build" and len(parts) > 1:
            report.error(f"{archive_path} is inside {parts[0]}/, a local folder Fab's review rejects.", file=shown)
        bad = [p for p in parts[:-1] if p.lower() in ANY_DEPTH_FORBIDDEN_DIRS]
        if bad:
            report.error(f"{archive_path} is inside {bad[0]}/, a generated folder Fab's review rejects.", file=shown)

        for rule in forbidden:
            if rule.matches(parts):
                report.error(f"{archive_path} matches forbidden-files pattern '{rule.pattern}'.", file=shown)

        if LICENSE_FILE.match(parts[-1]):
            report.error(f"{archive_path} is a license file; Fab's review rejects these because the Fab "
                         f"licence supersedes them.", file=shown)

        # Fab review: "Please remove all unused assets from the project (.gitattributes and .gitignore)."
        if any(part.startswith(".") for part in parts):
            report.error(f"{archive_path} is a dotfile or inside a dot folder; Fab's review treats these as "
                         f"unused. Delete it or exclude it with a '-' rule in FilterPlugin.ini.", file=shown)

        if Path(rel).suffix.lower() in SOURCE_SUFFIXES and "thirdparty" not in (p.lower() for p in parts[:-1]):
            text = (plugin_dir / rel).read_text(encoding="utf-8-sig", errors="replace")
            header = " ".join(text.splitlines()[:COPYRIGHT_SCAN_LINES])
            if "copyright" not in header.lower() or not YEAR.search(header):
                report.error(f"{archive_path} needs a copyright notice with the publisher name and year "
                             f"(e.g. '// Copyright 2026 Your Studio. All Rights Reserved.') in its first "
                             f"{COPYRIGHT_SCAN_LINES} lines.", file=shown)


# --------------------------------------------------------------------------------------------------
# Staging
# --------------------------------------------------------------------------------------------------

def display_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def walk_files(plugin_dir: Path, skip: Path | None) -> list[str]:
    """Every regular file under plugin_dir, relative and '/'-separated. Symlinks are skipped, as in UAT."""
    found = []
    for root, dirs, names in os.walk(plugin_dir, followlinks=False):
        root_path = Path(root)
        if skip is not None:
            dirs[:] = [d for d in dirs if (root_path / d).resolve() != skip]
        for name in names:
            path = root_path / name
            if path.is_symlink() or not path.is_file():
                continue
            found.append(path.relative_to(plugin_dir).as_posix())
    return sorted(found)


def stage(plugin_dir: Path, uplugin: Path, descriptor: dict, out_dir: Path, display_root: Path,
          report: Report) -> list[str]:
    filter_ini = plugin_dir / "Config" / "FilterPlugin.ini"
    if not filter_ini.is_file():
        report.error("Config/FilterPlugin.ini is missing; Fab's review requires it, listing Docs and any other "
                     "extra files to package.", file=display_path(filter_ini, display_root))
        return []

    filter_files = [filter_ini]
    for platform in descriptor.get("SupportedTargetPlatforms") or []:
        platform_ini = plugin_dir / "Config" / f"FilterPlugin{platform}.ini"
        if platform_ini.is_file():
            filter_files.append(platform_ini)

    rules = [Rule(pattern, include) for pattern, include in DEFAULT_RULES]
    filter_rules: list[Rule] = []
    for path in filter_files:
        filter_rules += read_filter_file(path, display_path(path, display_root), report)
    rules += filter_rules
    rules += [Rule(f".../{name}/...", False) for name in RESTRICTED_FOLDERS]

    skip = out_dir.resolve() if out_dir.resolve().is_relative_to(plugin_dir) else None
    all_files = walk_files(plugin_dir, skip)
    forced = {uplugin.name} | {path.relative_to(plugin_dir).as_posix() for path in filter_files}

    staged = []
    for rel in all_files:
        parts = tuple(rel.split("/"))
        best = None
        for rule in rules:
            if rule.matches(parts):
                rule.hits += 1
                best = rule
        if rel in forced or (best is not None and best.include):
            staged.append(rel)

    for rule in filter_rules:
        if not rule.include or rule.hits:
            continue
        target = plugin_dir / rule.pattern.lstrip("/\\")
        if has_wildcard(rule.pattern):
            report.warning(f"FilterPlugin.ini rule '{rule.pattern}' matches no files.", file=rule.origin)
        elif target.is_dir():
            report.error(f"FilterPlugin.ini lists folder '{rule.pattern}' without a trailing '/'; UAT then "
                         f"matches it as a file and packages nothing. Write '{rule.pattern.rstrip('/')}/'.",
                         file=rule.origin)
        else:
            report.error(f"FilterPlugin.ini lists '{rule.pattern}', which does not exist.", file=rule.origin)

    staged_set = set(staged)
    third_party = [f for f in all_files if f.lower().startswith("binaries/thirdparty/")]
    if third_party and not any(f in staged_set for f in third_party):
        report.warning("Binaries/ThirdParty/ exists but FilterPlugin.ini does not list it, so it is not "
                       "packaged. Add '/Binaries/ThirdParty/...' if the plugin needs those files.")

    docs = [f for f in all_files if f.lower().startswith("docs/")]
    if docs and not any(f in staged_set for f in docs):
        report.error("Docs/ exists but FilterPlugin.ini does not list it; Fab's review asks for '/Docs/' to be "
                     "listed so the documentation ships.", file=display_path(filter_ini, display_root))
    elif not docs and not str(descriptor.get("DocsURL", "")).strip():
        report.warning("No Docs/ folder and no DocsURL; Fab's review expects documentation for code plugins.")

    return staged


# --------------------------------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------------------------------

def write_zip(zip_path: Path, plugin_name: str, plugin_dir: Path, files: list[str]) -> None:
    """Deterministic zip: sorted entries, fixed timestamps and permissions, so the same files give the same bytes."""
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for rel in sorted(files):
            info = zipfile.ZipInfo(f"{plugin_name}/{rel}", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, (plugin_dir / rel).read_bytes(), compresslevel=9)


def package(plugin_dir: Path | str = ".", out_dir: Path | str = "dist", expect_version: str | None = None,
            forbidden_files: list[str] | None = None, max_path_length: int = DEFAULT_MAX_PATH_LENGTH,
            require_fab_url: bool = False, annotate: bool = False, write: bool = True) -> Result:
    report = Report(annotate=annotate)
    result = Result(report)
    display_root = Path.cwd().resolve()
    plugin_dir = Path(plugin_dir).resolve()
    out_dir = Path(out_dir)

    if not plugin_dir.is_dir():
        report.error(f"Plugin folder {plugin_dir} does not exist.")
        return result
    uplugins = sorted(plugin_dir.glob("*.uplugin"))
    if len(uplugins) != 1:
        report.error(f"Expected exactly one .uplugin in {display_path(plugin_dir, display_root) or '.'}, "
                     f"found {len(uplugins)}.")
        return result
    uplugin = uplugins[0]
    rel_uplugin = display_path(uplugin, display_root)
    try:
        descriptor = json.loads(uplugin.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        report.error(f"{uplugin.name} is not valid JSON: {exc}", file=rel_uplugin)
        return result
    if not isinstance(descriptor, dict):
        report.error(f"{uplugin.name} must be a JSON object.", file=rel_uplugin)
        return result

    result.name = uplugin.stem
    result.version = str(descriptor.get("VersionName", "")) or "0.0.0"
    forbidden = [Rule(pattern, True, origin="forbidden-files") for pattern in (forbidden_files or [])]

    check_descriptor(descriptor, expect_version, require_fab_url, rel_uplugin, report)
    result.files = stage(plugin_dir, uplugin, descriptor, out_dir, display_root, report)
    check_files(result.name, plugin_dir, result.files, forbidden, max_path_length, display_root, report)

    if report.errors or not write:
        return result

    out_dir.mkdir(parents=True, exist_ok=True)
    result.zip_path = (out_dir / f"{result.name}_{result.version}.zip").resolve()
    write_zip(result.zip_path, result.name, plugin_dir, result.files)
    return result


def resolve_expect_version(value: str | None) -> str | None:
    """'auto' uses the pushed tag when it looks like a version (1.2.0 or v1.2.0); '' or 'none' disables."""
    value = (value or "").strip()
    if value.lower() in ("", "none", "false"):
        return None
    if value.lower() == "auto":
        if os.environ.get("GITHUB_REF_TYPE") != "tag":
            return None
        match = TAG_VERSION.match(os.environ.get("GITHUB_REF_NAME", ""))
        return match.group(1) if match else None
    match = TAG_VERSION.match(value)
    return match.group(1) if match else value


def split_patterns(value: str | None) -> list[str]:
    patterns = []
    for chunk in re.split(r"[\n,]", value or ""):
        chunk = chunk.strip()
        if chunk and not chunk.startswith("#"):
            patterns.append(chunk)
    return patterns


def parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plugin-dir", default=".", help="Folder holding the .uplugin (default: .)")
    parser.add_argument("--out-dir", default="dist", help="Where to write the zip (default: dist)")
    parser.add_argument("--expect-version", default="none",
                        help="Fail unless the .uplugin VersionName equals this. 'auto' takes it from the pushed "
                             "tag (v prefix stripped); 'none' skips the check (default: none)")
    parser.add_argument("--forbidden-files", default="",
                        help="Newline- or comma-separated FilterPlugin-style patterns that must not be packaged")
    parser.add_argument("--max-path-length", type=int, default=DEFAULT_MAX_PATH_LENGTH,
                        help=f"Longest allowed path inside the zip (default: {DEFAULT_MAX_PATH_LENGTH})")
    parser.add_argument("--require-fab-url", nargs="?", const="true", default="false",
                        help="Fail if the .uplugin has no FabURL (default: false)")
    parser.add_argument("--check-only", action="store_true", help="Run the checks without writing a zip")
    args = parser.parse_args(argv)

    if args.max_path_length < 1:
        parser.error("--max-path-length must be a positive number")

    result = package(
        plugin_dir=args.plugin_dir,
        out_dir=args.out_dir,
        expect_version=resolve_expect_version(args.expect_version),
        forbidden_files=split_patterns(args.forbidden_files),
        max_path_length=args.max_path_length,
        require_fab_url=parse_bool(args.require_fab_url),
        annotate=os.environ.get("GITHUB_ACTIONS") == "true",
        write=not args.check_only,
    )

    write_summary(result)
    if not result.ok:
        print(f"\n{len(result.report.errors)} check(s) failed; no zip written.")
        return 1

    if result.zip_path is None:
        print(f"All checks passed for {result.name} {result.version} ({len(result.files)} files); no zip written.")
    else:
        print(f"Wrote {result.zip_path} ({len(result.files)} files, {result.zip_path.stat().st_size:,} bytes):")
    for rel in result.files:
        print(f"  {result.name}/{rel}")

    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as out:
            out.write(f"zip={result.zip_path or ''}\n")
            out.write(f"name={result.zip_path.stem if result.zip_path else ''}\n")
            out.write(f"version={result.version}\n")
    return 0


def write_summary(result: Result) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary or not result.name:
        return
    lines = [f"### Fab package: {result.name} {result.version}", ""]
    if result.report.errors:
        lines += [f"**{len(result.report.errors)} check(s) failed; no zip written.**", ""]
        lines += [f"- {message}" for message in result.report.errors]
    else:
        lines += [f"{len(result.files)} files packaged" + (f" into `{result.zip_path.name}`." if result.zip_path else ".")]
        lines += ["", "<details><summary>Files</summary>", "", "```"]
        lines += [f"{result.name}/{rel}" for rel in result.files]
        lines += ["```", "", "</details>"]
    if result.report.warnings:
        lines += ["", "Warnings:", ""] + [f"- {message}" for message in result.report.warnings]
    with open(summary, "a", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
