# Bootloaders

## U-Boot and barebox

The `uboot` and `barebox` commands are meant for helping you muck with the bootloader. Both are driven through the same `./mnt-build` interface. Swap the subcommand and they behave the same way. You can prepare a checkout, build, diff against the released artifact, run menuconfig, or clean.

```bash
./mnt-build barebox --list sysimage
./mnt-build barebox --sysimage pocket-reform-system-rk3588 --dry-run
./mnt-build barebox --sysimage pocket-reform-system-rk3588 --clean
./mnt-build barebox --sysimage pocket-reform-system-rk3588 --menuconfig
./mnt-build barebox --sysimage pocket-reform-system-rk3588 # no options will build the bootloader
./mnt-build barebox add-remotes   # add the remotes listed under "mnt-reform-barebox" in remotes.json (nothing is fetched)
./mnt-build barebox fetch         # fetch every remote, and the tags from origin
./mnt-build barebox status        # how far MNT's barebox is from upstream, and what is left to upstream (--verbose lists each commit)
```

The barebox checkout has two remotes. `origin` is MNT's `mnt-reform-barebox`, which the build checks out. `upstream` is Pengutronix's barebox, where the work goes before MNT pulls it into origin. Both commands need the checkout that `--dry-run` creates.

The differences worth knowing:

- **Sysimage support.** Barebox is only available for the RK3588 and RK3588S sysimages (`reform-next-system-rk3588`, `pocket-reform-system-rk3588`, `pocket-reform-system-rk3588s`). Images for `pocket-reform-system-rk3588s` are only set up for barebox, since there is no U-Boot config for the Radxa CM5 here.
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
