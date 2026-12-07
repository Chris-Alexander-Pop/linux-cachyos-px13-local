#!/usr/bin/env python3
"""Update the locally built CachyOS 7.3 kernel after its manual first install."""

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from urllib.request import Request, urlopen


PROJECT = Path(__file__).resolve().parent
PACKAGE = "linux-cachyos-px13-local"
ARCH = "x86_64"
SERIES = (7, 3)
SERIES_NAME = ".".join(map(str, SERIES))
TAG = re.compile(rf"cachyos-{re.escape(SERIES_NAME)}\.(0|[1-9][0-9]*)-([1-9][0-9]*)")
KERNEL_VERSION = re.compile(r"([0-9]+)\.([0-9]+)(?:\.([0-9]+))?")
KERNEL_ORG = "https://www.kernel.org/releases.json"
# GitHub lists recent releases first. Bound the lookup to its largest page.
CACHYOS = "https://api.github.com/repos/CachyOS/linux/releases?per_page=100"
BOOT = Path("/boot")
REFIND = BOOT / "EFI/refind/linux-px13.conf"


class UpdateError(Exception):
    """The updater cannot safely continue."""


@dataclass(frozen=True, order=True)
class Release:
    point: int
    revision: int

    @property
    def kernel(self):
        return f"{SERIES_NAME}.{self.point}"

    @property
    def version(self):
        return f"{self.kernel}-{self.revision}"


def warn(message):
    print(f"PX13 warning: {message}", file=sys.stderr, flush=True)


