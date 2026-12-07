#!/usr/bin/env python3
"""Migrate rEFInd to the first local PX13 build, keeping Zen bootable."""

import argparse
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent
ESP = Path("/boot")
REFIND = ESP / "EFI/refind"
MENU = REFIND / "linux-px13.conf"
BACKUP = REFIND / "linux-px13.conf.before-local"
OLD = "linux-cachyos-px13"
NEW = "linux-cachyos-px13-local"
ZEN = "linux-zen"


def fail(message):
    raise SystemExit(message)


def query(*args):
    return subprocess.check_output(args, text=True, env={**os.environ, "LC_ALL": "C"}).strip()


def files(pkg):
    return f"vmlinuz-{pkg}", f"initramfs-{pkg}.img"


def present(pkg):
    return all((ESP / path).is_file() and (ESP / path).stat().st_size for path in files(pkg))


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        staged = Path(pending.name)
        try:
            pending.write(data)
            pending.flush()
            os.fsync(pending.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    os.sync()


def stage_menu(original, pkg, title):
    old_kernel, old_initramfs = files(OLD)
    kernel, initramfs = files(pkg)
    if original.count(f"loader /{old_kernel}") != 1 or original.count(f"initrd /{old_initramfs}") != 1:
        fail(f"{MENU} does not match the previous PX13 menu")
    return (
        original.replace(f"loader /{old_kernel}", f"loader /{kernel}")
        .replace(f"initrd /{old_initramfs}", f"initrd /{initramfs}")
        .replace(f"vmlinuz-{OLD},vmlinuz-{ZEN}", f"vmlinuz-{OLD},vmlinuz-{NEW},vmlinuz-{ZEN}")
        .replace('"Linux (CachyOS PX13)"', f'"{title}"')
    )


def test_boot(menu, watchdog_user):
    # Give the QEMU process just a temporary copy; it does not run as root.
    with tempfile.TemporaryDirectory(prefix="px13-verify-") as workdir:
        work = Path(workdir)
        work.chmod(0o755)
        fixture = work / "esp"
        fixture.mkdir(mode=0o755)
        windows = Path("EFI/Microsoft/Boot/bootmgfw.efi")
        for path in (
            Path("EFI/refind/refind_x64.efi"),
            Path("EFI/refind/refind.conf"),
            windows,
            *map(Path, (*files(ZEN), *files(NEW))),
        ):
            target = fixture / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ESP / path, target)
        theme = Path("EFI/refind/themes/killign-rEFInd")
        shutil.copytree(ESP / theme, fixture / theme, copy_function=shutil.copyfile)
        # FAT inherits the host's root-only mount mask; do not carry that
        # mask into the scratch copy read by the unprivileged QEMU test.
        fixture.chmod(0o755)
        for path in fixture.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        override = work / "linux-px13.conf"
        override.write_text(menu)
        override.chmod(0o644)
        subprocess.run(
            ["/usr/bin/runuser", "-u", watchdog_user, "--", "/usr/bin/python3",
             ROOT / "tests/check-refind.py", override, "--esp", fixture],
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="built version, e.g. 7.3.8-1")
    args = parser.parse_args()
    if os.geteuid() != 0:
        fail("Run with sudo to install the kernel and update rEFInd.")
    if not re.fullmatch(r"7\.3\.(?:0|[1-9]\d*)-[1-9]\d*", args.version, flags=re.ASCII):
        parser.error("expected a CachyOS 7.3 point release and revision")
    owner = ROOT.stat().st_uid
    if owner == 0:
        fail("The build checkout must be owned by an unprivileged user.")
    owner_name = pwd.getpwuid(owner).pw_name
    package = ROOT / "artifacts" / f"{NEW}-{args.version}-x86_64.pkg.tar.zst"
    if query("/usr/bin/pacman", "-Qp", "--", package) != f"{NEW} {args.version}":
        fail(f"Unexpected package name/version: {package}")
    mount = query("/usr/bin/findmnt", "-n", "-M", ESP, "-o", "FSTYPE,OPTIONS").split()
    if len(mount) != 2 or mount[0] != "vfat" or "rw" not in mount[1].split(","):
        fail("/boot is not mounted as a writable EFI filesystem.")
    if "include linux-px13.conf" not in (REFIND / "refind.conf").read_text().splitlines():
        fail("The active rEFInd config does not include linux-px13.conf.")
    if not present(ZEN):
        fail("Zen kernel or initramfs is missing; nothing has changed.")

    active = MENU.read_text()
    original = BACKUP.read_text() if BACKUP.exists() else active
    target = stage_menu(original, NEW, "Linux (CachyOS PX13)")
    recovery = stage_menu(original, ZEN, "Linux (Zen recovery)")
    if active not in (original, recovery, target):
        fail(f"{MENU} changed outside this migration; nothing has changed.")
    if not BACKUP.exists():
        if not present(OLD):
            fail("The existing PX13 kernel or initramfs is missing; nothing has changed.")
        if not (ROOT / "artifacts" / "linux-cachyos-px13-7.2.9-3-x86_64.pkg.tar.zst").is_file():
            fail("The old PX13 package archive is not staged for rollback.")
        atomic_write(BACKUP, original.encode())

    if active != target:
        atomic_write(MENU, recovery.encode())
    try:
        installed = subprocess.run(
            ["/usr/bin/pacman", "-Q", NEW], capture_output=True, text=True, check=False,
        )
        if installed.stdout.strip() != f"{NEW} {args.version}" or not present(NEW):
            # ALPM question 4 accepts the one declared conflict (the old PX13
            # package). No repository sync or dependency overrides are used.
            subprocess.run(
                ["/usr/bin/pacman", "-U", "--noconfirm", "--ask", "4", "--", package],
                check=True,
            )
        if not present(NEW):
            fail("mkinitcpio did not generate both new boot files. Zen remains available.")
        test_boot(target, owner_name)
        atomic_write(MENU, target.encode())
    except (OSError, subprocess.SubprocessError, SystemExit):
        if active == original and present(OLD):
            atomic_write(MENU, original.encode())
        else:
            atomic_write(MENU, recovery.encode())
        raise
    print(f"Installed {NEW} {args.version}; rEFInd Enter boots PX13, F2 selects Zen.")


if __name__ == "__main__":
    main()
