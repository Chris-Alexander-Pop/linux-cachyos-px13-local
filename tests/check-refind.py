#!/usr/bin/env python3
"""Exercise the staged PX13 rEFInd menu against a disposable copy of an ESP.

    tests/check-refind.py /path/to/linux-px13.conf
    tests/check-refind.py /path/to/linux-px13.conf --esp /path/to/esp-fixture

The fixture has the same layout as /boot (EFI/refind, EFI/Microsoft, kernels
and initramfs files). No packages, host boot settings or live ESP files are
changed. This test checks for the Windows menu entry and stops Linux at early
initramfs userspace. It requires QEMU x86_64, OVMF, and lsinitcpio.
"""

import argparse
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


INCLUDE = re.compile(
    r'^\s*include[ \t]+(?:"linux-px13\.conf"|linux-px13\.conf)'
    r'(?=[ \t]*(?:#|$))', re.IGNORECASE | re.MULTILINE,
)
OPTIONS = re.compile(r'^([ \t]*options[ \t]+")([^"\r\n]*)"', re.IGNORECASE | re.MULTILINE)
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]")
WINDOWS = re.compile(r"\bBoot (?:Microsoft|Windows)\b", re.IGNORECASE)
EARLY_HOOK = re.compile(r":: running early hook \[[^\]]+\]")


class CheckError(Exception):
    pass


def kernel_release(image):
    # x86 boot protocol: kernel_version at 0x20e is relative to 0x200.
    with image.open("rb") as f:
        f.seek(0x202)
        if f.read(4) != b"HdrS":
            raise CheckError(f"{image.name}: not an x86 bzImage")
        f.seek(0x20e)
        offset = int.from_bytes(f.read(2), "little")
        f.seek(0x200 + offset)
        version = f.read(512).split(b"\0", 1)[0].split(None, 1)
    if not offset or not version:
        raise CheckError(f"{image.name}: missing bzImage version string")
    return version[0].decode("ascii")


