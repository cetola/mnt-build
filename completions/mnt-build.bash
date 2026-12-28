# bash completion for mnt-build
_mnt_build_complete() {
  local cur prev words
  COMPREPLY=()
  _get_comp_words_by_ref -n : cur prev words 2>/dev/null || {
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"
    words=("${COMP_WORDS[@]}")
  }

  local global_opts="--help --version"
  local subcommands="build module setup clean dev-kernel install uboot barebox netbsd"
  local sysimages="pocket-reform-system-a311d reform-system-a311d reform-next-system-rk3588 pocket-reform-system-rk3588 reform-system-rk3588 pocket-reform-system-imx8mp reform-system-imx8mp pocket-reform-system-rk3588s pocket-reform-system-spacemitk1"

  local subcmd=""
  local i
  for ((i=1; i<${#words[@]}; i++)); do
    case "${words[i]}" in
      build|module|setup|clean|dev-kernel|install|uboot|barebox|netbsd)
        subcmd="${words[i]}"
        break
        ;;
    esac
  done

  if [[ -z "$subcmd" ]]; then
    mapfile -t COMPREPLY < <(compgen -W "$subcommands $global_opts" -- "$cur")
    return 0
  fi

  case "$subcmd" in
    build)
      local build_opts="--help --kversion --build-dir -j --jobs --localversion-rev --dry-run --olddefconfig --defconfig --post-clean --skip-git-ops --arch --cross-compile --with-headers --kernel-only --dtbs-only --modules-only --kernel"
      case "$prev" in
        --build-dir)
          mapfile -t COMPREPLY < <(compgen -d -- "$cur")
          return 0
          ;;
        --kversion|--arch|--cross-compile|--localversion-rev|-j|--jobs|--kernel)
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$build_opts" -- "$cur")
      ;;
    module)
      local module_opts="--help --kversion --build-dir -j --jobs --localversion-rev --arch --cross-compile --kernel"
      case "$prev" in
        --build-dir)
          mapfile -t COMPREPLY < <(compgen -d -- "$cur")
          return 0
          ;;
        --kversion|--arch|--cross-compile|--localversion-rev|-j|--jobs|--kernel)
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$module_opts" -- "$cur")
      ;;
    install)
      local install_opts="--remove --dry-run -F --keep-sudo --help --kversion --build-dir --kernel --localversion-rev"
      case "$prev" in
        --build-dir)
          mapfile -t COMPREPLY < <(compgen -d -- "$cur")
          return 0
          ;;
        --kversion|--localversion-rev|--kernel)
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$install_opts" -- "$cur")
      ;;
    setup)
      local setup_opts="--help --kversion --build-dir --kernel --localversion-rev --shallow-clone"
      case "$prev" in
        --build-dir)
          mapfile -t COMPREPLY < <(compgen -d -- "$cur")
          return 0
          ;;
        --kversion|--kernel|--localversion-rev)
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$setup_opts" -- "$cur")
      ;;
    clean)
      local clean_opts="--help --build-dir --kernel"
      case "$prev" in
        --build-dir)
          mapfile -t COMPREPLY < <(compgen -d -- "$cur")
          return 0
          ;;
        --kernel)
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$clean_opts" -- "$cur")
      ;;
    dev-kernel)
      local dev_kernel_opts="add-remotes fetch rebase tag --help --build-dir --kernel --kversion --from --localversion-rev --mnt-base --offline --log"
      case "$prev" in
        --build-dir)
          mapfile -t COMPREPLY < <(compgen -d -- "$cur")
          return 0
          ;;
        --kernel|--kversion|--from|--localversion-rev|--mnt-base)
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$dev_kernel_opts" -- "$cur")
      ;;
    uboot)
      local uboot_opts="--help --list --sysimage --dry-run --diff --menuconfig --clean --reset"
      case "$prev" in
        --list)
          mapfile -t COMPREPLY < <(compgen -W "sysimage" -- "$cur")
          return 0
          ;;
        --sysimage)
          mapfile -t COMPREPLY < <(compgen -W "$sysimages" -- "$cur")
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$uboot_opts" -- "$cur")
      ;;
    barebox)
      local barebox_opts="add-remotes fetch status boot-setup --kernel-loc --verbose --help --list --sysimage --dry-run --menuconfig --clean"
      case "$prev" in
        --kernel-loc)
          mapfile -t COMPREPLY < <(compgen -W "sd nvme" -- "$cur")
          return 0
          ;;
        --list)
          mapfile -t COMPREPLY < <(compgen -W "sysimage" -- "$cur")
          return 0
          ;;
        --sysimage)
          mapfile -t COMPREPLY < <(compgen -W "$sysimages" -- "$cur")
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$barebox_opts" -- "$cur")
      ;;
    netbsd)
      local netbsd_opts="build fetch --help --sysimage -j --jobs --dry-run --skip-git-ops --no-desktop"
      case "$prev" in
        --sysimage)
          mapfile -t COMPREPLY < <(compgen -W "$sysimages" -- "$cur")
          return 0
          ;;
        -j|--jobs)
          return 0
          ;;
      esac
      mapfile -t COMPREPLY < <(compgen -W "$netbsd_opts" -- "$cur")
      ;;
  esac

  return 0
}

complete -F _mnt_build_complete mnt-build
