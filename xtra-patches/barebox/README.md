# Barebox patches

`scripts/barebox-apply.sh` applies these to the upstream release pinned in
`scripts/sysimage-config.sh`. It applies `mnt/` first and then `local/`.

- `mnt/` is a copy of `patches/` from
  <https://source.mnt.re/stephano/reform-rk3588-barebox>, branch
  `barebox-2026.12`, commit `25e85ac`. Do not edit these files. Replace the
  whole set to update it.
- `local/` holds the patches that are not in MNT's tree yet. Remove one when it
  lands in `mnt/` or in the pinned release.

`configs/barebox/` holds the other files from the same commit. The only changes
are in `mnt-reform-defconfig`, which also enables `CONFIG_DRIVER_SPI_GPIO` and
`CONFIG_BLK_DEV_NVME`.
