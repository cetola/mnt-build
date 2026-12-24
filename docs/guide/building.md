# Building and installing

You'll need some tooling. See the [kernel requirements](https://www.kernel.org/doc/html/latest/process/changes.html).

Then run:

```bash
git clone https://github.com/cetola/mnt-build.git ~/mnt-build
cd ~/mnt-build
```

The first build clones [mnt-linux](https://git.sr.ht/~stephano/mnt-linux) into `mnt-linux/` and checks out the tag for the configured kernel version, e.g. `mnt-v7.2.10-reform1`. It also clones [reform-tools](https://source.mnt.re/reform/reform-tools) into `reform-tools/` at the release pinned by `REFORM_TOOLS_TAG` in `scripts/config.py`, and logs the commit it used. If the kernel origin does not answer within 10 seconds, it uses the remote marked `"fallback": true` in `remotes.json` instead, which is a GitHub mirror. You can change all these remotes to whatever you want in `remotes.json`.

To fetch both without building, run `./mnt-build setup`. It takes `--kversion` and `--localversion-rev` like `build`.

The first time you build, the config you need will probably not match the config in the repo. So at a minimum you'll want to build with the olddefconfig option:

```bash
./mnt-build build --olddefconfig
```

The default architecture is arm64. Use `--arch riscv` for the K1. See `--help` for more options.

Once the build is complete, you'll get a kernel tarball containing the kernel, its config, and any `xtra-patches` that were applied. There will be a separate module tarball for `reform2_lpc`. If you want headers, use the `--with-headers` flag and it will generate a headers tarball. You can install all of this manually or use the packages below.

## Arch packages

| Upstream Package | AUR | Description |
| --- | --- | --- |
| [mnt-linux](https://git.sr.ht/~stephano/mnt-linux) | [linux-mnt-reform](https://aur.archlinux.org/packages/linux-mnt-reform-bin) | MNT Reform patched Linux kernel and headers. |
| [reform-tools](https://source.mnt.re/reform/reform-tools) | [reform-tools](https://aur.archlinux.org/packages/reform-tools) | Reform userland tools and scripts. |
| [MNT LPC module](https://source.mnt.re/reform/reform-tools) | [mnt-reform-lpc](https://aur.archlinux.org/packages/mnt-reform-lpc-dkms) | LPC system controller driver module used across Reform platforms. |

## Container

There is a container in the `scripts` directory if you happen to be building for Arch and care about toolchain skew. See `scripts/build-container.sh` and `scripts/run-container.sh`.
