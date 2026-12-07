# Kernel packaging follows the Arch and CachyOS conventions. The builder
# supplies the authenticated CachyOS release version and archive digest.
pkgbase=linux-cachyos-px13-local
pkgname=$pkgbase
pkgver=${PX13_VERSION:-7.3.8}
pkgrel=${PX13_RELEASE:-1}
pkgdesc='CachyOS stable kernel with ASUS ProArt PX13 hardware fixes'
arch=('x86_64')
url='https://github.com/CachyOS/linux'
license=('GPL-2.0-only')
depends=('coreutils' 'kmod' 'initramfs')
makedepends=('bc' 'clang' 'cpio' 'gettext' 'libelf' 'lld' 'llvm' 'openssl'
             'pahole' 'patch' 'perl' 'python' 'rust' 'rust-bindgen' 'rust-src'
             'tar' 'xz' 'zstd')
optdepends=('linux-firmware: device firmware' 'wireless-regdb: Wi-Fi regulatory data'
            'scx-scheds: sched_ext schedulers')
provides=("linux-cachyos-px13=$pkgver-$pkgrel" 'ADIOS-MODULE' 'KSMBD-MODULE'
          'NTSYNC-MODULE' 'V4L2LOOPBACK-MODULE' 'VIRTUALBOX-GUEST-MODULES'
          'VHBA-MODULE' 'WIREGUARD-MODULE')
conflicts=('linux-cachyos-px13')
options=('!strip' '!debug' '!lto')

_srcname="cachyos-$pkgver-$pkgrel"
_release_url="https://github.com/CachyOS/linux/releases/download/$_srcname"
_config_commit=a69c6f05e8319899f9efd09dc3adcfbb7f213355
source=("$_release_url/$_srcname.tar.gz"{,.asc}
        "cachyos-7.3.config::https://raw.githubusercontent.com/CachyOS/linux-cachyos/$_config_commit/linux-cachyos/config"
        'px13.patch')
validpgpkeys=('E18447AC260021D31F3FF6C4C8A2A4774B8B63C4'
              'E8B9AA39F054E30E8290D492C3C4820857F654FE')
sha256sums=("${PX13_SOURCE_SHA256:-4e144ec0e94322a50a2fb8d68febef8dd3c940eee5ee2250e2e4f83bcfcf138d}"
            'SKIP'
            '32b3c2004bf8640a1a280f0ceeab7a434765eb4d246cb81911ecff112dde6f50'
            '5db57362b28dab3a138e8103df7f3fed65909f6a9cdac49f8e381b62661c2257')

export KBUILD_BUILD_HOST=cappx13
export KBUILD_BUILD_USER=$pkgbase
export KBUILD_BUILD_TIMESTAMP="$(date -Ru)"

prepare() {
    cd "$_srcname"
    # git apply from this nested work directory can silently skip paths
    # relative to the surrounding packaging repository.
    patch --dry-run --batch --forward --fuzz=0 -p1 < ../px13.patch
    patch --batch --forward --fuzz=0 -p1 < ../px13.patch
    grep -Fq 'SOC_ENUM("Channel Playback"' sound/soc/codecs/tas2783-sdw.c
    printf '%s\n' "-$pkgrel" > localversion.10-pkgrel
    printf '%s\n' "${pkgbase#linux}" > localversion.20-pkgname
    cp ../cachyos-7.3.config .config

    # Keep the distribution module set, BTF/sched_ext, and signed modules.
    # Non-LTO avoids the newer pahole requirement for merged Rust/C BTF.
    scripts/config -e CACHY -e SCHED_BORE -e PREEMPT -d PREEMPT_LAZY \
        -d HZ_300 -e HZ_1000 --set-val HZ 1000 \
        -d LTO_CLANG_THIN -e LTO_NONE \
        -d LOCALVERSION_AUTO --set-str LOCALVERSION '' \
        --set-str BUILD_SALT "$pkgbase"
    make LLVM=1 olddefconfig
    local setting
    for setting in CONFIG_EFI_STUB=y CONFIG_BTRFS_FS=y CONFIG_SCHED_CLASS_EXT=y \
        CONFIG_DEBUG_INFO_BTF=y CONFIG_SND_SOC_TAS2783_SDW=m \
        CONFIG_SND_SOC_RT721_SDCA_SDW=m CONFIG_SND_SOC_SOF_AMD_ACP70=m \
        CONFIG_SOUNDWIRE_AMD=m CONFIG_DRM_AMDGPU=m CONFIG_V4L2_LOOPBACK=m; do
        if ! grep -Fxq "$setting" .config; then
            error "Expected kernel configuration not retained: $setting"
            return 1
        fi
    done
    make LLVM=1 -s kernelrelease > version
    [[ $(<version) == "$pkgver-$pkgrel${pkgbase#linux}" ]]
}

build() {
    cd "$_srcname"
    make LLVM=1 -j"${PX13_JOBS:-$(nproc)}" all
}

package() {
    cd "$_srcname"
    local modulesdir="$pkgdir/usr/lib/modules/$(<version)"
    install -Dm644 "$(make LLVM=1 -s image_name)" "$modulesdir/vmlinuz"
    printf '%s\n' "$pkgbase" | install -Dm644 /dev/stdin "$modulesdir/pkgbase"
    ZSTD_CLEVEL=5 make LLVM=1 -j"${PX13_JOBS:-$(nproc)}" \
        INSTALL_MOD_PATH="$pkgdir/usr" INSTALL_MOD_STRIP=1 \
        DEPMOD=/usr/bin/true modules_install
    rm -f "$modulesdir/build"
}
