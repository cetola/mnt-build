# Downloading and booting

## Releases

[Releases](https://github.com/cetola/mnt-build/releases) are tagged `<kernel-version>.reform<N>-<arch>`. They contain these tarballs.

- `kernel-*` holds the Linux kernel, DTBs, modules and config
- `headers-*` holds the headers for building out of tree modules
- `reform2_lpc-*` holds MNT's LPC module

Some releases also carry SD card images for tested platforms, with bmap and SHA-256 files. [mntar.ch](https://mntar.ch/) points to them.

## Writing an image

Image names follow this pattern.

```
<distro>-sys-mnt-<platform>-<som>-<kernel-version>-reform<N>.img.zst
```

Write one to an SD card with [`bmaptool`](https://github.com/yoctoproject/bmaptool). It fetches the `.bmap` file next to the image.

```bash
sudo bmaptool copy \
  https://github.com/cetola/mnt-build/releases/download/7.3.5.reform2-aarch64/arch-sys-mnt-pocket-a311d-7.3.5-reform2.img.zst \
  /dev/sdX
```

## Logging in

| Image | User | Password |
| --- | --- | --- |
| Arch Linux ARM | `root` | `root` |
| Arch Linux ARM | `alarm` | `alarm` |
| Arch Linux RISC-V, Alpine, Tumbleweed | `root` | `root` |
| Void | `root` | `voidlinux` |

Change the password after the first boot.
