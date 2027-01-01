#!/usr/bin/env bash

readonly SUPPORTED_SYSIMAGES=(
  pocket-reform-system-a311d
  reform-system-a311d
  reform-next-system-rk3588
  pocket-reform-system-rk3588
  reform-system-rk3588
  pocket-reform-system-imx8mp
  reform-system-imx8mp
  pocket-reform-system-rk3588s
  pocket-reform-system-spacemitk1
)

# Sysimages for which barebox is a supported bootloader option.
# Add an entry here to make --bootloader barebox available for a new machine.
# Only applies to machines loaded from reform-tools/machines/ confs, which
# can't declare BAREBOX_PROJECT themselves. local-machines/ confs can set it to
# override the default.
readonly BAREBOX_SUPPORTED_SYSIMAGES=(
  reform-next-system-rk3588
  pocket-reform-system-rk3588
  pocket-reform-system-rk3588s
  pocket-reform-system-spacemitk1
)

# Sysimages with no U-Boot support. They default to barebox-source and refuse
# the uboot-* bootloaders. Each must also be in BAREBOX_SUPPORTED_SYSIMAGES.
readonly BAREBOX_ONLY_SYSIMAGES=(
  pocket-reform-system-rk3588s
)

is_barebox_only_sysimage() {
  local s
  for s in "${BAREBOX_ONLY_SYSIMAGES[@]}"; do
    [[ "$s" == "$1" ]] && return 0
  done
  return 1
}

default_bootloader_for() {
  if is_barebox_only_sysimage "$1"; then
    printf 'barebox-source'
  else
    printf 'uboot-prebuilt'
  fi
}

# Default barebox repo and ref used for all supported sysimages.
# This is an upstream release. barebox-apply.sh adds the MNT and local patches.
readonly BAREBOX_DEFAULT_PROJECT="barebox"
readonly BAREBOX_DEFAULT_TAG="v2026.12.0"

reset_sysimage_config() {
  # Userspace architecture of the image (aarch64 unless the machine conf says otherwise)
  TARGET_ARCH=""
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
  BAREBOX_PROJECT=""
  BAREBOX_TAG=""
  BAREBOX_ARTIFACT=""
  # Script under scripts/ that builds the bootloader in its checkout, instead
  # of the project's build.sh or make. Called as: <script> <checkout> <artifact name>
  # "mnt-build uboot --menuconfig" calls it as: <script> --menuconfig <checkout>
  BOOTLOADER_BUILD_SCRIPT=""
}

set_sysimage_config() {
  local dtbpath="$1"
  local sha1="$2"
  local project="$3"
  local tag="$4"
  local bootloader_offset="${5:-0}"
  local flashbin_offset="${6:-0}"
  local sd_boot="${7:-false}"

  DTBPATH="$dtbpath"
  BOOTLOADER_SHA1="$sha1"
  BOOTLOADER_PROJECT="$project"
  BOOTLOADER_TAG="$tag"
  BOOTLOADER_OFFSET="$bootloader_offset"
  FLASHBIN_OFFSET="$flashbin_offset"
  SD_BOOT="$sd_boot"
}

normalize_bootloader_fields() {
  if [[ -z "${BOOTLOADER_PROJECT:-}" && -n "${UBOOT_PROJECT:-}" ]]; then
    BOOTLOADER_PROJECT="$UBOOT_PROJECT"
  fi
  if [[ -z "${BOOTLOADER_TAG:-}" && -n "${UBOOT_TAG:-}" ]]; then
    BOOTLOADER_TAG="$UBOOT_TAG"
  fi
  if [[ -z "${BOOTLOADER_SHA1:-}" && -n "${UBOOT_SHA1:-}" ]]; then
    BOOTLOADER_SHA1="$UBOOT_SHA1"
  fi
  if [[ "${BOOTLOADER_OFFSET:-0}" == "0" && -n "${UBOOT_OFFSET:-}" ]]; then
    BOOTLOADER_OFFSET="$UBOOT_OFFSET"
  fi

  # FLASHBIN_OFFSET became explicit in newer machine configs.
  if [[ -z "${FLASHBIN_OFFSET:-}" ]]; then
    FLASHBIN_OFFSET=0
  fi
}

