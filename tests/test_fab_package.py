# Copyright (c) 2026 Iron Fang Studio. MIT License, see LICENSE.
from __future__ import annotations

import zipfile

import pytest

import fab_package
from fab_package import normalize_pattern, tokens_match


def errors(result, text: str) -> list[str]:
    return [e for e in result.report.errors if text in e]


def warnings(result, text: str) -> list[str]:
    return [w for w in result.report.warnings if text in w]


def entries(result) -> list[str]:
    with zipfile.ZipFile(result.zip_path) as archive:
        return archive.namelist()


# --------------------------------------------------------------------------------------------------
# The fixture passes
# --------------------------------------------------------------------------------------------------

def test_good_plugin_packages(plugin):
    result = plugin.package()
    assert result.ok, result.report.errors
    assert result.name == "GoodPlugin"
    assert result.version == "1.0.0"
    assert result.zip_path.name == "GoodPlugin_1.0.0.zip"
    assert entries(result) == [
        "GoodPlugin/Config/FilterPlugin.ini",
        "GoodPlugin/Docs/index.md",
        "GoodPlugin/GoodPlugin.uplugin",
        "GoodPlugin/README.md",
        "GoodPlugin/Resources/Icon128.png",
        "GoodPlugin/Source/GoodPlugin/GoodPlugin.Build.cs",
        "GoodPlugin/Source/GoodPlugin/Private/GoodPlugin.cpp",
        "GoodPlugin/Source/GoodPlugin/Public/GoodPlugin.h",
    ]


def test_unlisted_repo_files_are_left_out(plugin):
    # Typical repo clutter at the plugin root is not staged, so it is not an error either.
    plugin.write(".gitignore")
    plugin.write(".gitattributes")
    plugin.write(".github/workflows/ci.yml")
    plugin.write("LICENSE.md")
    plugin.write("Binaries/Win64/UnrealEditor-GoodPlugin.dll")
    plugin.write("Intermediate/Build/Win64/x.obj")
    plugin.write("Config/DefaultGoodPlugin.ini")
    result = plugin.package()
    assert result.ok, result.report.errors
    assert not [e for e in entries(result) if "git" in e or "LICENSE" in e or "Binaries" in e
                or "Intermediate" in e or "DefaultGoodPlugin" in e]


def test_content_and_shaders_are_staged_by_default(plugin):
    plugin.write("Content/Materials/M_Thing.uasset")
    plugin.source("Shaders/Private/Thing.usf")
    result = plugin.package()
    assert result.ok, result.report.errors
    assert "GoodPlugin/Content/Materials/M_Thing.uasset" in entries(result)
    assert "GoodPlugin/Shaders/Private/Thing.usf" in entries(result)


def test_tests_and_restricted_folders_are_excluded(plugin):
    plugin.write("Tests/Thing.txt")
    plugin.source("Source/GoodPlugin/NoRedist/Secret.h")
    plugin.add_filters("/Tests/...")
    result = plugin.package()
    assert result.ok, result.report.errors
    # /Tests/ listed in FilterPlugin.ini wins over the default exclude, as in UAT...
    assert "GoodPlugin/Tests/Thing.txt" in entries(result)
    # ...but restricted folders are excluded after every other rule.
    assert not [e for e in entries(result) if "NoRedist" in e]


def test_zip_is_deterministic(plugin, tmp_path):
    first = plugin.package().zip_path.read_bytes()
    (plugin.root / "README.md").touch()
    second = plugin.package(out_dir=tmp_path / "dist2").zip_path.read_bytes()
    assert first == second


def test_platform_filter_file_is_read(plugin):
    plugin.write("Extras/Win64Only.txt")
    plugin.write("Config/FilterPluginWin64.ini", "[FilterPlugin]\n/Extras/...\n")
    result = plugin.package()
    assert result.ok, result.report.errors
    assert "GoodPlugin/Extras/Win64Only.txt" in entries(result)
    assert "GoodPlugin/Config/FilterPluginWin64.ini" in entries(result)


