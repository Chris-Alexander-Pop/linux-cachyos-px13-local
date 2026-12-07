"""Offline tests: python3 -m unittest discover -s tests -v"""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "update-px13.py"
SPEC = importlib.util.spec_from_file_location("update_px13", SCRIPT)
updater = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = updater
SPEC.loader.exec_module(updater)


def release(tag, *, draft=False, prerelease=False, signed=True):
    tarball = f"{tag}.tar.gz"
    assets = [{"name": tarball}]
    if signed:
        assets.append({"name": f"{tarball}.asc"})
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": assets}


def upstream(version="7.3.8", *, eol=False):
    return {
        "latest_stable": {"version": version},
        "releases": [
            {"moniker": "mainline", "version": "7.4-rc6", "iseol": False},
            {"moniker": "stable", "version": version, "iseol": eol},
        ],
    }


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(updater, "PROJECT", project))
        self.refind = project / "linux-px13.conf"
        self.enterContext(patch.object(updater, "REFIND", self.refind))
        self.refind_config = (
            'menuentry "Linux (PX13 local)" {\n'
            "    loader /vmlinuz-linux-cachyos-px13-local\n"
            "    initrd /initramfs-linux-cachyos-px13-local.img\n"
            '    submenuentry "Zen" {\n'
            "        loader /vmlinuz-linux-zen\n"
            "        initrd /initramfs-linux-zen.img\n"
            "    }\n"
            "}\n"
        )
        self.refind.write_text(self.refind_config)
        self.upstream = upstream()
        self.releases = [release("cachyos-7.3.8-1")]
        self.feed = self.enterContext(patch.object(updater, "fetch_json", side_effect=self.fetch))
        self.subprocess_run = self.enterContext(patch.object(updater.subprocess, "run", side_effect=self.command))
        self.current = "7.3.7-19"
        self.comparison = 1
        self.build_status = 0
        self.install_status = 0
        self.initramfs_release = "7.3.8-1-cachyos-px13-local"
        self.produce_artifact = True
        self.boot_mount_ok = True
        self.boot_mount_fs = "vfat"
        self.boot_mount_options = "rw,relatime"
        self.unmount_during_build = False
        self.new_installed_version = None
        self.package_metadata = {
            "Name": updater.PACKAGE,
            "Version": "7.3.8-1",
            "Architecture": "x86_64",
        }
        self.artifact = project / "artifacts/linux-cachyos-px13-local-7.3.8-1-x86_64.pkg.tar.zst"
        self.artifact.parent.mkdir()
        self.builder = [str(project / "build-package"), "7.3.8", "1"]
        self.installer = ["sudo", "pacman", "-U", "--noconfirm", "--", str(self.artifact)]

    def fetch(self, url):
        if url == updater.KERNEL_ORG:
            return self.upstream
        if url == updater.CACHYOS:
            return self.releases
        self.fail(f"unexpected feed request: {url}")

    def command(self, args, **kwargs):
        args = list(args)
        if args == ["pacman", "-Q", "--", updater.PACKAGE]:
            if self.current is None:
                error = f"error: package '{updater.PACKAGE}' was not found\n"
                return subprocess.CompletedProcess(args, 1, "", error)
            return subprocess.CompletedProcess(args, 0, f"{updater.PACKAGE} {self.current}\n", "")
        if args[0] == "vercmp":
            self.assertEqual(args, ["vercmp", "7.3.8-1", self.current])
            return subprocess.CompletedProcess(args, 0, f"{self.comparison}\n", "")
        if args[0] == "findmnt":
            self.assertEqual(args, [
                "findmnt", "--mountpoint", "/boot", "--json", "--output", "TARGET,FSTYPE,OPTIONS",
            ])
            if not self.boot_mount_ok:
                return subprocess.CompletedProcess(args, 1, "", "")
            data = {"filesystems": [{
                "target": "/boot", "fstype": self.boot_mount_fs, "options": self.boot_mount_options,
            }]}
            return subprocess.CompletedProcess(args, 0, json.dumps(data), "")
        if args == ["sudo", "cat", "--", str(self.refind)]:
            return subprocess.CompletedProcess(args, 0, self.refind_config, "")
        if args == self.builder:
            self.assertEqual(kwargs, {"cwd": updater.PROJECT, "check": True})
            if self.build_status:
                raise subprocess.CalledProcessError(self.build_status, args)
            if self.produce_artifact:
                self.artifact.touch()
            if self.unmount_during_build:
                self.boot_mount_ok = False
            if self.new_installed_version is not None:
                self.current = self.new_installed_version
                self.comparison = -1
            return subprocess.CompletedProcess(args, 0, "", "")
        if args == ["pacman", "-Qip", "--", str(self.artifact)]:
            self.assertEqual(kwargs["env"]["LC_ALL"], "C")
            output = "\n".join(f"{key:16}: {value}" for key, value in self.package_metadata.items())
            return subprocess.CompletedProcess(args, 0, output, "")
        if args == self.installer:
            self.assertEqual(kwargs, {"check": True})
            if self.install_status:
                raise subprocess.CalledProcessError(self.install_status, args)
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ["sudo", "cmp"]:
            self.assertEqual(args[3:], [
                "/usr/lib/modules/7.3.8-1-cachyos-px13-local/vmlinuz",
                "/boot/vmlinuz-linux-cachyos-px13-local",
            ])
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ["sudo", "lsinitcpio"]:
            self.assertEqual(args[-1], "/boot/initramfs-linux-cachyos-px13-local.img")
            return subprocess.CompletedProcess(
                args, 0, f"usr/lib/modules/{self.initramfs_release}/kernel/sound/a.ko\n", "",
            )
        self.fail(f"unexpected command: {args!r}")

    def invoke(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = updater.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def commands(self):
        return [list(call.args[0]) for call in self.subprocess_run.call_args_list]

    def test_newer_builds_and_installs_only_the_kernel(self):
        self.releases.insert(0, release("cachyos-7.4-rc6-1"))
        code, stdout, stderr = self.invoke()
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("7.3.7-19 -> 7.3.8-1", stdout)
        commands = self.commands()
        self.assertEqual(
            [command[0] for command in commands],
            ["pacman", "vercmp", "findmnt", self.builder[0], "pacman", "pacman", "vercmp", "findmnt", "sudo", "sudo", "sudo"],
        )
        self.assertEqual(commands[-3], self.installer)

    def test_bad_initramfs_is_reported_after_install(self):
        self.initramfs_release = "7.3.7-1-cachyos-px13-local"
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("Zen remains the fallback", stderr)

    def test_already_installed_and_newer_installed_are_noops(self):
        for current, comparison in (("7.3.8-1", 0), ("1:7.3.7-9", -1)):
            with self.subTest(current=current):
                self.subprocess_run.reset_mock()
                self.current = current
                self.comparison = comparison
                code, stdout, stderr = self.invoke()
                self.assertEqual((code, stderr), (0, ""))
                self.assertIn("up to date", stdout)
                self.assertEqual(len(self.commands()), 2)

    def test_check_only_is_read_only(self):
        code, stdout, stderr = self.invoke("--check-only")
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("7.3.8-1", stdout)
        self.assertEqual(len(self.commands()), 2)
        self.assertFalse((updater.PROJECT / ".build").exists())

    def test_topgrade_cannot_install_the_package_for_the_first_time(self):
        self.current = None
        code, stdout, stderr = self.invoke()
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("First installation and rEFInd migration are manual", stdout)
        self.assertEqual(self.commands(), [["pacman", "-Q", "--", updater.PACKAGE]])

    def test_build_only_can_prepare_the_first_package(self):
        self.current = None
        self.boot_mount_ok = False
        self.refind.unlink()
        code, stdout, stderr = self.invoke("--build-only")
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn(f"Built {self.artifact}", stdout)
        self.assertEqual(
            [command[0] for command in self.commands()], ["pacman", self.builder[0], "pacman"]
        )

    def test_wrong_boot_mount_aborts_before_build(self):
        for mount_ok, fs, options in ((False, "vfat", "rw"), (True, "btrfs", "rw"), (True, "vfat", "ro")):
            with self.subTest(mount_ok=mount_ok, fs=fs, options=options):
                self.subprocess_run.reset_mock()
                self.boot_mount_ok = mount_ok
                self.boot_mount_fs = fs
                self.boot_mount_options = options
                code, _, stderr = self.invoke()
                self.assertEqual(code, 1)
                self.assertIn("read-write vfat mountpoint", stderr)
                self.assertNotIn(self.builder, self.commands())
                self.assertNotIn(self.installer, self.commands())

    def test_boot_mount_disappearing_during_build_prevents_install(self):
        self.unmount_during_build = True
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("read-write vfat mountpoint", stderr)
        self.assertIn(self.builder, self.commands())
        self.assertNotIn(self.installer, self.commands())

    def test_manual_refind_entry_is_required_even_if_package_is_installed(self):
        self.refind.write_text(
            'menuentry "Old" {\n'
            "# loader /vmlinuz-linux-cachyos-px13-local\n"
            "loader /vmlinuz-linux-cachyos-px13\n"
            "initrd /initramfs-linux-cachyos-px13.img\n"
            'submenuentry "Not the default" {\n'
            "loader /vmlinuz-linux-cachyos-px13-local\n"
            "initrd /initramfs-linux-cachyos-px13-local.img\n"
            "}\n}\n"
        )
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("no manual entry", stderr)
        self.assertNotIn(self.installer, self.commands())

    def test_root_only_refind_config_is_read_before_install(self):
        with patch.object(Path, "read_text", side_effect=PermissionError):
            code, _, stderr = self.invoke()
        self.assertEqual((code, stderr), (0, ""))
        commands = self.commands()
        self.assertLess(commands.index(["sudo", "cat", "--", str(self.refind)]), commands.index(self.installer))

    def test_rechecks_installed_version_after_build(self):
        self.new_installed_version = "7.3.8-2"
        code, stdout, stderr = self.invoke()
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("was updated during the build", stdout)
        self.assertNotIn(self.installer, self.commands())

    def test_reports_a_failed_build_or_install(self):
        self.build_status = 42
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("exit status 42", stderr)
        self.assertNotIn(self.installer, self.commands())
        self.subprocess_run.reset_mock()
        self.build_status = 0
        self.install_status = 44
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("exit status 44", stderr)
        self.assertIn(self.installer, self.commands())

    def test_wrong_or_missing_artifact_is_not_installed(self):
        self.produce_artifact = False
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("did not produce the expected package", stderr)
        self.assertNotIn(self.installer, self.commands())
        self.produce_artifact = True
        for field in ("Name", "Version", "Architecture"):
            with self.subTest(field=field):
                original = self.package_metadata[field]
                self.package_metadata[field] = "wrong"
                code, _, stderr = self.invoke()
                self.assertEqual(code, 1)
                self.assertIn(f"{field} ['wrong']", stderr)
                self.assertNotIn(self.installer, self.commands())
                self.package_metadata[field] = original

    def test_lock_prevents_concurrent_writes_but_allows_check(self):
        with updater.update_lock():
            code, _, stderr = self.invoke("--build-only")
            self.assertEqual(code, 1)
            self.assertIn("another PX13 update", stderr)
            self.subprocess_run.assert_not_called()
            self.assertEqual(self.invoke("--check-only")[0], 0)

    def test_release_selection_uses_point_and_revision_and_rejects_nonstable_tags(self):
        self.releases.extend([
            release("cachyos-7.3.7-20"),
            release("cachyos-7.3.8-9"),
            release("cachyos-7.3.8-11"),
            release("cachyos-7.3.99-rc1-1"),
            release("cachyos-7.4-rc6-1"),  # GitHub sometimes doesn't mark RCs as prereleases.
            release("cachyos-7.4.0-1"),
            release("cachyos-6.18.99-1"),
            release("cachyos-7.3.99-1-lts"),
            release("cachyos-7.3.99-1", draft=True),
            release("cachyos-7.3.99-2", prerelease=True),
        ])
        self.assertEqual(updater.latest_cachyos_release(self.releases).version, "7.3.8-11")

    def test_missing_signature_fails_when_there_is_no_other_candidate(self):
        self.releases = [release("cachyos-7.3.8-1", signed=False)]
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("tarball and detached signature", stderr)
        self.subprocess_run.assert_not_called()

    def test_eol_or_disappearance_blocks_updates(self):
        for feed, message in (
            (upstream(eol=True), "end-of-life"),
            (upstream("7.4.1"), "no longer lists 7.3"),
        ):
            with self.subTest(feed=feed):
                self.upstream = feed
                self.feed.reset_mock()
                code, _, stderr = self.invoke()
                self.assertEqual(code, 1)
                self.assertIn(message, stderr)
                self.feed.assert_called_once_with(updater.KERNEL_ORG)
                self.subprocess_run.assert_not_called()

    def test_cachyos_lag_and_new_upstream_series_are_visible(self):
        self.upstream = upstream("7.3.9")
        self.upstream["latest_stable"]["version"] = "7.4.1"
        code, stdout, stderr = self.invoke("--check-only")
        self.assertEqual(code, 0)
        self.assertIn("7.3.8-1", stdout)
        self.assertIn("lags behind kernel.org 7.3.9", stderr)
        self.assertIn("latest stable is 7.4.1", stderr)

    def test_unconfirmed_upstream_point_fails_closed(self):
        self.upstream = upstream("7.3.7")
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("point release is not confirmed upstream", stderr)
        self.subprocess_run.assert_not_called()

    def test_feed_failures_do_not_build_or_install(self):
        self.feed.side_effect = updater.UpdateError("offline")
        code, _, stderr = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("offline", stderr)
        self.subprocess_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