validate_sysimage_config() {
  [[ -n "${DTBPATH:-}" ]] || return 1
  [[ -n "${BOOTLOADER_PROJECT:-}" ]] || return 1
  [[ -n "${BOOTLOADER_TAG:-}" ]] || return 1
  [[ -n "${BOOTLOADER_SHA1:-}" ]] || return 1
}

set_bootloader_filename() {
  BOOTLOADER_FILENAME="$(basename "${DTBPATH%.dtb}")-flash.bin"
}

supported_sysimages_csv() {
  local IFS=', '
  printf '%s' "${SUPPORTED_SYSIMAGES[*]}"
}

apply_barebox_defaults() {
  [[ -n "${BAREBOX_PROJECT:-}" ]] && return 0
  local s
  for s in "${BAREBOX_SUPPORTED_SYSIMAGES[@]}"; do
    if [[ "$s" == "$SYSIMAGE" ]]; then
      BAREBOX_PROJECT="$BAREBOX_DEFAULT_PROJECT"
      BAREBOX_TAG="$BAREBOX_DEFAULT_TAG"
      case "$SYSIMAGE" in
        reform-next-system-rk3588)
          BAREBOX_ARTIFACT="barebox-mnt-reform-next-rk3588.img" ;;
        pocket-reform-system-rk3588)
          BAREBOX_ARTIFACT="barebox-mnt-pocket-reform-rk3588.img" ;;
        pocket-reform-system-rk3588s)
          BAREBOX_ARTIFACT="barebox-mnt-pocket-reform-radxa-cm5-rk3588s.img" ;;
        pocket-reform-system-spacemitk1)
          BAREBOX_ARTIFACT="barebox-mnt-pocket-reform-k1.img" ;;
      esac
      return 0
    fi
  done
}

# Kernel arguments to add to those from the machine config.
apply_extra_bootargs() {
  case "$SYSIMAGE" in
    # The 64 MiB default CMA pool is too small for the display's framebuffer.
    pocket-reform-system-spacemitk1)
      BOOTARGS+=" cma=256M fbcon=font:TER16x32" ;;
  esac
}

configure_sysimage() {
  local machine_conf=""

  if machine_conf="$(find_machine_conf_for_sysimage "$SYSIMAGE")"; then
    log "Loading machine config from: $machine_conf"
    if load_machine_conf "$machine_conf"; then
      set_image_identity_for_sysimage
      set_kernel_dtb_stem_for_sysimage
      set_bootloader_filename
      apply_barebox_defaults
      apply_extra_bootargs
      return
    fi
    log_warn "Machine config $machine_conf is missing required fields for bootloader handling."
  else
    log_warn "No machine config found for $SYSIMAGE in local reform-tools checkout paths."
  fi

  log_warn "Falling back to hard-coded bootloader metadata for $SYSIMAGE."
  configure_sysimage_fallback
  set_image_identity_for_sysimage
  set_kernel_dtb_stem_for_sysimage
  set_bootloader_filename
}

# Build upstream U-Boot plus xtra-patches/u-boot/u-boot/ instead of MNT's
# repo, for work headed upstream.
apply_mainline_uboot() {
  case "$SYSIMAGE" in
    pocket-reform-system-spacemitk1)
      BOOTLOADER_TAG="v2027.01-rc3"
      BOOTLOADER_BUILD_SCRIPT="k1-uboot-build.sh"
      UBOOT_DEFCONFIG="${UBOOT_DEFCONFIG:-spacemit_k1_mnt_pocket_reform_defconfig}"
      ;;
    *)
      die "Mainline U-Boot is not set up for $SYSIMAGE"
      ;;
  esac
  BOOTLOADER_PROJECT="u-boot"
  BOOTLOADER_SOURCE_MODE="source"
  BOOTLOADER_SHA1=""
}

