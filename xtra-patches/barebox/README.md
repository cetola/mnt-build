# Barebox patches

`scripts/barebox-apply.sh` applies these to the upstream release pinned in
`scripts/sysimage-config.sh`. It applies `mnt/` first and then `local/`.

- `mnt/` is a copy of `patches/` from
  <https://source.mnt.re/josch/reform-rk3588-barebox>, commit `a5c86fa`. Do not
  edit these files. Replace the whole set to update it.
  `0076` is left out: it renames two calls to a function that the pinned release
  does not have yet. Take it back when the pin moves past the release.
- `local/` holds the patches that are not in MNT's tree yet. Remove one when it
  lands in `mnt/` or in the pinned release.

`configs/barebox/` holds the other files from the same commit. The only change
is in `mnt-reform-defconfig`, which also enables `CONFIG_DRIVER_SPI_GPIO`.

With both directories empty, `mnt-build barebox` builds plain upstream barebox
with its `rockchip_v8_defconfig`. That has no image for MNT hardware.

For the SpacemiT K1, `--bootloader barebox-source` keeps SPL and OpenSBI from
the prebuilt `flash.bin` and replaces only U-Boot proper with barebox
(`scripts/k1-barebox-swap.py`). It is built with
`configs/barebox/mnt-reform-k1-defconfig`.
