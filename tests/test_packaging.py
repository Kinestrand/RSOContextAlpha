import subprocess
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from rso_context import cli, mcp_runtime
from rso_context.mcp_contract import SDK_REQUIREMENT

ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_pyproject_matches_runtime(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["scripts"]["rso-context"], "rso_context.cli:main")
        self.assertTrue(callable(cli.main))
        self.assertEqual(project["optional-dependencies"]["mcp"], [SDK_REQUIREMENT])
        pinned = (ROOT / "requirements-mcp.txt").read_text(encoding="utf-8")
        self.assertIn(SDK_REQUIREMENT, pinned.splitlines())
        self.assertEqual(project["dependencies"], [])

    def test_install_runtime_pins_sdk_without_requirements_file(self):
        # A wheel install has no requirements-mcp.txt beside the package.
        calls = []

        def fake_run(args, **_):
            calls.append(args)
            return subprocess.CompletedProcess(args, 1, "", "stop here")

        with mock.patch.object(mcp_runtime, "requirements_path", return_value=ROOT / "no-such-file.txt"), \
                mock.patch.object(mcp_runtime.venv.EnvBuilder, "create"), \
                mock.patch.object(mcp_runtime, "runtime_python", return_value=Path("python")), \
                mock.patch.object(mcp_runtime.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                mcp_runtime.install_runtime(ROOT / "no-such-runtime")
        self.assertIn(SDK_REQUIREMENT, calls[0])
        self.assertNotIn("-r", calls[0])


if __name__ == "__main__":
    unittest.main()