def test_out_dir_inside_plugin_is_not_packaged(plugin):
    plugin.add_filters("/...")
    plugin.package(out_dir=plugin.root / "dist")
    result = plugin.package(out_dir=plugin.root / "dist")
    assert result.ok, result.report.errors
    assert not [e for e in entries(result) if "/dist/" in e]


def test_check_only_writes_nothing(plugin):
    result = plugin.package(write=False)
    assert result.ok
    assert result.zip_path is None
    assert not plugin.out_dir.exists()


# --------------------------------------------------------------------------------------------------
# FilterPlugin.ini wildcard expansion
# --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("pattern, tokens", [
    ("/README.md", ["README.md"]),
    ("/Docs/", ["Docs", "..."]),
    ("/Extras/...", ["Extras", "..."]),
    ("*.pdb", ["...", "*.pdb"]),
    ("Docs/index.md", ["Docs", "index.md"]),
    ("/Docs/...md", ["Docs", "...", "*md"]),
    ("...", ["..."]),
    ("\\Binaries\\ThirdParty\\*.dll", ["Binaries", "ThirdParty", "*.dll"]),
])
def test_normalize_pattern(pattern, tokens):
    assert normalize_pattern(pattern) == tokens


@pytest.mark.parametrize("pattern, path, expected", [
    ("/README.md", "README.md", True),
    ("/README.md", "Docs/README.md", False),
    ("README.md", "Docs/README.md", True),           # no slash: any folder
    ("/Docs/", "Docs/a/b/c.md", True),
    ("/Docs/...", "Docs/index.md", True),
    ("/Docs/*.md", "Docs/index.md", True),
    ("/Docs/*.md", "Docs/sub/index.md", False),     # * does not cross folders
    ("/Docs/.../*.md", "Docs/index.md", True),      # ... matches zero folders
    ("/Docs/.../*.md", "Docs/a/b/index.md", True),
    ("/Docs/?.md", "Docs/a.md", True),
    ("/Docs/?.md", "Docs/ab.md", False),
    ("/docs/INDEX.MD", "Docs/index.md", True),      # case-insensitive, as in UAT
    ("/Docs/*.", "Docs/README", True),              # trailing '.' means no extension
    ("/Docs/*.", "Docs/README.md", False),
    ("/Binaries/ThirdParty/*.dll", "Binaries/ThirdParty/foo.dll", True),
    ("/Binaries/ThirdParty/*.dll", "Binaries/ThirdParty/Win64/foo.dll", False),
    ("/Binaries/ThirdParty/.../*.dll", "Binaries/ThirdParty/Win64/foo.dll", True),
])
def test_pattern_matching(pattern, path, expected):
    assert tokens_match(normalize_pattern(pattern), tuple(path.split("/"))) is expected


def test_wildcards_are_expanded(plugin):
    plugin.write("Extras/a.txt")
    plugin.write("Extras/deep/b.txt")
    plugin.write("Extras/deep/c.bin")
    plugin.add_filters("/Extras/.../*.txt")
    result = plugin.package()
    assert result.ok, result.report.errors
    names = entries(result)
    assert "GoodPlugin/Extras/a.txt" in names
    assert "GoodPlugin/Extras/deep/b.txt" in names
    assert "GoodPlugin/Extras/deep/c.bin" not in names


def test_exclude_rule_and_last_rule_wins(plugin):
    plugin.write("Extras/keep.txt")
    plugin.write("Extras/drop.txt")
    plugin.write("Extras/back.txt")
    plugin.add_filters("/Extras/...", "-/Extras/*.txt", "/Extras/keep.txt", "/Extras/back.txt")
    result = plugin.package()
    assert result.ok, result.report.errors
    names = entries(result)
    assert "GoodPlugin/Extras/keep.txt" in names
    assert "GoodPlugin/Extras/back.txt" in names
    assert "GoodPlugin/Extras/drop.txt" not in names


