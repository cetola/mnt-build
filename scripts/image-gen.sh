#!/usr/bin/env bash
set -euo pipefail

# ============================================================================
# Configuration
# ============================================================================
readonly IMAGE_SIZE_GB=110
readonly BOOT_SIZE_MB=1024
readonly MAX_BOOTLOADER_MB=16
readonly PARTITION_WAIT_MAX_ATTEMPTS=20
readonly PARTITION_WAIT_INTERVAL=0.2

# i.MX8MP U-Boot (reform-imx8mp-uboot patch 0001) loads the DTB at
# fdt_addr_r. U-Boot may move the kernel up to the next 2 MiB boundary, so
# the kernel's runtime size must fit between there and the DTB.
readonly IMX8MP_KERNEL_ADDR=$((0x40480000))
readonly IMX8MP_FDT_ADDR=$((0x43000000))
readonly LOAD_ALIGN=$((0x200000))

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
WORK_DIR="$(pwd -P)/image-gen"
readonly WORK_DIR
readonly DOWNLOADS_DIR="$WORK_DIR/downloads"
readonly MOUNT_DIR="$WORK_DIR/mnt"
readonly BOOT_MNT="$MOUNT_DIR/boot"
readonly ROOT_MNT="$MOUNT_DIR/root"
readonly CHROOT_INSTALLER_TARGET="$ROOT_MNT/tmp/install_kernel.sh"
readonly KERNEL_VERSION_FILE="$ROOT_MNT/tmp/linux-mnt-reform-bin.version"

# Set from the machine conf (TARGET_ARCH) by set_target_arch. A host of
# another architecture needs qemu-user for the chroot.
TARGET_ARCH="aarch64"
NEEDS_QEMU=1
QEMU_STATIC=""
KERNEL_TARBALL=""
LOCAL_BOOTLOADER_ARTIFACT=""
CLEANUP_ONLY=false
CLEANUP_NEEDED=false
TEE_PID=""

TIMESTAMP=$(date +%Y%m%d-%H%M%S)
readonly TIMESTAMP
IMAGE=""
LOGFILE="$DOWNLOADS_DIR/image-gen-${TIMESTAMP}.log"

# shellcheck source=/dev/null
source "$SCRIPT_DIR/common.sh"

# Global state
DISTRO=""
SYSIMAGES=()
FINAL_IMAGES=()
LOOPDEV=""
BOOT_PART=""
ROOT_PART=""
SYSIMAGE=""
DTBPATH=""
KERNEL_DTB_STEM=""
IMAGE_PLATFORM=""
IMAGE_SOM=""
BOOTLOADER_SHA1=""
BOOTLOADER_PROJECT=""
BOOTLOADER_TAG=""
BOOTLOADER_OFFSET=0
FLASHBIN_OFFSET=0
SD_BOOT=false
BOOTLOADER_FILENAME=""
INSTALLED_KERNEL_VERSION=""
SELECTED_BOOTLOADER=""
BAREBOX_PROJECT=""
BAREBOX_TAG=""
K1_BAREBOX=false

# ============================================================================
# Utility Functions
# ============================================================================

log() {
  common_log "$@"
}

log_error() {
  common_error "$@"
}

log_warn() {
  common_warn "$@"
}

log_section() {
  common_section "$@"
}

die() {
  log_error "$@"
  exit 1
}

usage() {
  cat <<'EOF'
Usage:
  image-gen.sh --sysimage <name>... [--bootloader <choice>] [--distro <name>]
  image-gen.sh --cleanup

Options:
  --sysimage <name>         Target platform sysimage. Repeat it to build one
                            image per board from a single base install
                            (aarch64 only). Supported values:
                            - pocket-reform-system-a311d
                            - reform-system-a311d
                            - reform-next-system-rk3588
                            - pocket-reform-system-rk3588
                            - reform-system-rk3588
                            - pocket-reform-system-imx8mp
                            - reform-system-imx8mp
                            - pocket-reform-system-rk3588s
                            - pocket-reform-system-spacemitk1
  --bootloader <choice>     Bootloader to use. One of:
                              uboot-prebuilt  fetch MNT's prebuilt U-Boot
                              uboot-source    build U-Boot from source
                              uboot-mainline  build upstream U-Boot with our patches
                                              (pocket-reform-system-spacemitk1 only)
                              barebox-source  build barebox from source
                            Default is uboot-prebuilt, except for sysimages without
                            U-Boot support (pocket-reform-system-rk3588s), which
                            default to barebox-source and refuse the uboot options.
                            barebox-source is only available for RK3588/S and K1 sysimages
                            (reform-next-system-rk3588, pocket-reform-system-rk3588,
                            pocket-reform-system-rk3588s,
                            pocket-reform-system-spacemitk1).
  --distro <name>           Root filesystem distro. One of the directories under
                            scripts/distros/ (default: arch, or archriscv for
                            riscv64 sysimages).
  --kernel-tarball <path>   Kernel tarball from "mnt-build build" to install.
                            Required by alpine, tumbleweed and void. arch and
                            archriscv install the kernel from the AUR without
                            it, and from the tarball with it.
  --bootloader-artifact <path>
                            Use this bootloader file (e.g. from "mnt-build uboot"
                            in the build container) instead of building or
                            downloading one. Only with a single --sysimage.
  --cleanup                 Clean up after a build that was cancelled or failed,
                            then exit: unmount the image, detach its loop
                            devices, delete unfinished images and temporary
                            files, and give the files in image-gen/ back to you.
                            Finished images, downloads and logs are kept.
  -h, --help                Show this help.
EOF
}

