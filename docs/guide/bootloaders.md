# Bootloaders

## U-Boot and barebox

The `uboot` and `barebox` commands are meant for helping you muck with the bootloader. Both are driven through the same `./mnt-build` interface. Swap the subcommand and they behave the same way. You can prepare a checkout, build, run menuconfig, or clean.

```bash
./mnt-build barebox --list sysimage
./mnt-build barebox --sysimage pocket-reform-system-rk3588 --dry-run
./mnt-build barebox --sysimage pocket-reform-system-rk3588 --clean
./mnt-build barebox --sysimage pocket-reform-system-rk3588 --menuconfig
./mnt-build barebox --sysimage pocket-reform-system-rk3588 # no options will build the bootloader
./mnt-build barebox add-remotes   # add the remotes listed under "barebox" in remotes.json (nothing is fetched)
./mnt-build barebox fetch         # fetch every remote, and the tags from origin
./mnt-build barebox status        # how far the pinned release is behind upstream, and which patches upstream lacks (--verbose lists each one)
```

Barebox is built from an upstream release, pinned as `BAREBOX_DEFAULT_TAG` in `scripts/sysimage-config.sh`. `scripts/barebox-apply.sh` applies MNT's patches from `xtra-patches/barebox/mnt/`, then ours from `xtra-patches/barebox/local/`. The defconfig and the firmware blobs come from `configs/barebox/`. The three commands above need the checkout that `--dry-run` creates.

If the build stops because `origin` points at `mnt-reform-barebox`, your `barebox/` checkout is from an older mnt-build. Save any work in it, then move it away.

The differences worth knowing:

- **Sysimage support.** Barebox is only available for the RK3588 and RK3588S sysimages (`reform-next-system-rk3588`, `pocket-reform-system-rk3588`, `pocket-reform-system-rk3588s`). Images for `pocket-reform-system-rk3588s` are only set up for barebox, since there is no U-Boot config for the Radxa CM5 here.
- **`--diff`** is only for U-Boot. It compares the build with MNT's prebuilt artifact.
- **`--reset`** is only for U-Boot. It resets the inner `u-boot/` sub-repo to the SHA `build.sh` expects (`./mnt-build uboot --sysimage <name> --reset`).

See `./mnt-build uboot --help` and `./mnt-build barebox --help` for all options.

## FSBL

If you only need bootloader artifacts (without generating a full OS image), use `scripts/build-fsbl.sh`. It fetches a prebuilt bootloader or builds one from source for a target `--sysimage`, then prints the exact flash offsets (`seek`/`skip`) and `dd` command to use for SD.

```bash
./scripts/build-fsbl.sh --sysimage pocket-reform-system-a311d --mode source
sudo dd if=path/to/<flash.bin> of=/dev/sdX conv=notrunc bs=512 seek=<seek> skip=<skip>
```

The K1 board support is in MNT's U-Boot, so the default prebuilt and `--mode source` builds need no patches. `--mode mainline` (`--bootloader uboot-mainline` with `image-gen.sh`) builds upstream U-Boot instead and applies the patches in `xtra-patches/u-boot/u-boot/`. That directory is empty. Without K1 board patches in it, the build stops with a missing defconfig. Add `--ref <ref>` to `build-fsbl.sh` to build a newer U-Boot.

```bash
./scripts/build-fsbl.sh --sysimage pocket-reform-system-spacemitk1 --mode mainline
```

See `./scripts/build-fsbl.sh --help` for all options.