def test_exclude_rule_removes_dotfile_from_source(plugin):
    plugin.write("Source/.clang-format")
    assert errors(plugin.package(), "dotfile")
    plugin.add_filters("-.clang-format")
    result = plugin.package()
    assert result.ok, result.report.errors


def test_tagged_rule_is_ignored_like_buildplugin(plugin):
    plugin.write("Extras/a.txt")
    plugin.add_filters("{Internal} /Extras/...")
    result = plugin.package()
    assert result.ok, result.report.errors
    assert "GoodPlugin/Extras/a.txt" not in entries(result)
    assert warnings(result, "tagged rule")


def test_other_sections_are_ignored(plugin):
    plugin.write("Extras/a.txt")
    plugin.add_filters("[Other]", "/Extras/...")
    result = plugin.package()
    assert result.ok, result.report.errors
    assert "GoodPlugin/Extras/a.txt" not in entries(result)


def test_wildcard_matching_nothing_is_a_warning(plugin):
    plugin.add_filters("/Extras/*.txt")
    result = plugin.package()
    assert result.ok
    assert warnings(result, "matches no files")


def test_missing_listed_file_fails(plugin):
    plugin.add_filters("/CHANGELOG.md")
    result = plugin.package()
    assert errors(result, "'/CHANGELOG.md', which does not exist")
    assert result.zip_path is None
    assert not plugin.out_dir.exists()


def test_folder_listed_without_slash_fails(plugin):
    plugin.filters("/Docs", "/README.md")
    result = plugin.package()
    assert errors(result, "without a trailing '/'")


# --------------------------------------------------------------------------------------------------
# Binaries / Build / Intermediate / Saved
# --------------------------------------------------------------------------------------------------

def test_third_party_binaries_allowed_when_listed(plugin):
    plugin.write("Binaries/ThirdParty/Win64/foo.dll")
    plugin.add_filters("/Binaries/ThirdParty/...")
    result = plugin.package()
    assert result.ok, result.report.errors
    assert "GoodPlugin/Binaries/ThirdParty/Win64/foo.dll" in entries(result)


def test_third_party_binaries_not_listed_warns(plugin):
    plugin.write("Binaries/ThirdParty/Win64/foo.dll")
    result = plugin.package()
    assert result.ok
    assert "GoodPlugin/Binaries/ThirdParty/Win64/foo.dll" not in entries(result)
    assert warnings(result, "Binaries/ThirdParty/ exists")


def test_other_binaries_fail_even_when_listed(plugin):
    plugin.write("Binaries/Win64/UnrealEditor-GoodPlugin.dll")
    plugin.add_filters("/Binaries/...")
    assert errors(plugin.package(), "build product")


@pytest.mark.parametrize("rel", [
    "Build/Notes.txt",
    "Intermediate/Build/x.txt",
    "Saved/Logs/x.log",
    "Source/GoodPlugin/Intermediate/x.txt",
])
def test_local_folders_fail(plugin, rel):
    plugin.write(rel)
    plugin.add_filters("/...")
    assert errors(plugin.package(), "Fab's review rejects")


def test_build_folder_below_root_is_fine(plugin):
    # e.g. a third-party library's own build scripts under Source/ThirdParty
    plugin.write("Source/ThirdParty/zlib/build/readme.txt")
    result = plugin.package()
    assert result.ok, result.report.errors


# --------------------------------------------------------------------------------------------------
# .uplugin checks
# --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("version", ["5.8", "5", "5.8.0-preview", ""])
def test_engine_version_format(plugin, version):
    plugin.edit(EngineVersion=version)
    assert errors(plugin.package(), "EngineVersion must be MAJOR.MINOR.PATCH")


def test_module_without_platform_list_fails(plugin):
    plugin.edit_module(PlatformAllowList=None)
    assert errors(plugin.package(), "has no PlatformAllowList or PlatformDenyList")


def test_module_with_deny_list_passes(plugin):
    plugin.edit_module(PlatformAllowList=None, PlatformDenyList=["IOS"])
    result = plugin.package()
    assert result.ok, result.report.errors


