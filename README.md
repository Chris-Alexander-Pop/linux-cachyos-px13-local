# CachyOS PX13 local kernel

Arch package for the ASUS ProArt PX13, tracking signed CachyOS 7.3 stable
releases. The initial base is [CachyOS 7.3.8-1](https://github.com/CachyOS/linux/releases/tag/cachyos-7.3.8-1).
See [NOTES.audio.md](NOTES.audio.md) for what changed in the PX13 patch port
and what needs testing on the laptop.

- `./update-px13.py --check-only` reports the latest eligible release and the
  state of the tracked series at kernel.org.
- `./update-px13.py --build-only` builds without installing.
- `./build-package 7.3.8 1` builds a specific release without installing.
- Topgrade runs `update-px13.py` as the **PX13 kernel** custom command.
  It builds and installs newer signed 7.3 point releases through pacman
  (with normal sudo authentication). It does nothing when up to date. A failed
  patch or build stops the update; a new series requires a patch rebase. Topgrade's `co` build
  flags still apply to the AUR step; this project's build runs locally.

The recipe verifies the release signature against the CachyOS signing
fingerprints and checks the archive, pinned packaging config, and local patch
hashes. It uses Clang without LTO so it can retain BTF and sched_ext with the
installed pahole. It builds the distribution's module set including PX13
SmartAmp, RT721, and v4l2loopback, without installing kernel headers. When
rebasing the patch or config, update the corresponding hash in `PKGBUILD`.

## Boot and recovery

The first install is `sudo python3 install-first.py 7.3.8-1` after the build
and after saving the `7.2.9-3` AUR package in `artifacts/`. It installs the
new local package while preserving a Zen boot route, tests the actual EFI
and initramfs artifacts in QEMU, then selects the local PX13 build for Enter.
F2/Insert on the Linux icon still offers Zen. It does not reboot.

For rollback, boot Zen and use the preserved AUR package in `artifacts/` and
the rEFInd backup at `/boot/EFI/refind/linux-px13.conf.before-local`. Reinstall
the old package with `pacman -U` and accept removal of the conflicting local
package. Restore the backup menu only after the old kernel and initramfs have
been regenerated. Neither action is necessary to use Zen.
