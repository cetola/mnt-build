# Images

`scripts/image-gen.sh` creates a bootable disk image. It needs root.

Images are for arm64 and RISC-V only. There are no x86 images, because MNT has no x86 platform yet.

```bash
sudo ./scripts/image-gen.sh --sysimage pocket-reform-system-imx8mp
```

The results land in `image-gen/downloads/`. See `--help` for all options.

Repeat `--sysimage` to get images for several arm64 boards. The rootfs and kernel are installed once. Each board's image then gets its own bootloader and DTB link. `--bootloader` applies to all of them.

```bash
sudo ./scripts/image-gen.sh --sysimage pocket-reform-system-imx8mp \
  --sysimage pocket-reform-system-rk3588
```

In CI, the "Local Image Gen All" workflow does this for every board and distro you check.

### Cancelled builds

The script cleans up its mounts when it stops, also after Ctrl-C. To be sure, or after `kill -9`, run this from the same directory:

```bash
sudo ./scripts/image-gen.sh --cleanup
```

It unmounts the image, detaches its loop devices, deletes unfinished images and temporary files, and gives the files in `image-gen/` back to you. It keeps finished images, downloads and logs. If something is still in use, it lists what is mounted and deletes nothing. Never delete `image-gen/` while anything is mounted there, because the host's `/dev` may be mounted in it.

## SoMs

| SoM | `--sysimage` |
| --- | --- |
| BPI-CM4 (A311D) | `pocket-reform-system-a311d`, `reform-system-a311d` |
| i.MX8M Plus | `pocket-reform-system-imx8mp`, `reform-system-imx8mp` |
| RCORE (RK3588) | `pocket-reform-system-rk3588`, `reform-system-rk3588`, `reform-next-system-rk3588` |
| Radxa CM5 (RK3588S) | `pocket-reform-system-rk3588s` |
| BPI-CM6 (K1) | `pocket-reform-system-spacemitk1` |

**Radxa CM5 and a blank screen.** On one Pocket Reform, controller firmware 20260819 never answered the CM5 over SPI. Linux logged `mnt_sc spi5.0: cmd failed after 10 retries!` and the screen stayed blank. Flashing the controller from the [`sysctl-fw/i2c-bus-recovery`](https://source.mnt.re/stephano/pocket-reform/-/tree/sysctl-fw/i2c-bus-recovery) branch fixed it. We don't know which change did it.

The SoMs can go in other MNT laptops too. The build needs a sysimage for each pairing. [Request](https://github.com/cetola/mnt-build/issues/new?template=image-request.yml) the one you need.

## Distros

| `--distro` | Architectures | Kernel comes from |
| --- | --- | --- |
| `arch` (default for arm64) | arm64 | AUR packages, or `--kernel-tarball` |
| `archriscv` (default for RISC-V) | RISC-V | AUR `linux-mnt-reform-rc-bin`, or `--kernel-tarball` |
| `alpine` | arm64, RISC-V | `--kernel-tarball` |
| `tumbleweed` | arm64, RISC-V | `--kernel-tarball` |
| `void` | arm64 | `--kernel-tarball` |

The tarball comes from `./mnt-build build`. Keep the matching `reform2_lpc` tarball in the same directory.

```bash
sudo ./scripts/image-gen.sh --sysimage pocket-reform-system-imx8mp \
  --distro tumbleweed --kernel-tarball kernel-7.3.8.reform1-aarch64.tar.gz
```

Arch Linux is the test distro. Alpine, Tumbleweed and Void have only booted in a virtual machine so far. Only the Arch images install `reform-tools`.

### Adding a distro

Each distro is a directory under `scripts/distros/` with two files. `void` is the shortest one to copy.

`distro.sh` runs on the host. It sets the `DISTRO_*` variables and defines these functions:

| Function | Needed | What it does |
| --- | --- | --- |
| `distro_prepare_rootfs` | yes | Configures the unpacked rootfs before the chroot |
| `distro_remove_stock_kernel` | no | Removes a kernel package that came with the rootfs, before ours is installed |
| `distro_install_kernel_files` | no | Installs the kernel from `--kernel-tarball` |
| `distro_find_extlinux_example` | yes | Prints the path of `extlinux.conf.example`, or nothing if there is none |

Source `scripts/distros/kernel-tarball.sh` to get the last two. Define `distro_remove_stock_kernel` if the rootfs has a package that owns `/boot/Image`. Removing that package later would delete our kernel.

`install.sh` runs in the chroot. When it ends:

- `/boot` must hold the kernel and the initramfs, with the DTBs in `/boot/dtbs`.
- `/tmp/linux-mnt-reform-bin.version` must hold the kernel release.
- `extlinux.conf.example` must use `root=LABEL=ROOT`. The build stops if a file that its default entry names is missing.

On Arch the kernel comes from the AUR packages. With `--kernel-tarball` it comes from that tarball and its `reform2_lpc` tarball, and `install.sh` builds the initramfs itself.

[Arch Linux RISC-V](https://archriscv.felixc.at/) uses the AUR package `linux-mnt-reform-rc-bin`, because RISC-V moves too fast for the stable kernel. With `--kernel-tarball` it needs only the kernel tarball, and `install.sh` builds the initramfs. It has its own `distro_install_kernel_files` and does not use `kernel-tarball.sh`.

## Layout

- Image name is `<distro>-sys-mnt-<platform>-<som>-<kernel-version>.img`
- DOS partition table
  - 16 MiB reserved for the bootloader
  - BOOT ext4 partition (1 GiB)
  - ROOT ext4 partition (the rest of a sparse 110 GiB image)
- `/boot` holds the kernel, DTBs, `extlinux` config and `flash.bin` (a copy of the bootloader)
- A `.bmap` file is written next to the image if `bmaptool` is installed

## Bootloader

The bootloader is resolved from the machine config (`local-machines/*.conf`, then `reform-tools/machines/*.conf`) with fallback metadata. For SD boot platforms it is also written into raw sectors at the configured offsets. Use `--bootloader` to pick U-Boot or barebox. See [Bootloaders](bootloaders.md).

## Hardware support

The kernel comes from a `mnt-vX.Y.Z-reformN` tag of [mnt-linux](https://git.sr.ht/~stephano/mnt-linux). The stack targets every MNT Reform platform. Whether a given board boots still depends on the correct DTB and a bootloader setup that works for it.

I only release images for hardware that I can test. If you are willing to test other platforms or SoMs, [request an image](https://github.com/cetola/mnt-build/issues/new?template=image-request.yml).