def test_allow_list_with_unsupported_platform_fails(plugin):
    plugin.edit_module(PlatformAllowList=["Win64", "Mac", "Linux", "Android"])
    assert errors(plugin.package(), "SupportedTargetPlatforms")


def test_runtime_allow_list_missing_platform_fails(plugin):
    plugin.edit_module(PlatformAllowList=["Win64"])
    assert errors(plugin.package(), "leaves out ['Linux', 'Mac']")


def test_editor_module_may_list_fewer_platforms(plugin):
    plugin.edit(SupportedTargetPlatforms=["Win64", "Mac", "Linux", "Android"])
    data = plugin.descriptor()
    data["Modules"][0]["PlatformAllowList"] = ["Win64", "Mac", "Linux", "Android"]
    data["Modules"].append({"Name": "GoodPluginEditor", "Type": "Editor", "PlatformAllowList": ["Win64", "Mac"]})
    plugin.uplugin.write_text(fab_package.json.dumps(data), encoding="utf-8")
    result = plugin.package()
    assert result.ok, result.report.errors


def test_legacy_whitelist_key_fails(plugin):
    plugin.edit_module(WhitelistPlatforms=["Win64"])
    assert errors(plugin.package(), "renamed to 'PlatformAllowList'")


def test_no_modules_fails(plugin):
    plugin.edit(Modules=[])
    assert errors(plugin.package(), "declares no modules")


def test_missing_supported_platforms_warns(plugin):
    plugin.edit(SupportedTargetPlatforms=None)
    result = plugin.package()
    assert result.ok
    assert warnings(result, "SupportedTargetPlatforms is empty")


def test_expect_version(plugin):
    assert plugin.package(expect_version="1.0.0").ok
    assert errors(plugin.package(expect_version="1.0.1"), "VersionName is '1.0.0'")


@pytest.mark.parametrize("ref_type, ref_name, value, expected", [
    ("tag", "1.2.0", "auto", "1.2.0"),
    ("tag", "v1.2.0", "auto", "1.2.0"),
    ("tag", "release-candidate", "auto", None),
    ("branch", "main", "auto", None),
    ("tag", "1.2.0", "none", None),
    ("tag", "1.2.0", "", None),
    ("branch", "main", "v2.0.0", "2.0.0"),
])
def test_resolve_expect_version(monkeypatch, ref_type, ref_name, value, expected):
    monkeypatch.setenv("GITHUB_REF_TYPE", ref_type)
    monkeypatch.setenv("GITHUB_REF_NAME", ref_name)
    assert fab_package.resolve_expect_version(value) == expected


def test_require_fab_url(plugin):
    assert errors(plugin.package(require_fab_url=True), "FabURL is empty")
    plugin.edit(FabURL="com.epicgames.launcher://ue/Fab/product/00000000-0000-0000-0000-000000000000")
    assert plugin.package(require_fab_url=True).ok


def test_two_uplugins_fail(plugin):
    plugin.write("Other.uplugin", "{}")
    assert errors(plugin.package(), "Expected exactly one .uplugin")


def test_invalid_json_fails(plugin):
    plugin.uplugin.write_text("{ not json", encoding="utf-8")
    assert errors(plugin.package(), "is not valid JSON")


def test_missing_filter_plugin_fails(plugin):
    (plugin.root / "Config" / "FilterPlugin.ini").unlink()
    assert errors(plugin.package(), "FilterPlugin.ini is missing")


# --------------------------------------------------------------------------------------------------
# File checks
# --------------------------------------------------------------------------------------------------

def test_docs_not_listed_fails(plugin):
    plugin.filters("/README.md")
    assert errors(plugin.package(), "Docs/ exists but FilterPlugin.ini does not list it")


def test_no_docs_at_all_warns(plugin):
    (plugin.root / "Docs" / "index.md").unlink()
    (plugin.root / "Docs").rmdir()
    plugin.filters("/README.md")
    result = plugin.package()
    assert result.ok
    assert warnings(result, "No Docs/ folder and no DocsURL")