set_image_identity_for_sysimage() {
  case "$SYSIMAGE" in
    pocket-reform-system-a311d)
      IMAGE_PLATFORM="pocket"
      IMAGE_SOM="a311d"
      ;;
    reform-system-a311d)
      IMAGE_PLATFORM="reform2"
      IMAGE_SOM="a311d"
      ;;
    reform-next-system-rk3588)
      IMAGE_PLATFORM="reform-next"
      IMAGE_SOM="rk3588"
      ;;
    pocket-reform-system-rk3588s)
      IMAGE_PLATFORM="pocket"
      IMAGE_SOM="rk3588s"
      ;;
    pocket-reform-system-rk3588)
      IMAGE_PLATFORM="pocket"
      IMAGE_SOM="rk3588"
      ;;
    reform-system-rk3588)
      IMAGE_PLATFORM="reform2"
      IMAGE_SOM="rk3588"
      ;;
    pocket-reform-system-imx8mp)
      IMAGE_PLATFORM="pocket"
      IMAGE_SOM="imx8mp"
      ;;
    reform-system-imx8mp)
      IMAGE_PLATFORM="reform2"
      IMAGE_SOM="imx8mp"
      ;;
    pocket-reform-system-spacemitk1)
      IMAGE_PLATFORM="pocket"
      IMAGE_SOM="spacemitk1"
      TARGET_ARCH="riscv64"
      UBOOT_CROSS_COMPILE="riscv64-linux-gnu-"
      ;;
    *)
      IMAGE_PLATFORM=""
      IMAGE_SOM=""
      ;;
  esac
}

set_kernel_dtb_stem_for_sysimage() {
  case "$SYSIMAGE" in
    pocket-reform-system-a311d)
      KERNEL_DTB_STEM="meson-g12b-bananapi-cm4-mnt-pocket-reform"
      ;;
    reform-system-a311d)
      KERNEL_DTB_STEM="meson-g12b-bananapi-cm4-mnt-reform2"
      ;;
    reform-next-system-rk3588)
      KERNEL_DTB_STEM="rk3588-mnt-reform-next"
      ;;
    pocket-reform-system-rk3588s)
      KERNEL_DTB_STEM="rk3588s-mnt-pocket-reform"
      ;;
    pocket-reform-system-rk3588)
      KERNEL_DTB_STEM="rk3588-mnt-pocket-reform"
      ;;
    reform-system-rk3588)
      KERNEL_DTB_STEM="rk3588-mnt-reform2"
      ;;
    pocket-reform-system-imx8mp)
      KERNEL_DTB_STEM="imx8mp-mnt-pocket-reform"
      ;;
    reform-system-imx8mp)
      KERNEL_DTB_STEM="imx8mp-mnt-reform2"
      ;;
    pocket-reform-system-spacemitk1)
      KERNEL_DTB_STEM="k1-bananapi-cm6-mnt-pocket-reform"
      ;;
    *)
      KERNEL_DTB_STEM=""
      ;;
  esac
}