set_target_arch() {
  TARGET_ARCH="${TARGET_ARCH:-aarch64}"
  QEMU_STATIC="/usr/bin/qemu-${TARGET_ARCH}-static"
  NEEDS_QEMU=1
  if [[ "$(uname -m)" == "$TARGET_ARCH" ]]; then
    NEEDS_QEMU=0
  fi
  if [[ -z "$DISTRO" ]]; then
    case "$TARGET_ARCH" in
      riscv64) DISTRO="archriscv" ;;
      *)       DISTRO="arch" ;;
    esac
  fi
  log "Target arch: $TARGET_ARCH (qemu chroot: $([[ $NEEDS_QEMU -eq 1 ]] && echo yes || echo no)), distro: $DISTRO"
}

load_distro() {
  local distro_file="$SCRIPT_DIR/distros/$DISTRO/distro.sh"

  if [[ ! -f "$distro_file" ]]; then
    die "Unknown distro: $DISTRO (no $distro_file)"
  fi

  # shellcheck source=/dev/null
  source "$distro_file"
  IMAGE="$DOWNLOADS_DIR/${DISTRO_IMAGE_PREFIX}-base.img"

  if [[ -n "${DISTRO_ARCH:-}" && "$DISTRO_ARCH" != "$TARGET_ARCH" ]]; then
    die "Distro $DISTRO is $DISTRO_ARCH, but $SYSIMAGE needs $TARGET_ARCH"
  fi
  if [[ "${DISTRO_NEEDS_KERNEL_TARBALL:-false}" == "true" ]]; then
    [[ -n "$KERNEL_TARBALL" ]] || die "Distro $DISTRO installs the kernel from a tarball: pass --kernel-tarball"
    [[ -f "$KERNEL_TARBALL" ]] || die "Kernel tarball not found: $KERNEL_TARBALL"
  elif [[ -n "$KERNEL_TARBALL" ]]; then
    [[ -f "$KERNEL_TARBALL" ]] || die "Kernel tarball not found: $KERNEL_TARBALL"
  fi
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --sysimage)
        [[ $# -lt 2 ]] && die "--sysimage requires an argument"
        [[ " ${SYSIMAGES[*]} " != *" $2 "* ]] || die "--sysimage $2 given twice"
        SYSIMAGES+=("$2")
        shift 2
        ;;
      --bootloader)
        [[ $# -lt 2 ]] && die "--bootloader requires an argument"
        case "$2" in
          uboot-prebuilt|uboot-source|uboot-mainline|barebox-source) SELECTED_BOOTLOADER="$2" ;;
          *) die "--bootloader must be one of: uboot-prebuilt, uboot-source, uboot-mainline, barebox-source (got: $2)" ;;
        esac
        shift 2
        ;;
      --distro)
        [[ $# -lt 2 ]] && die "--distro requires an argument"
        DISTRO="$2"
        shift 2
        ;;
      --kernel-tarball)
        [[ $# -lt 2 ]] && die "--kernel-tarball requires an argument"
        KERNEL_TARBALL="$(realpath "$2")"
        shift 2
        ;;
      --bootloader-artifact)
        [[ $# -lt 2 ]] && die "--bootloader-artifact requires an argument"
        LOCAL_BOOTLOADER_ARTIFACT="$(realpath "$2")"
        shift 2
        ;;
      --cleanup)
        CLEANUP_ONLY=true
        shift
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        die "Unknown argument: $1"
        ;;
    esac
  done

  if [[ "$CLEANUP_ONLY" == true ]]; then
    (( ${#SYSIMAGES[@]} == 0 )) || die "--cleanup does not build anything, so it takes no --sysimage"
    return 0
  fi
  if (( ${#SYSIMAGES[@]} == 0 )); then
    usage
    die "--sysimage is required"
  fi
  if (( ${#SYSIMAGES[@]} > 1 )) && [[ -n "$LOCAL_BOOTLOADER_ARTIFACT" ]]; then
    die "--bootloader-artifact only works with a single --sysimage"
  fi
}

apply_barebox_bootloader() {
  if [[ -z "${BAREBOX_PROJECT:-}" ]]; then
    die "--bootloader barebox-source: this sysimage does not support barebox (BAREBOX_PROJECT is unset)"
  fi
  # The K1 keeps SPL and OpenSBI from the prebuilt flash.bin. barebox only
  # replaces U-Boot proper in it, once it has been fetched.
  if [[ "$SYSIMAGE" == pocket-reform-system-spacemitk1 ]]; then
    log "Replacing U-Boot proper with barebox: tag=${BAREBOX_TAG}"
    BOOTLOADER_SOURCE_MODE="prebuilt"
    K1_BAREBOX=true
    return 0
  fi
  log "Switching to barebox bootloader: project=${BAREBOX_PROJECT} tag=${BAREBOX_TAG}"
  BOOTLOADER_PROJECT="${BAREBOX_PROJECT}"
  BOOTLOADER_TAG="${BAREBOX_TAG}"
  BOOTLOADER_FILENAME="${BAREBOX_ARTIFACT}"
  UBOOT_ARTIFACT_GLOB=""
  BOOTLOADER_SOURCE_MODE="source"
  FSBL_PATCHES_SUBDIR="barebox"
  BOOTLOADER_BUILD_SCRIPT="barebox-build.sh"
  BOOTLOADER_SHA1=""
}

apply_bootloader_choice() {
  if [[ -z "${SELECTED_BOOTLOADER}" ]]; then
    SELECTED_BOOTLOADER="$(default_bootloader_for "$SYSIMAGE")"
  elif [[ "${SELECTED_BOOTLOADER}" == uboot-* ]] && is_barebox_only_sysimage "$SYSIMAGE"; then
    die "--bootloader ${SELECTED_BOOTLOADER}: $SYSIMAGE has no U-Boot support, use barebox-source"
  fi

  case "${SELECTED_BOOTLOADER}" in
    barebox-source)
      apply_barebox_bootloader
      ;;
    uboot-source)
      log "Building U-Boot from source"
      BOOTLOADER_SOURCE_MODE="source"
      ;;
    uboot-mainline)
      log "Building mainline U-Boot from source"
      apply_mainline_uboot
      ;;
    uboot-prebuilt)
      BOOTLOADER_SOURCE_MODE="prebuilt"
      ;;
    *)
      die "Internal error: unknown SELECTED_BOOTLOADER='${SELECTED_BOOTLOADER}'"
      ;;
  esac
}

source "$SCRIPT_DIR/sysimage-config.sh"
source "$SCRIPT_DIR/build-fsbl.sh"

# ============================================================================
# Validation Functions
# ============================================================================

check_root() {
  if [[ $EUID -ne 0 ]]; then
    die "This script must be run as root."
  fi
}

check_required_tools() {
  local missing_tools=()
  local tool_map=(
    "truncate:coreutils"
    "parted:parted"
    "losetup:util-linux"
    "mkfs.ext4:e2fsprogs"
    "make:make"
    "git:git"
    "curl:curl"
    "tar:tar"
    "chroot:coreutils"
    "cpio:cpio"
    "zstd:zstd"
  )

  log "Checking for required tools..."
  
  for entry in "${tool_map[@]}"; do
    IFS=':' read -r cmd pkg <<< "$entry"
    if ! command -v "$cmd" >/dev/null 2>&1; then
      missing_tools+=("$pkg")
    fi
  done

  if [[ ${#missing_tools[@]} -gt 0 ]]; then
    log_error "Missing required tools/packages:"
    for tool in "${missing_tools[@]}"; do
      echo "  - $tool"
    done
    echo
    echo "Install them with:"
    echo "  sudo pacman -S ${missing_tools[*]}"
    exit 1
  fi

  log "All required tools found."
}

# A host of another architecture needs qemu-user-static for the chroot
check_qemu() {
  if (( NEEDS_QEMU )) && [[ ! -f "$QEMU_STATIC" ]]; then
    die "Missing $QEMU_STATIC. Install qemu-user-static and qemu-user-static-binfmt."
  fi
}

# ============================================================================
# Cleanup Functions
# ============================================================================

list_mounts() {
  findmnt -lno TARGET | awk -v dir="$MOUNT_DIR/" 'index($0, dir) == 1'
}

unmount_all() {
  local attempt target targets

  for attempt in 1 2 3 4 5; do
    targets="$(list_mounts | tac)"
    [[ -n "$targets" ]] || return 0
    (( attempt == 1 )) || sleep 1

    # Without this, unmounting /dev/pts here could unmount it on the host too.
    mount --make-rprivate "$ROOT_MNT/dev" 2>/dev/null || true
    while read -r target; do
      umount "$target" 2>/dev/null || true
    done <<<"$targets"
    sync
  done
  umount -l "$ROOT_MNT/dev" 2>/dev/null && umount "$ROOT_MNT" 2>/dev/null
  [[ -z "$(list_mounts)" ]]
}

detach_loop_device() {
  if [[ -n "$LOOPDEV" ]]; then
    losetup -d "$LOOPDEV" 2>/dev/null || true
    # The EXIT trap runs this again. By then another user may hold the device.
    LOOPDEV=""
  fi
}

finish_image() {
  local part info

  log "Unmounting the image..."
  unmount_all || die "Could not unmount the image from $MOUNT_DIR"

  # umount can succeed while a process in another mount namespace still holds
  # the filesystem.
  for part in "$BOOT_PART" "$ROOT_PART"; do
    info="$(dumpe2fs -h "$part" 2>/dev/null)" || die "Could not read the filesystem on $part"
    if grep -qE '^Filesystem features:.*(needs_recovery|orphan_present)' <<<"$info"; then
      die "The filesystem on $part was not unmounted cleanly"
    fi
  done

  detach_loop_device
}

release_image() {
  log "Cleaning up mounts..."
  if ! unmount_all; then
    log_error "Still mounted. Do not delete $WORK_DIR, the host's /dev may be mounted in it:"
    list_mounts >&2
    log_error "Close whatever uses these, then run: sudo $0 --cleanup"
    return 1
  fi
  detach_loop_device
}

prepare_exit() {
  set +e
  trap '' INT TERM HUP PIPE
  if [[ -n "$TEE_PID" ]] && ! kill -0 "$TEE_PID" 2>/dev/null; then
    exec >&7 2>&1
  fi
}

cleanup() {
  [[ "$CLEANUP_NEEDED" == true ]] || return 0
  prepare_exit
  release_image
  give_files_to_user
}
trap cleanup EXIT

# ============================================================================
# Image Creation Functions
# ============================================================================

create_disk_image() {
  log "Creating sparse disk image..."
  rm -f "$IMAGE"
  truncate -s "${IMAGE_SIZE_GB}G" "$IMAGE"
}

partition_image() {
  log "Partitioning image..."
  local boot_end_mb=$((MAX_BOOTLOADER_MB + BOOT_SIZE_MB))
  parted --script "$IMAGE" \
    mklabel msdos \
    mkpart primary ext4 "${MAX_BOOTLOADER_MB}"MiB "${boot_end_mb}"MiB \
    mkpart primary ext4 "${boot_end_mb}"MiB 100%
}

setup_loop_device() {
  log "Setting up loop device..."
  
  LOOPDEV="$(losetup --find --show --partscan "${IMAGE}")"
  log "Using loop device: ${LOOPDEV}"

  udevadm settle || true
  sleep 1

  partprobe "${LOOPDEV}" || true
  udevadm settle || true
  sleep 1

  # Wait until partition nodes exist (handles slow runners)
  local attempt=0
  while [[ $attempt -lt $PARTITION_WAIT_MAX_ATTEMPTS ]]; do
    if [[ -b "${LOOPDEV}p1" && -b "${LOOPDEV}p2" ]]; then
      break
    fi
    sleep $PARTITION_WAIT_INTERVAL
    udevadm settle || true
    attempt=$((attempt + 1))
  done

  if [[ ! -b "${LOOPDEV}p1" || ! -b "${LOOPDEV}p2" ]]; then
    log_error "Partition nodes not created for ${LOOPDEV}"
    ls -l "${LOOPDEV}"* || true
    ls -l /dev/loop* || true
    cat /proc/partitions | grep -E 'loop|mapper' || true
    exit 1
  fi

  BOOT_PART="${LOOPDEV}p1"
  ROOT_PART="${LOOPDEV}p2"
  
  log "Partitions ready: boot=$BOOT_PART, root=$ROOT_PART"
}

format_partitions() {
  log "Formatting partitions..."
  mkfs.ext4 -F -L BOOT "$BOOT_PART"
  mkfs.ext4 -F -L ROOT "$ROOT_PART"
}

mount_partitions() {
  log "Mounting partitions..."
  mount "$BOOT_PART" "$BOOT_MNT"
  mount "$ROOT_PART" "$ROOT_MNT"
  mount --make-private "$ROOT_MNT"
}

# ============================================================================
# Download Functions
# ============================================================================

download_if_missing() {
  local url="$1"
  local output="$2"
  
  if [[ -f "$output" ]]; then
    log "Using cached $output"
  else
    log "Downloading $output..."
    curl -L -o "$output" "$url"
  fi
}

download_dependencies() {
  log "Downloading dependencies..."
  cd "$DOWNLOADS_DIR"
  local sha256="${DISTRO_ROOTFS_SHA256:-}"

  if [[ -n "${DISTRO_ROOTFS_SHA256_URL:-}" ]]; then
    sha256="$(curl -fsSL "$DISTRO_ROOTFS_SHA256_URL" | awk '{ print $1; exit }')" || sha256=""
    [[ "$sha256" =~ ^[0-9a-f]{64}$ ]] || die "No SHA-256 at $DISTRO_ROOTFS_SHA256_URL"
    # A rolling release replaces the file under the same name.
    if [[ -f "$DISTRO_ROOTFS_FILE" ]] && ! echo "$sha256  $DISTRO_ROOTFS_FILE" | sha256sum --check --status -; then
      log "Cached $DISTRO_ROOTFS_FILE is out of date."
      rm -f "$DISTRO_ROOTFS_FILE"
    fi
  fi

  download_if_missing "$DISTRO_ROOTFS_URL" "$DISTRO_ROOTFS_FILE"
  if [[ -n "$sha256" ]]; then
    log "Verifying $DISTRO_ROOTFS_FILE..."
    echo "$sha256  $DISTRO_ROOTFS_FILE" | sha256sum --check --quiet - \
      || die "$DISTRO_ROOTFS_FILE does not match the expected SHA-256. Delete it to download again."
  fi
}

preflight_bootloader_artifact() {
  log_section "Preflight: resolving bootloader artifact"
  if [[ -n "$LOCAL_BOOTLOADER_ARTIFACT" ]]; then
    [[ -f "$LOCAL_BOOTLOADER_ARTIFACT" ]] || die "Bootloader artifact not found: $LOCAL_BOOTLOADER_ARTIFACT"
    BOOTLOADER_ARTIFACT_PATH="$LOCAL_BOOTLOADER_ARTIFACT"
    # A local build has no pinned checksum to verify.
    BOOTLOADER_SOURCE_MODE="source"
    log "Using local bootloader artifact: $BOOTLOADER_ARTIFACT_PATH ($(sha256sum "$BOOTLOADER_ARTIFACT_PATH" | awk '{print $1}'))"
    return 0
  fi
  log "BOOTLOADER_SOURCE_MODE=${BOOTLOADER_SOURCE_MODE:-prebuilt}"
  get_fsbl_artifact

  if [[ -z "${BOOTLOADER_ARTIFACT_PATH:-}" || ! -f "${BOOTLOADER_ARTIFACT_PATH}" ]]; then
    die "Bootloader preflight failed: artifact path is missing or file does not exist."
  fi

  log "Bootloader preflight succeeded: BOOTLOADER_ARTIFACT_PATH=${BOOTLOADER_ARTIFACT_PATH}"
}

verify_bootloader_checksum() {
  if [[ "${BOOTLOADER_SOURCE_MODE:-prebuilt}" == "source" ]]; then
    log "Skipping static checksum verification for source-built bootloader artifact."
    return 0
  fi

  log "Verifying bootloader checksum..."
  local bootloader_path="${BOOTLOADER_ARTIFACT_PATH:-$DOWNLOADS_DIR/$BOOTLOADER_FILENAME}"
  local actual_sha1
  actual_sha1="$(sha1sum "$bootloader_path" | awk '{print $1}')"
  if [[ "$actual_sha1" != "$BOOTLOADER_SHA1" ]]; then
    die "Bootloader checksum mismatch for $BOOTLOADER_FILENAME (expected $BOOTLOADER_SHA1, got $actual_sha1)"
  fi
}

install_bootloader_to_image() {
  if [[ "$SD_BOOT" != "true" ]]; then
    log "Skipping bootloader raw write for $SYSIMAGE (SD_BOOT=false)."
    return
  fi

  local bootloader_path="${BOOTLOADER_ARTIFACT_PATH:-$DOWNLOADS_DIR/$BOOTLOADER_FILENAME}"
  local bootloader_size
  local first_partition_start=""
  local required_space

  bootloader_size="$(stat -c%s "$bootloader_path")"
  required_space=$((BOOTLOADER_OFFSET - FLASHBIN_OFFSET + bootloader_size))

  first_partition_start="$(parted --script --machine "$IMAGE" unit B print \
    | awk -F: '$1 ~ /^[0-9]+$/ { gsub(/B/, "", $2); print $2; exit }')"
  if [[ -z "$first_partition_start" ]]; then
    die "Unable to determine first partition start from partition table."
  fi

  if (( required_space > first_partition_start )); then
    die "Bootloader would overlap first partition (needs ${required_space} bytes, first partition starts at ${first_partition_start})."
  fi

  if (( BOOTLOADER_OFFSET % 512 != 0 || FLASHBIN_OFFSET % 512 != 0 )); then
    die "BOOTLOADER_OFFSET and FLASHBIN_OFFSET must be multiples of 512."
  fi

  if (( BOOTLOADER_OFFSET == 0 && FLASHBIN_OFFSET == 0 )); then
    # Bytes 440-511 hold the partition table, so write around them.
    if ! cmp --quiet --ignore-initial=440:0 --bytes=72 "$bootloader_path" /dev/zero; then
      die "Bootloader has data in bytes 440-511 and would overwrite the partition table."
    fi
    log "Writing bootloader to image around the partition table..."
    dd if="$bootloader_path" of="$IMAGE" conv=notrunc bs=1 count=440
    dd if="$bootloader_path" of="$IMAGE" conv=notrunc bs=512 skip=1 seek=1
  elif (( BOOTLOADER_OFFSET < 512 )); then
    die "Refusing to write bootloader into first 512 bytes (BOOTLOADER_OFFSET=$BOOTLOADER_OFFSET)."
  else
    log "Writing bootloader to image (offset=$BOOTLOADER_OFFSET, skip=$FLASHBIN_OFFSET)..."
    dd if="$bootloader_path" of="$IMAGE" conv=notrunc bs=512 \
      seek="$((BOOTLOADER_OFFSET / 512))" skip="$((FLASHBIN_OFFSET / 512))"
  fi
}

install_bootloader_to_boot_partition() {
  local bootloader_path="${BOOTLOADER_ARTIFACT_PATH:-$DOWNLOADS_DIR/$BOOTLOADER_FILENAME}"
  local boot_partition_bootloader="$BOOT_MNT/flash.bin"

  log "Copying bootloader artifact into boot filesystem: $boot_partition_bootloader"
  install -m 0644 "$bootloader_path" "$boot_partition_bootloader"
}

# ============================================================================
# Filesystem Setup Functions
# ============================================================================

extract_rootfs() {
  log "Extracting $DISTRO_LABEL root filesystem..."
  tar -xpf "$DOWNLOADS_DIR/$DISTRO_ROOTFS_FILE" \
    ${DISTRO_TAR_ARGS[@]+"${DISTRO_TAR_ARGS[@]}"} -C "$ROOT_MNT"
}

create_fstab() {
  log "Creating /etc/fstab..."
  cat > "$ROOT_MNT/etc/fstab" << 'EOF'
# <source> <mountpoint> <fstype> <options> <dump> <pass>
LABEL=ROOT / ext4 defaults 0 1
LABEL=BOOT /boot ext4 defaults 0 2
EOF
}

setup_chroot_environment() {
  log "Preparing chroot environment..."
  
  if (( NEEDS_QEMU )); then
    log "Setting up qemu-user-static for cross-architecture chroot..."
    cp "$QEMU_STATIC" "$ROOT_MNT/usr/bin/"
  fi

  log "Mounting /boot inside root filesystem..."
  mkdir -p "$ROOT_MNT/boot"
  mount "$BOOT_PART" "$ROOT_MNT/boot"
  
  mkdir -p "$ROOT_MNT/boot/extlinux"
  mount_virtual_filesystems
  configure_dns
}

mount_virtual_filesystems() {
  log "Mounting virtual filesystems..."
  mount -t proc /proc "$ROOT_MNT/proc"
  mount -t sysfs /sys "$ROOT_MNT/sys"
  mount --rbind /dev "$ROOT_MNT/dev"
  mount --make-rslave "$ROOT_MNT/dev"
  mount -t tmpfs -o mode=0755,nosuid,nodev tmpfs "$ROOT_MNT/run"
}

configure_dns() {
  log "Configuring DNS for chroot..."
  # The rootfs ships an absolute symlink. Writing through it would overwrite the host's file.
  rm -f "$ROOT_MNT/etc/resolv.conf"
  cat > "$ROOT_MNT/etc/resolv.conf" << EOF
nameserver 8.8.8.8
nameserver 8.8.4.4
nameserver 1.1.1.1
EOF
}

configure_extlinux() {
  log "Installing extlinux.conf from kernel package example..."
  local extlinux_example
  local extlinux_conf="$BOOT_MNT/extlinux/extlinux.conf"

  extlinux_example="$(distro_find_extlinux_example)"
  if [[ -z "$extlinux_example" ]]; then
    die "Unable to find extlinux.conf.example in installed package, staged chroot copy, or workspace fallback"
  fi

  mkdir -p "$BOOT_MNT/extlinux"
  cp "$extlinux_example" "$extlinux_conf"

  if ! grep -q 'root=LABEL=ROOT' "$extlinux_conf"; then
    die "extlinux.conf.example does not use root=LABEL=ROOT. Update the kernel package."
  fi
}

create_chroot_script() {
  log "Creating chroot installation script..."
  install -m 0755 "$DISTRO_CHROOT_INSTALLER" "$CHROOT_INSTALLER_TARGET"
}

# The PID namespace kills leftovers such as gpg-agent, which would keep the root
# filesystem in use.
in_chroot() {
  unshare -m --pid --fork --kill-child --mount-proc="$ROOT_MNT/proc" \
    chroot "$ROOT_MNT" "$@"
}

run_chroot_installation() {
  log_section "Entering chroot to install kernel..."
  in_chroot /tmp/install_kernel.sh
}

resolve_installed_kernel_version() {
  log "Resolving installed kernel release from installed module metadata..."

  if [[ ! -f "$KERNEL_VERSION_FILE" ]]; then
    die "Installed kernel version file not found: $KERNEL_VERSION_FILE"
  fi

  INSTALLED_KERNEL_VERSION="$(<"$KERNEL_VERSION_FILE")"

  if [[ -z "$INSTALLED_KERNEL_VERSION" ]]; then
    die "Installed kernel version is empty"
  fi

  log "Resolved installed kernel version: $INSTALLED_KERNEL_VERSION"
}

check_kernel_fits_load_window() {
  local image="$BOOT_MNT/Image"
  local file_size image_size load_base limit

  if [[ "$SYSIMAGE" != *-imx8mp ]]; then
    return 0
  fi

  if [[ ! -f "$image" ]]; then
    log_warn "No $image found. Skipping kernel load window check."
    return 0
  fi

  # arm64 Image header: image_size is the little-endian u64 at offset 16.
  # It includes BSS, so it is larger than the file.
  file_size=$(stat -c %s "$image")
  image_size=$(od -An -tu8 -j16 -N8 "$image" | tr -d ' ')
  load_base=$(( (IMX8MP_KERNEL_ADDR + LOAD_ALIGN - 1) / LOAD_ALIGN * LOAD_ALIGN ))
  limit=$(( IMX8MP_FDT_ADDR - load_base ))

  log "Kernel Image: file ${file_size} bytes, runtime ${image_size} bytes, limit ${limit} bytes"

  if (( image_size <= limit )); then
    log "Kernel fits below the DTB load address with $(( (limit - image_size) / 1024 )) KiB to spare."
    return 0
  fi

  log_error "Kernel Image is too large for the i.MX8MP U-Boot load layout."
  log_error "Runtime size ${image_size} bytes exceeds ${limit} bytes by $(( image_size - limit )) bytes."
  log_error "U-Boot would overwrite the DTB at fdt_addr_r (0x$(printf '%x' "$IMX8MP_FDT_ADDR")) and the board would not boot."
  log_error "Shrink the kernel (build more drivers as modules) or raise fdt_addr_r in U-Boot."
  if [[ "${ALLOW_OVERSIZE_KERNEL:-0}" == "1" ]]; then
    log_warn "ALLOW_OVERSIZE_KERNEL=1 is set. Continuing anyway."
    return 0
  fi
  die "Refusing to produce an image that will not boot. Set ALLOW_OVERSIZE_KERNEL=1 to override."
}

configure_boot_dtb_symlink() {
  log "Configuring boot DTB symlink for $SYSIMAGE..."
  local dtb_dir="$BOOT_MNT/dtbs"
  local expected_dtb=""
  local target_link=""

  if [[ -z "${KERNEL_DTB_STEM:-}" ]]; then
    log_warn "No kernel DTB mapping defined for $SYSIMAGE. Skipping DTB symlink setup."
    return 0
  fi

  expected_dtb="${KERNEL_DTB_STEM}-${INSTALLED_KERNEL_VERSION}.dtb"
  if [[ ! -f "$dtb_dir/$expected_dtb" ]]; then
    [[ -z "$KERNEL_TARBALL" ]] || die "Kernel tarball has no $expected_dtb"
    log_warn "Expected DTB not found: $dtb_dir/$expected_dtb"
    log_warn "Skipping DTB symlink setup; image generation will continue."
    log_warn "User may need to manually copy/link the correct DTB."
    ls -lah "$dtb_dir" || true
    return 0
  fi

  target_link="$BOOT_MNT/mnt-reform-${INSTALLED_KERNEL_VERSION}.dtb"
  ln -sfn "dtbs/${expected_dtb}" "$target_link"
  ln -sfn "mnt-reform-${INSTALLED_KERNEL_VERSION}.dtb" "$BOOT_MNT/mnt-reform.dtb"
  log "DTB symlinks updated:"
  log "  mnt-reform-${INSTALLED_KERNEL_VERSION}.dtb -> dtbs/${expected_dtb}"
  log "  mnt-reform.dtb -> mnt-reform-${INSTALLED_KERNEL_VERSION}.dtb"
}

extlinux_files() {
  awk '
    { key = tolower($1) }
    key == "default" { wanted = $2 }
    key == "label" { label = $2; if (first == "") first = label }
    label != "" && key ~ /^(linux|kernel|initrd|fdt|devicetree|fdtdir|devicetreedir)$/ {
      n++; owner[n] = label; keys[n] = key; path[n] = $2
    }
    END {
      if (wanted == "") wanted = first
      for (i = 1; i <= n; i++)
        print (owner[i] == wanted ? "default" : "other"), keys[i], path[i]
    }' "$1"
}

# The AUR package's rescue entry names files that a new image does not have.
check_boot_files() {
  local conf="$BOOT_MNT/extlinux/extlinux.conf"
  local entry key path file has_kernel=false missing=()

  log "Checking the files that extlinux.conf names..."
  while read -r entry key path; do
    if [[ "$path" == /* ]]; then file="$BOOT_MNT$path"; else file="$BOOT_MNT/extlinux/$path"; fi
    if [[ "$entry" == default && "$key" =~ ^(linux|kernel)$ ]]; then has_kernel=true; fi
    if [[ -n "$path" && -s "$file" ]]; then continue; fi
    if [[ "$entry" == default ]]; then
      missing+=("$key ${path:-(empty)}")
    else
      log_warn "extlinux.conf names $path in another entry, but it does not exist"
    fi
  done < <(extlinux_files "$conf")

  [[ "$has_kernel" == true ]] || die "The default entry in extlinux.conf names no kernel"
  (( ${#missing[@]} == 0 )) || die "Missing from the boot partition: $(printf '%s; ' "${missing[@]}")"
}

cleanup_chroot_environment() {
  log "Cleaning up chroot environment..."
  rm -f "$CHROOT_INSTALLER_TARGET"
  rm -f "$KERNEL_VERSION_FILE"
  if (( NEEDS_QEMU )); then
    rm -f "$ROOT_MNT/usr/bin/$(basename "$QEMU_STATIC")"
  fi
}

reclaim_filesystem_free_space() {
  log "Reclaiming free space for better image compression..."
  local zero_fill_max_mb="${ZERO_FILL_MAX_MB:-2048}"

  if ! [[ "$zero_fill_max_mb" =~ ^[0-9]+$ ]]; then
    log_warn "Invalid ZERO_FILL_MAX_MB='$zero_fill_max_mb', using 2048."
    zero_fill_max_mb=2048
  fi

  fstrim -v "$ROOT_MNT" || true
  fstrim -v "$BOOT_MNT" || true

  # Write a bounded amount of zeros so we do not exhaust runner backing storage.
  if (( zero_fill_max_mb > 0 )); then
    log "Zero-filling up to ${zero_fill_max_mb} MiB on root filesystem..."
    dd if=/dev/zero of="$ROOT_MNT/.zero-fill" bs=1M count="$zero_fill_max_mb" status=none || true
    sync || true
    rm -f "$ROOT_MNT/.zero-fill" || true
  else
    log "ZERO_FILL_MAX_MB=0; skipping root zero-fill."
  fi

  log "Zero-filling up to 128 MiB on boot filesystem..."
  dd if=/dev/zero of="$BOOT_MNT/.zero-fill" bs=1M count=128 status=none || true
  sync || true
  rm -f "$BOOT_MNT/.zero-fill" || true

  fstrim -v "$ROOT_MNT" || true
  fstrim -v "$BOOT_MNT" || true
}

# ============================================================================
# Post-Processing Functions
# ============================================================================

get_target_ownership() {
  if [[ -n "${SUDO_UID:-}" && -n "${SUDO_GID:-}" ]]; then
    TARGET_UID="$SUDO_UID"
    TARGET_GID="$SUDO_GID"
    log "Detected sudo user: UID=$TARGET_UID, GID=$TARGET_GID"
  else
    TARGET_UID=1000
    TARGET_GID=1000
    log "Could not detect sudo user, using UID=$TARGET_UID, GID=$TARGET_GID"
  fi
}

give_files_to_user() {
  log "Fixing ownership of output files..."
  get_target_ownership

  # Skip the mount points. A mount left there may lead back to the host.
  find "$WORK_DIR" -path "$MOUNT_DIR" -prune -o \
    -exec chown -h "$TARGET_UID:$TARGET_GID" {} +
}

fix_file_ownership() {
  give_files_to_user
  chmod 644 "${FINAL_IMAGES[@]}"
  chmod 644 "$LOGFILE"
}

final_image_path() {
  local image_prefix="${DISTRO_IMAGE_PREFIX}-sys-mnt-image"

  if [[ -n "${IMAGE_PLATFORM:-}" && -n "${IMAGE_SOM:-}" ]]; then
    image_prefix="${DISTRO_IMAGE_PREFIX}-sys-mnt-${IMAGE_PLATFORM}-${IMAGE_SOM}"
  fi

  printf '%s\n' "$DOWNLOADS_DIR/${image_prefix}-${INSTALLED_KERNEL_VERSION}.img"
}

rename_logfile_for_kernel_version() {
  local final_logfile="$DOWNLOADS_DIR/image-gen-${INSTALLED_KERNEL_VERSION}-${TIMESTAMP}.log"

  mv "$LOGFILE" "$final_logfile"
  LOGFILE="$final_logfile"
}

generate_bmap() {
  log "Generating bmap file for sparse image writing..."
  if command -v bmaptool >/dev/null 2>&1; then
    bmaptool create -o "${IMAGE}.bmap" "${IMAGE}"
    get_target_ownership
    chown "$TARGET_UID:$TARGET_GID" "${IMAGE}.bmap"
    chmod 644 "${IMAGE}.bmap"
    log "Bmap file created: ${IMAGE}.bmap"
  else
    log "Warning: bmaptool not found. Install 'bmap-tools' for faster SD card writing."
  fi
}

print_summary() {
  local image

  log_section "Disk images successfully created"
  for image in "${FINAL_IMAGES[@]}"; do
    echo "  $image"
    if command -v bmaptool >/dev/null 2>&1; then
      echo "  $image.bmap"
    fi
  done
  echo
  echo "Log file saved to: $LOGFILE"
  echo "Target sysimages: ${SYSIMAGES[*]}"
  echo
  echo "Contents:"
  echo "  - Boot partition with kernel, DTB, and initramfs"
  echo "  - Root filesystem with $DISTRO_LABEL and kernel modules"
  echo "  - $DISTRO_SUMMARY_NOTE"
  echo
  echo "To write to SD card:"
  if command -v bmaptool >/dev/null 2>&1; then
    echo "  (Fast) sudo bmaptool copy <image> /dev/sdX"
    echo "  (Slow) sudo dd if=<image> of=/dev/sdX bs=4M status=progress conv=fsync"
  else
    echo "  sudo dd if=<image> of=/dev/sdX bs=4M status=progress conv=fsync"
    echo
    echo "  For faster writing, install bmap-tools:"
    echo "  sudo pacman -S bmap-tools"
  fi
}

# ============================================================================
# Stages
# ============================================================================

board_state_file() {
  printf '%s\n' "$WORK_DIR/boards/$1.env"
}

# Resolve a board's config and bootloader, and save what the later stages need.
# Runs in a subshell so that one board's settings cannot leak into another's.
prepare_board() {
  (
    SYSIMAGE="$1"
    log_section "Preparing $SYSIMAGE"
    configure_sysimage
    TARGET_ARCH="${TARGET_ARCH:-aarch64}"
    apply_bootloader_choice
    preflight_bootloader_artifact
    verify_bootloader_checksum

    local var
    for var in SYSIMAGE TARGET_ARCH BOOTARGS KERNEL_DTB_STEM IMAGE_PLATFORM IMAGE_SOM \
      SD_BOOT BOOTLOADER_OFFSET FLASHBIN_OFFSET BOOTLOADER_ARTIFACT_PATH; do
      printf '%s=%q\n' "$var" "${!var:-}"
    done > "$(board_state_file "$SYSIMAGE")"
  )
}

# Everything that is the same for all boards of one architecture and distro.
build_base_image() {
  log_section "Building the base image"
  create_disk_image
  partition_image
  setup_loop_device
  format_partitions
  mount_partitions

  download_dependencies
  extract_rootfs
  distro_prepare_rootfs

  create_fstab
  setup_chroot_environment

  if declare -F distro_remove_stock_kernel >/dev/null; then
    distro_remove_stock_kernel
  fi
  if declare -F distro_install_kernel_files >/dev/null; then
    distro_install_kernel_files
  fi

  create_chroot_script
  run_chroot_installation
  resolve_installed_kernel_version
  configure_extlinux
  cleanup_chroot_environment

  reclaim_filesystem_free_space
  finish_image
}

# Turn the base image into one board's image. The last board takes the base
# image itself instead of a copy.
build_board_image() {
  local sysimage="$1"
  local is_last="$2"
  local final_image

  final_image="$(
    # shellcheck source=/dev/null
    source "$(board_state_file "$sysimage")"
    final_image_path
  )"

  (
    trap 'prepare_exit; release_image' EXIT
    # shellcheck source=/dev/null
    source "$(board_state_file "$sysimage")"
    log_section "Building the image for $SYSIMAGE"

    local base_image="$IMAGE"
    IMAGE="${final_image}.part"
    if [[ "$is_last" == "true" ]]; then
      mv "$base_image" "$IMAGE"
    else
      cp --sparse=always "$base_image" "$IMAGE"
    fi

    install_bootloader_to_image
    setup_loop_device
    mount "$BOOT_PART" "$BOOT_MNT"
    install_bootloader_to_boot_partition
    check_kernel_fits_load_window
    configure_boot_dtb_symlink
    check_boot_files
    finish_image

    mv "$IMAGE" "$final_image"
    IMAGE="$final_image"
    generate_bmap
  )

  FINAL_IMAGES+=("$final_image")
}

# ============================================================================
# Main Execution
# ============================================================================

lock_work_dir() {
  mkdir -p "$WORK_DIR"
  # build-fsbl.sh uses 9 and 10.
  exec 8<"$WORK_DIR"
  flock -n 8 || die "Another image-gen.sh is running in $WORK_DIR"
}

cleanup_only() {
  local loop file

  release_image || exit 1

  while read -r loop file; do
    if [[ "$file" == "$DOWNLOADS_DIR"/* ]]; then
      log "Detaching $loop ($file)"
      losetup -d "$loop"
    fi
  done < <(losetup -nlO NAME,BACK-FILE)

  for file in "$DOWNLOADS_DIR"/*-base.img "$DOWNLOADS_DIR"/*.img.part "$WORK_DIR"/kernel.* "$WORK_DIR/boards"; do
    if [[ -e "$file" ]]; then
      log "Deleting $file"
      rm -rf --one-file-system -- "$file"
    fi
  done

  give_files_to_user
  log "Everything is cleaned up."
}

main() {
  parse_args "$@"
  check_root
  lock_work_dir
  if [[ "$CLEANUP_ONLY" == true ]]; then
    cleanup_only
    return 0
  fi
  CLEANUP_NEEDED=true

  # Create working directories before opening the logfile in downloads/.
  mkdir -p "$DOWNLOADS_DIR" "$BOOT_MNT" "$ROOT_MNT" "$WORK_DIR/boards"

  # Ctrl-C must not kill the log before cleanup is done.
  exec 7>&1 > >(trap '' INT TERM HUP; exec tee -a "$LOGFILE") 2>&1
  TEE_PID=$!

  log "Logging to: $LOGFILE"
  log "Started at: $(date)"
  log "Selected sysimages: ${SYSIMAGES[*]}"
  echo

  check_required_tools
  echo

  local sysimage sysimage_arch arch=""
  for sysimage in "${SYSIMAGES[@]}"; do
    prepare_board "$sysimage"
    sysimage_arch="$(
      # shellcheck source=/dev/null
      source "$(board_state_file "$sysimage")"
      printf '%s' "$TARGET_ARCH"
    )"
    if [[ -n "$arch" && "$sysimage_arch" != "$arch" ]]; then
      die "All sysimages must have the same architecture ($sysimage is $sysimage_arch, not $arch)"
    fi
    arch="$sysimage_arch"
  done
  # The riscv64 base has board-specific boot arguments.
  if [[ "$arch" == "riscv64" ]] && (( ${#SYSIMAGES[@]} > 1 )); then
    die "Only one --sysimage at a time for riscv64"
  fi

  # The base stage runs with the first board's settings.
  # shellcheck source=/dev/null
  source "$(board_state_file "${SYSIMAGES[0]}")"
  set_target_arch
  load_distro
  check_qemu
  build_base_image

  local i last=$(( ${#SYSIMAGES[@]} - 1 ))
  for i in "${!SYSIMAGES[@]}"; do
    build_board_image "${SYSIMAGES[i]}" "$( (( i == last )) && echo true || echo false)"
  done

  rename_logfile_for_kernel_version
  fix_file_ownership
  print_summary

  log "Completed at: $(date)"
}

main "$@"
