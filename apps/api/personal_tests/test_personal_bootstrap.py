"""Offline startup checks. Never install into the Python running this suite."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import venv
from zipfile import ZipFile

import packaging

from apps.api.app.personal import bootstrap


class StartupTests(unittest.TestCase):
    def test_current_platform_pins_only(self):
        with TemporaryDirectory() as folder:
            lock = Path(folder) / "requirements.txt"
            lock.write_text(
                "# Generated lock\n"
                f"packaging=={packaging.__version__}\n"
                "    # via another package\n"
                "nasus-test-missing==1 ; sys_platform == 'not-a-platform'\n"
                f"nasus-test-required==1 ; sys_platform == '{sys.platform}' and implementation_name != 'missing'\n"
                "other-dependency==2\n", encoding="utf-8")
            self.assertEqual(bootstrap.inspect_requirements(lock), (["nasus-test-required", "other-dependency"], []))

    def test_frozen_application_does_not_use_pip_or_inspect_the_source_tree(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(bootstrap, "_inspect") as inspect:
            bootstrap.prepare()
        inspect.assert_not_called()

    def test_another_start_already_finished_installing(self):
        with TemporaryDirectory() as folder, patch.object(sys, "prefix", folder), \
                patch.object(bootstrap, "_inspect", side_effect=[(["playwright"], []), ([], [])]), \
                patch.object(bootstrap, "_run") as run:
            bootstrap.prepare()
        run.assert_not_called()

    def test_force_repair_only_for_broken_driver_and_recheck_failure_stops_launch(self):
        broken = ([], ["playwright==1.62.0"])
        with TemporaryDirectory() as folder, patch.object(sys, "prefix", folder), \
                patch.object(bootstrap, "_inspect", return_value=broken), \
                patch.object(bootstrap, "_run") as run:
            with self.assertRaisesRegex(SystemExit, "复检未通过"):
                bootstrap.prepare()
            self.assertEqual(run.call_args.args[-3:], ("--force-reinstall", "--no-deps", "playwright==1.62.0"))

    def test_install_failure_does_not_print_private_index_or_credentials(self):
        pin = next(s for s in bootstrap.REQUIREMENTS.read_bytes().splitlines() if s.startswith(b"playwright=="))
        error = b"Could not connect to https://user:private@example.invalid/\nNo matching distribution found for " + pin
        with patch.object(subprocess, "Popen") as popen, self.assertRaises(SystemExit) as raised:
            process = popen.return_value.__enter__.return_value
            process.returncode = 1
            process.communicate.return_value = (None, error)
            bootstrap._run("pip", "install")
        self.assertIn("PIP_FIND_LINKS", str(raised.exception))
        self.assertIn("playwright", str(raised.exception))
        self.assertNotIn("private", str(raised.exception))

    @staticmethod
    def wheel(directory, version):
        # A tiny local package makes upgrades reproducible with all indexes disabled.
        name = "nasus_startup_sample"
        dist = f"{name}-{version}.dist-info"
        with ZipFile(directory / f"{name}-{version}-py3-none-any.whl", "w") as wheel:
            wheel.writestr(f"{name}.py", f"version = '{version}'\n")
            wheel.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            wheel.writestr(f"{dist}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
            wheel.writestr(f"{dist}/RECORD", "".join(f"{path},,\n" for path in [*wheel.namelist(), f"{dist}/RECORD"]))

    def test_offline_start_without_pip_then_upgrade_and_restart_with_no_install_source(self):
        with TemporaryDirectory(prefix="nasus startup ") as directory:
            root = Path(directory)
            env_dir, wheels = root / "personal-venv", root / "wheels"
            wheels.mkdir()
            self.wheel(wheels, "1.0")
            self.wheel(wheels, "2.0")
            venv.create(env_dir, with_pip=False)
            python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            site = subprocess.check_output([python, "-c", "import sysconfig;print(sysconfig.get_path('purelib'))"],
                                           text=True, encoding="utf-8", env=dict(os.environ, PYTHONUTF8="1")).strip()
            shutil.copytree(Path(packaging.__file__).parent, Path(site) / "packaging")
            app = root / "sample"
            app.mkdir()
            for script in ("bootstrap.py", "__main__.py"):
                shutil.copy2(bootstrap.REQUIREMENTS.with_name(script), app / script)
            (app / "launcher.py").write_text("import sys, nasus_startup_sample as dep\n"
                                              "def main(): print('started', dep.version, sys.argv[1])\n")
            lock = app / "requirements.txt"
            env = {k: v for k, v in os.environ.items() if not k.startswith(("PIP_", "PYTHON"))}
            env.update(PYTHONUTF8="1", PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull, PIP_FIND_LINKS=str(wheels))

            def start(version, expected=0):
                lock.write_text(f"nasus-startup-sample=={version}\n")
                proc = subprocess.run([python, "-m", "sample", "with spaces"], cwd=root, env=env,
                                      text=True, encoding="utf-8", capture_output=True, timeout=90)
                self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
                if not expected:
                    self.assertIn(f"started {version} with spaces", proc.stdout)
                else:
                    self.assertNotIn("started", proc.stdout)
                return proc.stdout + proc.stderr

            self.assertIn("ensurepip", start("1.0"))
            self.assertIn("复检通过", start("2.0"))
            shutil.rmtree(wheels)
            self.assertIn("跳过安装", start("2.0"))
            env.update(PYTHONUTF8="0", PYTHONIOENCODING="cp1252:strict")
            self.assertIn("跳过安装", start("2.0"))
            self.assertIn("依赖安装失败", start("3.0", 1))