configure_sysimage_fallback() {
  case "$SYSIMAGE" in
    pocket-reform-system-a311d)
      set_sysimage_config \
        "amlogic/meson-g12b-bananapi-cm4-mnt-pocket-reform.dtb" \
        "ca0b1a51cfc0463cdabd8a53bf6223e354588c15" \
        "reform-a311d-uboot" \
        "2026-04-09" \
        512 \
        512 \
        true
      ;;
    reform-system-a311d)
      set_sysimage_config \
        "amlogic/meson-g12b-bananapi-cm4-mnt-reform2.dtb" \
        "c15073fbb9d768bedde9eb62ca90ef343a6bdf21" \
        "reform-a311d-uboot" \
        "2026-04-09" \
        512 \
        512 \
        true
      ;;
    reform-next-system-rk3588)
      set_sysimage_config \
        "rockchip/rk3588-mnt-reform-next.dtb" \
        "cb9a3caaf69cd4458341c1c8c9527a86153ea4a3" \
        "reform-rk3588-uboot" \
        "2026-01-28" \
        32768 \
        0 \
        true
      BAREBOX_PROJECT="$BAREBOX_DEFAULT_PROJECT"
      BAREBOX_TAG="$BAREBOX_DEFAULT_TAG"
      BAREBOX_ARTIFACT="barebox-mnt-reform-next-rk3588.img"
      ;;
    pocket-reform-system-rk3588)
      set_sysimage_config \
        "rockchip/rk3588-mnt-pocket-reform.dtb" \
        "1edcd78a47ce32927e854118bf6bf9b86d2f8fe7" \
        "reform-rk3588-uboot" \
        "2026-01-28" \
        32768 \
        0 \
        true
      BAREBOX_PROJECT="$BAREBOX_DEFAULT_PROJECT"
      BAREBOX_TAG="$BAREBOX_DEFAULT_TAG"
      BAREBOX_ARTIFACT="barebox-mnt-pocket-reform-rk3588.img"
      ;;
    reform-system-rk3588)
      set_sysimage_config \
        "rockchip/rk3588-mnt-reform2.dtb" \
        "f6c8b7373b0bfbb8b800a8f2860c01583a883ab0" \
        "reform-rk3588-uboot" \
        "2026-01-28" \
        32768 \
        0 \
        true
      ;;
    pocket-reform-system-rk3588s)
      set_sysimage_config \
        "rockchip/rk3588s-mnt-pocket-reform.dtb" \
        "1edcd78a47ce32927e854118bf6bf9b86d2f8fe7" \
        "reform-rk3588-uboot" \
        "2026-01-28" \
        32768 \
        0 \
        true
      BAREBOX_PROJECT="$BAREBOX_DEFAULT_PROJECT"
      BAREBOX_TAG="$BAREBOX_DEFAULT_TAG"
      BAREBOX_ARTIFACT="barebox-mnt-pocket-reform-radxa-cm5-rk3588s.img"
      ;;
    pocket-reform-system-imx8mp)
      set_sysimage_config \
        "freescale/imx8mp-mnt-pocket-reform.dtb" \
        "7c9b492961e71f2e46c41c9f0f8332c232b85763" \
        "reform-imx8mp-uboot" \
        "2026-01-28" \
        0 \
        0 \
        false
      ;;
    reform-system-imx8mp)
      set_sysimage_config \
        "freescale/imx8mp-mnt-reform2.dtb" \
        "50f918c3a921b37f89a535a7707f3478b7d4d4b6" \
        "reform-imx8mp-uboot" \
        "2026-01-28" \
        0 \
        0 \
        false
      ;;
    *)
      die "Unsupported --sysimage '$SYSIMAGE'. Supported: $(supported_sysimages_csv)"
      ;;
  esac
}

find_machine_conf_for_sysimage() {
  local wanted_sysimage="$1"
  python3 "$SCRIPT_DIR/reform_tools.py" ensure --build-dir "$SCRIPT_DIR/.." >&2 \
    || log_warn "Could not check out reform-tools. Using machine configs already on disk."
  local candidate_dirs=(
    "$SCRIPT_DIR/../local-machines"
    "$SCRIPT_DIR/../reform-tools/machines"
    "$SCRIPT_DIR/../../reform-tools/machines"
  )
  local conf=""
  local sysimage_from_conf=""

  for dir in "${candidate_dirs[@]}"; do
    [[ -d "$dir" ]] || continue
    while IFS= read -r -d '' conf; do
      sysimage_from_conf="$(awk -F'"' '/^SYSIMAGE="/ { print $2; exit }' "$conf")"
      if [[ "$sysimage_from_conf" == "$wanted_sysimage" ]]; then
        printf "%s\n" "$conf"
        return 0
      fi
    done < <(find "$dir" -maxdepth 1 -type f -name "*.conf" -print0)
  done

  return 1
}

load_machine_conf() {
  local conf="$1"

  reset_sysimage_config

  # shellcheck source=/dev/null
  . "$conf"

  normalize_bootloader_fields
  validate_sysimage_config

  return $?
}