def fetch_json(url):
    request = Request(url, headers={"User-Agent": PACKAGE, "Accept": "application/json"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except (OSError, ValueError) as exc:
        raise UpdateError(f"could not read {url}: {exc}") from exc


def parse_kernel_version(value):
    match = KERNEL_VERSION.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    major, minor, point = match.groups()
    return int(major), int(minor), int(point or 0)


def active_upstream_point(feed):
    if not isinstance(feed, dict) or not isinstance(feed.get("releases"), list):
        raise UpdateError("kernel.org feed has no releases list")
    latest = feed.get("latest_stable")
    latest_version = parse_kernel_version(latest.get("version")) if isinstance(latest, dict) else None
    if latest_version is None:
        raise UpdateError("kernel.org feed has no valid latest stable version")
    if latest_version[:2] > SERIES:
        warn(f"kernel.org latest stable is {latest['version']}; this updater stays on {SERIES_NAME}")

    tracked = []
    for row in feed["releases"]:
        if not isinstance(row, dict) or row.get("moniker") not in ("stable", "longterm"):
            continue
        version = parse_kernel_version(row.get("version"))
        if version is not None and version[:2] == SERIES:
            eol = row.get("iseol")
            if not isinstance(eol, bool):
                raise UpdateError(f"kernel.org has no valid EOL status for {row['version']}")
            tracked.append((version[2], eol))
    if not tracked:
        raise UpdateError(
            f"kernel.org no longer lists {SERIES_NAME} as a stable or longterm series; "
            "review maintenance status and port the PX13 patches before moving to another series"
        )
    point, eol = max(tracked)
    if eol:
        raise UpdateError(
            f"kernel.org marks {SERIES_NAME}.{point} end-of-life; "
            "port the PX13 patches before moving to another series"
        )
    return point


def latest_cachyos_release(feed):
    if not isinstance(feed, list):
        raise UpdateError("CachyOS GitHub response is not a releases list")

    eligible = []
    incomplete = []
    for row in feed:
        if not isinstance(row, dict) or row.get("draft") is not False or row.get("prerelease") is not False:
            continue
        tag = row.get("tag_name")
        match = TAG.fullmatch(tag) if isinstance(tag, str) else None
        if match is None:
            continue
        release = Release(*map(int, match.groups()))
        assets = row.get("assets")
        names = {
            entry["name"]
            for entry in assets
            if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        } if isinstance(assets, list) else set()
        tarball = f"{tag}.tar.gz"
        if {tarball, f"{tarball}.asc"} <= names:
            eligible.append(release)
        else:
            incomplete.append(release)

    if not eligible:
        raise UpdateError(
            f"no published CachyOS {SERIES_NAME} release has both the tarball and detached "
            "signature in the last 100 release entries"
        )
    latest = max(eligible)
    if incomplete and max(incomplete) > latest:
        warn(f"CachyOS {max(incomplete).version} is missing the tarball or detached signature")
    return latest


def capture(*args, check=True):
    return subprocess.run(
        args, check=check, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}
    )


def installed_version():
    result = capture("pacman", "-Q", "--", PACKAGE, check=False)
    if result.returncode == 1 and result.stderr.strip() == f"error: package '{PACKAGE}' was not found":
        return None
    if result.returncode != 0:
        raise UpdateError(f"pacman could not query {PACKAGE}: {result.stderr.strip()}")
    fields = result.stdout.split()
    if len(fields) != 2 or fields[0] != PACKAGE:
        raise UpdateError(f"unexpected pacman query output: {result.stdout.strip()!r}")
    return fields[1]


def vercmp(left, right):
    result = capture("vercmp", left, right)
    try:
        return int(result.stdout.strip())
    except ValueError as exc:
        raise UpdateError(f"unexpected vercmp output: {result.stdout.strip()!r}") from exc


@contextmanager
def update_lock():
    lock_path = PROJECT / ".build" / "update-px13.lock"
    lock_path.parent.mkdir(exist_ok=True)
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UpdateError("another PX13 update or build-only run is in progress") from exc
        yield


def check_boot_mount():
    result = capture(
        "findmnt", "--mountpoint", str(BOOT), "--json", "--output", "TARGET,FSTYPE,OPTIONS",
        check=False,
    )
    mounts = json.loads(result.stdout).get("filesystems", []) if result.returncode == 0 else []
    if (
        len(mounts) != 1
        or mounts[0].get("target") != str(BOOT)
        or mounts[0].get("fstype") != "vfat"
        or "rw" not in mounts[0].get("options", "").split(",")
    ):
        raise UpdateError(f"{BOOT} must be a read-write vfat mountpoint to install {PACKAGE}")


def refind_has_local_entry(config):
    """Check for both local boot paths in one manual (not submenu) entry."""
    expected = {"loader": f"/vmlinuz-{PACKAGE}", "initrd": f"/initramfs-{PACKAGE}.img"}
    depth = 0
    entry = None
    for line in config.splitlines():
        tokens = shlex.split(line, comments=True)
        if not tokens:
            continue
        directive = tokens[0].lower()
        if depth == 0 and directive == "menuentry":
            entry = {}
        elif entry is not None and depth == 1 and directive in expected and len(tokens) == 2:
            entry[directive] = tokens[1]
        depth += tokens.count("{") - tokens.count("}")
        if depth == 0 and "}" in tokens:
            if entry == expected:
                return True
            entry = None
    return False


def check_refind():
    try:
        config = REFIND.read_text()
    except PermissionError:
        result = capture("sudo", "cat", "--", str(REFIND), check=False)
        if result.returncode != 0:
            raise UpdateError(f"could not read {REFIND}: {result.stderr.strip()}")
        config = result.stdout
    if not refind_has_local_entry(config):
        raise UpdateError(f"{REFIND} has no manual entry pointing to both {PACKAGE} boot files")


def build_and_verify(release):
    subprocess.run(
        [str(PROJECT / "build-package"), release.kernel, str(release.revision)],
        cwd=PROJECT, check=True,
    )
    artifact = PROJECT / "artifacts" / f"{PACKAGE}-{release.version}-{ARCH}.pkg.tar.zst"
    if artifact.is_symlink() or not artifact.is_file():
        raise UpdateError(f"build did not produce the expected package: {artifact}")

    result = capture("pacman", "-Qip", "--", str(artifact))
    expected = {"Name": PACKAGE, "Version": release.version, "Architecture": ARCH}
    for key, value in expected.items():
        values = re.findall(rf"^{key}[ \t]*:[ \t]*([^\r\n]*)", result.stdout, re.MULTILINE)
        if values != [value]:
            raise UpdateError(f"invalid package metadata in {artifact.name}: {key} {values!r}, expected {value!r}")
    return artifact


def check_installed_boot(release):
    kernel_release = release.version + PACKAGE.removeprefix("linux")
    modules = Path("/usr/lib/modules") / kernel_release
    subprocess.run(
        ["sudo", "cmp", "--", str(modules / "vmlinuz"), str(BOOT / f"vmlinuz-{PACKAGE}")],
        check=True,
    )
    result = capture("sudo", "lsinitcpio", "--cpio", "--list",
                     str(BOOT / f"initramfs-{PACKAGE}.img"))
    releases = set(re.findall(
        r"^(?:\./)?(?:usr/)?lib/modules/([^/\n]+)(?:/|$)", result.stdout, re.MULTILINE,
    ))
    if releases != {kernel_release}:
        raise UpdateError(f"boot initramfs does not contain modules for {kernel_release}; Zen remains the fallback")


def run_update(*, check_only, build_only):
    upstream = active_upstream_point(fetch_json(KERNEL_ORG))
    release = latest_cachyos_release(fetch_json(CACHYOS))
    if release.point < upstream:
        warn(f"CachyOS {release.version} lags behind kernel.org {SERIES_NAME}.{upstream}")
    elif release.point > upstream:
        raise UpdateError(
            f"CachyOS {release.version} is ahead of kernel.org {SERIES_NAME}.{upstream}; "
            "the point release is not confirmed upstream"
        )

    current = installed_version()
    if current is not None and vercmp(release.version, current) <= 0:
        print(f"{PACKAGE} {current} is up to date (CachyOS candidate: {release.version})", flush=True)
        return
    if current is None:
        print(f"{PACKAGE} is not installed; candidate: {release.version}", flush=True)
        if not build_only:
            print("First installation and rEFInd migration are manual. Use --build-only to prepare the package.")
            return
    else:
        print(f"{PACKAGE}: {current} -> {release.version}", flush=True)

    if check_only:
        return
    if not build_only:
        check_boot_mount()

    artifact = build_and_verify(release)
    if build_only:
        print(f"Built {artifact}", flush=True)
        return

    # A build may take a long time. Check local state again before handing off to pacman.
    current = installed_version()
    if current is None:
        raise UpdateError(f"{PACKAGE} was removed during the build; the first install must be manual")
    if vercmp(release.version, current) <= 0:
        print(f"{PACKAGE} {current} was updated during the build; skipping installation")
        return
    check_refind()
    check_boot_mount()
    subprocess.run(["sudo", "pacman", "-U", "--noconfirm", "--", str(artifact)], check=True)
    check_installed_boot(release)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-only", action="store_true", help="report status without building or installing")
    mode.add_argument("--build-only", action="store_true", help="build a newer or initial package without installing")
    args = parser.parse_args(argv)
    try:
        with nullcontext() if args.check_only else update_lock():
            run_update(check_only=args.check_only, build_only=args.build_only)
    except (UpdateError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"PX13 update failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
