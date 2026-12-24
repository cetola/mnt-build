# Overview

## The MNT Reform platforms

The MNT Reform platforms are a series of portable laptops built on the principles of open hardware and user freedom.

The team at [MNT Research](https://mntre.com/) has done an amazing job documenting their open hardware platforms, making this project possible.

## What is MNT Build?

MNT Build turns tagged MNT Reform sources into bootable systems.

The MNT patch stack lives in [mnt-linux](https://git.sr.ht/~stephano/mnt-linux) as tags, one per stable release (`mnt-vX.Y.Z-reformN`). This repo pins a tag and builds it. It pulls the patch stack that lives on MNT's GitLab server, but also might add patches in the xtra-patches directory. This is usually for things like board bring-up, where MNT might not be carrying these features yet. It also builds the bootloaders (U-Boot or barebox), packages the out-of-tree modules, and assembles full disk images. Again, patches may go into the bootloaders to support new features or machines not yet upstream.

In essence, this project does three jobs:

- **Build and package.** Kernel, DTBs, `reform2_lpc`, bootloaders and disk images for each supported board.
- **Carry the patch stack forward.** `dev-kernel` rebases the stack onto a new stable release, tags it, and checks that MNT's own branches have not moved ahead.
- **Stage bring-up work.** `xtra-patches/` and `xtra-dtbs/` hold changes not yet committed to `mnt-linux`. They are applied per build and removed afterwards.

It stays "distro-agnostic". The tarballs work on any distro. Arch Linux ARM is the test distro. It is the filesystem we use to check modules, headers (DKMS) and the U-Boot handoff.