@pytest.mark.parametrize("header", [
    "// A plugin by Example Studio.",
    "// Copyright Example Studio. All Rights Reserved.",
])
def test_source_without_copyright_and_year_fails(plugin, header):
    plugin.source("Source/GoodPlugin/Private/Extra.cpp", header=header)
    assert errors(plugin.package(), "needs a copyright notice")


def test_build_cs_needs_copyright(plugin):
    (plugin.root / "Source/GoodPlugin/GoodPlugin.Build.cs").write_text("using UnrealBuildTool;\n", encoding="utf-8")
    assert errors(plugin.package(), "GoodPlugin.Build.cs needs a copyright notice")


def test_third_party_source_is_exempt_from_copyright(plugin):
    plugin.source("Source/ThirdParty/zlib/zlib.h", header="/* zlib.h -- interface of the library */")
    result = plugin.package()
    assert result.ok, result.report.errors


def test_path_length(plugin):
    deep = "Source/GoodPlugin/Private/" + "VeryLongFolderName/" * 8 + "File.cpp"
    plugin.source(deep)
    result = plugin.package()
    assert errors(result, "Fab allows 170")
    assert plugin.package(max_path_length=400).ok


@pytest.mark.parametrize("name", ["LICENSE", "LICENSE.md", "licence.txt", "COPYING", "EULA.txt", "License-MIT.txt"])
def test_license_files_fail(plugin, name):
    plugin.write(f"Docs/{name}")
    assert errors(plugin.package(), "is a license file")


def test_license_word_in_other_names_is_fine(plugin):
    plugin.write("Docs/licensing-faq.md")
    result = plugin.package()
    assert result.ok, result.report.errors


@pytest.mark.parametrize("rel", ["Docs/.gitignore", "Docs/.hidden/page.md", ".gitattributes"])
def test_dotfiles_fail(plugin, rel):
    plugin.write(rel)
    plugin.add_filters("/...")
    assert errors(plugin.package(), "dotfile")


def test_forbidden_files(plugin):
    plugin.write("Config/DefaultGoodPlugin.ini")
    plugin.add_filters("/Config/...")
    result = plugin.package(forbidden_files=["DefaultGoodPlugin.ini"])
    assert errors(result, "matches forbidden-files pattern 'DefaultGoodPlugin.ini'")
    assert plugin.package(forbidden_files=["/Config/Other*.ini"]).ok


def test_split_patterns():
    assert fab_package.split_patterns("a.ini\n# comment\n\n b.ini , /Config/*.ini\n") == [
        "a.ini", "b.ini", "/Config/*.ini"]


# --------------------------------------------------------------------------------------------------
# Command line / GitHub integration
# --------------------------------------------------------------------------------------------------

def test_main_writes_github_outputs(plugin, tmp_path, monkeypatch):
    output = tmp_path / "github_output"
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", "v1.0.0")
    code = fab_package.main(["--plugin-dir", str(plugin.root), "--out-dir", str(plugin.out_dir),
                             "--expect-version", "auto", "--forbidden-files=-x.ini", "--require-fab-url=false"])
    assert code == 0
    values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    assert values["name"] == "GoodPlugin_1.0.0"
    assert values["version"] == "1.0.0"
    assert values["zip"].endswith("GoodPlugin_1.0.0.zip")
    assert "GoodPlugin/Docs/index.md" in summary.read_text(encoding="utf-8")


def test_main_fails_with_annotations(plugin, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    plugin.edit(EngineVersion="5.8")
    code = fab_package.main(["--plugin-dir", str(plugin.root), "--out-dir", str(plugin.out_dir)])
    assert code == 1
    assert "::error file=" in capsys.readouterr().out
    assert not plugin.out_dir.exists()


def test_main_tag_mismatch_fails(plugin, monkeypatch):
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", "2.0.0")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert fab_package.main(["--plugin-dir", str(plugin.root), "--out-dir", str(plugin.out_dir),
                             "--expect-version", "auto"]) == 1