def check_pair(esp, pkgbase):
    kernel = esp / f"vmlinuz-{pkgbase}"
    initrd = esp / f"initramfs-{pkgbase}.img"
    release = kernel_release(kernel)
    if not release.endswith(pkgbase.removeprefix("linux")):
        raise CheckError(f"{kernel.name}: unexpected kernel release {release}")
    listing = subprocess.run(
        ["lsinitcpio", "--cpio", "--list", str(initrd)],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if listing.returncode:
        raise CheckError(f"cannot list {initrd.name}: {listing.stderr.strip()}")
    releases = set(re.findall(
        r"^(?:\./)?(?:usr/)?lib/modules/([^/\n]+)(?:/|$)", listing.stdout, re.MULTILINE,
    ))
    if releases != {release}:
        found = ", ".join(sorted(releases)) or "(none)"
        raise CheckError(f"{initrd.name}: expected modules for {release}; found {found}")
    return release, initrd.name


def stage_esp(source, target, override):
    shutil.copytree(source, target)
    refind = target / "EFI/refind"
    main = refind / "refind.conf"
    config = main.read_text()
    if not INCLUDE.search(config):
        raise CheckError(f"{source}/EFI/refind/refind.conf does not include linux-px13.conf")
    windows = target / "EFI/Microsoft/Boot/bootmgfw.efi"
    if not windows.is_file():
        raise CheckError("ESP does not contain EFI/Microsoft/Boot/bootmgfw.efi")

    def serial_options(match):
        options = match[2].strip()
        return f'{match[1]}{options} console=ttyS0,115200 loglevel=7"'

    instrumented, count = OPTIONS.subn(serial_options, override.read_text())
    if not count:
        raise CheckError(f"{override}: expected at least one quoted options directive")
    (refind / "linux-px13.conf").write_text(instrumented)
    # Disable auto-boot: a lost Enter must fail rather than boot on a timer.
    main.write_text(config + "\ntextonly\ntimeout 0\n")
    fallback = target / "EFI/BOOT"
    shutil.copytree(refind, fallback, dirs_exist_ok=True)
    (fallback / "refind_x64.efi").replace(fallback / "BOOTX64.EFI")
    # Otherwise automatic scanning lists the second rEFInd binary as a loader.
    (refind / "refind_x64.efi").unlink()


def serial_text(serial):
    try:
        return ANSI.sub("", serial.read_text(errors="replace"))
    except FileNotFoundError:
        return ""


def wait_for(vm, deadline, description, ready):
    while time.monotonic() < deadline:
        if vm.poll() is not None:
            raise CheckError(f"QEMU exited while waiting for {description}")
        result = ready()
        if result:
            return result
        time.sleep(0.05)
    raise CheckError(f"timed out waiting for {description}")


def connect_qmp(qmp, path):
    try:
        qmp.connect(str(path))
    except (FileNotFoundError, ConnectionRefusedError):
        return False
    return True


def qmp_command(qmp, messages, command, arguments=None):
    request = {"execute": command}
    if arguments is not None:
        request["arguments"] = arguments
    qmp.sendall(json.dumps(request).encode() + b"\n")
    for line in messages:
        reply = json.loads(line)
        if "error" in reply:
            raise CheckError(f"QMP {command}: {reply['error']['desc']}")
        if "return" in reply:
            return
    raise CheckError(f"QMP closed during {command}")


def send_key(qmp, messages, key):
    qmp_command(qmp, messages, "send-key", {
        "keys": [{"type": "qcode", "data": key}], "hold-time": 80,
    })


def check_boot(args, work, case, expected, fallback=False):
    stem = "zen" if fallback else "px13"
    serial, stderr = work / f"{stem}.serial", work / f"{stem}.qemu"
    nvram, qmp_path = work / f"{stem}.fd", work / f"{stem}.qmp"
    shutil.copyfile(args.ovmf_vars, nvram)
    command = [
        "qemu-system-x86_64", "-machine", "q35,accel=kvm:tcg",
        "-cpu", args.cpu, "-m", "2048", "-smp", "2",
        "-display", "none", "-monitor", "none", "-nic", "none", "-no-reboot",
        "-drive", f"if=pflash,format=raw,readonly=on,file={args.ovmf_code}",
        "-drive", f"if=pflash,format=raw,file={nvram}",
        "-drive", f"format=raw,file=fat:rw:fat32:{work / 'esp'}",
        "-serial", f"file:{serial}",
        "-qmp", f"unix:{qmp_path},server=on,wait=off",
    ]
    with stderr.open("w") as qemu_log, subprocess.Popen(command, stderr=qemu_log) as vm:
        try:
            deadline = time.monotonic() + args.timeout
            with socket.socket(socket.AF_UNIX) as qmp:
                wait_for(vm, deadline, "QMP socket", lambda: connect_qmp(qmp, qmp_path))
                qmp.settimeout(3)
                with qmp.makefile("rb") as messages:
                    if "QMP" not in json.loads(messages.readline()):
                        raise CheckError("invalid QMP greeting")
                    qmp_command(qmp, messages, "qmp_capabilities")

                    def main_menu():
                        text = serial_text(serial)
                        if "rEFInd - Main Menu" in text and args.menu_title in text and WINDOWS.search(text):
                            return text
                        return ""

                    main = wait_for(vm, deadline, "rEFInd menu with Linux and Windows", main_menu)
                    if fallback:
                        send_key(qmp, messages, "f2")
                        wait_for(
                            vm, deadline, "rEFInd Zen submenu entry",
                            lambda: args.zen_title in serial_text(serial)[len(main):],
                        )
                        send_key(qmp, messages, "down")
                        # send-key schedules a guest-side key release.
                        time.sleep(0.15)
                    send_key(qmp, messages, "ret")

                    release, initrd = expected

                    def early_userspace():
                        text = serial_text(serial)[len(main):]
                        version = re.search(r"\bLinux version (\S+)", text)
                        if version and version[1] != release:
                            raise CheckError(f"booted {version[1]}; expected {release}")
                        cmdline = re.search(r"\bKernel command line: ([^\n]+)\n", text)
                        if cmdline:
                            initrds = [
                                p.replace("\\", "/").lstrip("/")
                                for p in re.findall(r"(?:^|\s)initrd=(\S+)", cmdline[1])
                            ]
                            if initrds != [initrd]:
                                raise CheckError(f"booted with initrd={initrds}; expected {initrd}")
                        if version and cmdline and EARLY_HOOK.search(text):
                            return True
                        return False

                    wait_for(vm, deadline, "expected kernel and initramfs early hook", early_userspace)
        except (CheckError, OSError, ValueError) as error:
            last_lines = "\n".join(serial_text(serial).splitlines()[-24:])
            qemu_errors = stderr.read_text().strip()
            details = "\n".join(part for part in (qemu_errors, last_lines) if part)
            raise CheckError(f"{case}: {error}" + (f"\n{details}" if details else "")) from error
        finally:
            if vm.poll() is None:
                vm.terminate()
                try:
                    vm.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    vm.kill()
                    vm.wait()
    print(f"PASS {case}: {expected[0]} + {expected[1]} (Windows listed)", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("override", type=Path, help="staged linux-px13.conf to test")
    parser.add_argument("--esp", type=Path, default=Path("/boot"), help="read-only source ESP directory")
    parser.add_argument("--px13-pkgbase", default="linux-cachyos-px13-local",
                        help="package base for the expected PX13 kernel and initramfs filenames")
    parser.add_argument("--menu-title", default="Linux (CachyOS PX13)")
    parser.add_argument("--zen-title", default="Boot Zen (fallback)")
    parser.add_argument("--ovmf-code", type=Path, default=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"))
    parser.add_argument("--ovmf-vars", type=Path, default=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"))
    parser.add_argument("--cpu", default="max", help="QEMU CPU model (default: max)")
    parser.add_argument("--timeout", type=float, default=25, help="seconds per VM (default: 25)")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if not re.fullmatch(r"linux-[a-zA-Z0-9_.+-]+", args.px13_pkgbase):
        parser.error("--px13-pkgbase must be a Linux package basename")
    try:
        for path in (args.ovmf_code, args.ovmf_vars):
            if not path.is_file():
                raise CheckError(f"missing OVMF firmware: {path}")
        with tempfile.TemporaryDirectory(prefix="refind-") as directory:
            work = Path(directory)
            esp = work / "esp"
            stage_esp(args.esp, esp, args.override)
            px13 = check_pair(esp, args.px13_pkgbase)
            zen = check_pair(esp, "linux-zen")
            if px13[0] == zen[0]:
                raise CheckError("PX13 and Zen must have distinct kernel releases")
            check_boot(args, work, "default Enter", px13)
            check_boot(args, work, "F2 / Down / Enter", zen, fallback=True)
    except PermissionError as error:
        print(f"FAIL: {error}\nSupply a readable ESP fixture with --esp, or run with read access to /boot.",
              file=sys.stderr)
        return 1
    except (CheckError, OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
