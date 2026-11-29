# Copyright (c) 2026 Iron Fang Studio. MIT License, see LICENSE.
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fab_package  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "GoodPlugin"


class Plugin:
    """A throwaway copy of the GoodPlugin fixture that a test can break."""

    def __init__(self, root: Path, out_dir: Path) -> None:
        self.root = root
        self.out_dir = out_dir

    @property
    def uplugin(self) -> Path:
        return next(self.root.glob("*.uplugin"))

    def write(self, rel: str, text: str = "x\n") -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def source(self, rel: str, header: str = "// Copyright 2026 Example Studio. All Rights Reserved.") -> Path:
        return self.write(rel, f"{header}\n\nint Value = 0;\n")

    def filters(self, *lines: str) -> None:
        self.write("Config/FilterPlugin.ini", "[FilterPlugin]\n" + "\n".join(lines) + "\n")

    def add_filters(self, *lines: str) -> None:
        path = self.root / "Config" / "FilterPlugin.ini"
        path.write_text(path.read_text(encoding="utf-8") + "\n".join(lines) + "\n", encoding="utf-8")

    def descriptor(self) -> dict:
        return json.loads(self.uplugin.read_text(encoding="utf-8"))

    def edit(self, **changes) -> None:
        data = self.descriptor()
        for key, value in changes.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        self.uplugin.write_text(json.dumps(data, indent="\t"), encoding="utf-8")

    def edit_module(self, **changes) -> None:
        data = self.descriptor()
        module = data["Modules"][0]
        for key, value in changes.items():
            if value is None:
                module.pop(key, None)
            else:
                module[key] = value
        self.uplugin.write_text(json.dumps(data, indent="\t"), encoding="utf-8")

    def package(self, **kwargs) -> fab_package.Result:
        kwargs.setdefault("out_dir", self.out_dir)
        return fab_package.package(self.root, **kwargs)


@pytest.fixture
def plugin(tmp_path: Path) -> Plugin:
    root = tmp_path / "src" / "GoodPlugin"
    shutil.copytree(FIXTURE, root)
    return Plugin(root, tmp_path / "dist")

