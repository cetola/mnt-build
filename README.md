# MNT Build

MNT Build turns tagged [MNT Reform](https://mntre.com/) sources into bootable systems. It builds the Linux kernel, the bootloaders and full disk images. The patch stack lives in [mnt-linux](https://git.sr.ht/~stephano/mnt-linux).

## Get an Arch Linux image

Download released images from [mntar.ch](https://mntar.ch/).

## Get another distro

Don't see the image you need? [Request an image](https://github.com/cetola/mnt-build/issues/new?template=image-request.yml).

Arch Linux is the only tested distro today. Other distros will run, but will require support. For example, DKMS is not set up, and headers are not built, so building out-of-tree modules is not possible yet.

### SoMs

- BPI-CM4 (A311D)
- i.MX8M Plus
- RCORE (RK3588)
- Radxa CM5 (RK3588S)
- BPI-CM6 (K1)

### Distros

- Alpine
- Arch
- openSUSE Tumbleweed
- Void

## Documentation

See the [guide](docs/guide/README.md). To help out, see [CONTRIBUTING.md](CONTRIBUTING.md).
