import ast
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (
    ROOT / ".agents/skills/gnucash-import/references/templates/script-template.py"
)


@contextmanager
def working_directory(path: Path) -> Iterator[None]:
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class RuntimePathTest(unittest.TestCase):
    @staticmethod
    def _targets():
        paths = sorted((ROOT / "scripts").glob("*_import.py"))
        if len(paths) != 32:
            raise AssertionError(f"expected 32 import scripts, found {len(paths)}")
        return paths + [TEMPLATE]

    @staticmethod
    def _resolver(path: Path, source_file: Path) -> Callable[[], Path]:
        tree = ast.parse(path.read_text())
        function = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "find_project_root"
        )
        namespace: dict[str, Any] = {
            "Path": Path,
            "__file__": str(source_file),
            "os": os,
        }
        exec(  # noqa: S102 runs a function extracted from a repository script, not untrusted input
            compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"),
            namespace,
        )
        return cast(Callable[[], Path], namespace["find_project_root"])

    @staticmethod
    def _root(path: Path) -> Path:
        (path / ".agents/skills/gnucash-import").mkdir(parents=True)
        return path

    def test_all_resolvers_honor_precedence_fallback_spaces_and_failure(self):
        for target in self._targets():
            with (
                self.subTest(target=target.name),
                tempfile.TemporaryDirectory() as temporary,
            ):
                base = Path(temporary)
                env_root = self._root(base / "environment root with spaces")
                cwd_root = self._root(base / "working root with spaces")
                source_root = self._root(base / "source root with spaces")
                source_file = source_root / "scripts" / target.name
                source_file.parent.mkdir()
                resolver = self._resolver(target, source_file)

                with (
                    patch.dict(os.environ, {"GNUCASH_IMPORT_ROOT": str(env_root)}),
                    working_directory(cwd_root),
                ):
                    self.assertEqual(env_root, resolver())
                with (
                    patch.dict(os.environ, {}, clear=True),
                    working_directory(cwd_root),
                ):
                    self.assertEqual(cwd_root.resolve(), resolver().resolve())
                # The script's own location is never a candidate: a copy under a
                # shared directory such as /tmp must not trust a planted root.
                with (
                    patch.dict(os.environ, {}, clear=True),
                    working_directory(base),
                    self.assertRaisesRegex(FileNotFoundError, "GNUCASH_IMPORT_ROOT"),
                ):
                    resolver()

    def test_resolvers_do_not_derive_root_from_script_location(self):
        for target in self._targets():
            with self.subTest(target=target.name):
                tree = ast.parse(target.read_text())
                function = next(
                    node
                    for node in tree.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == "find_project_root"
                )
                names = {
                    node.id for node in ast.walk(function) if isinstance(node, ast.Name)
                }
                self.assertNotIn("__file__", names)

    def test_copied_scripts_ignore_root_planted_beside_copy(self):
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("GNUCASH_")
        }
        for target in self._targets()[:-1]:
            with (
                self.subTest(target=target.name),
                tempfile.TemporaryDirectory() as temporary,
            ):
                base = Path(temporary)
                planted = self._root(base / "planted")
                references = planted / ".agents/skills/gnucash-import/references"
                references.mkdir()
                (references / "account-guid-cache.json").write_text('{"accounts": {}}')
                (references / "personal.json").write_text("{}")
                copy = planted / "scripts" / "import.py"
                copy.parent.mkdir()
                shutil.copyfile(target, copy)
                (copy.parent / "raw.txt").write_text("")
                empty = base / "empty"
                empty.mkdir()

                result = subprocess.run(
                    [sys.executable, str(copy), "review"],
                    capture_output=True,
                    check=False,
                    cwd=empty,
                    env=environment,
                    text=True,
                )

                self.assertNotEqual(0, result.returncode)
                self.assertIn("Cannot find the repository root", result.stderr)


if __name__ == "__main__":
    unittest.main()
