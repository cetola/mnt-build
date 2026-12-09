# Moving to a new kernel release

The patch stack is maintained in `mnt-linux`. To carry it to a new stable release:

```bash
./mnt-build dev-kernel fetch
./mnt-build dev-kernel rebase --kversion X.Y.Z
./mnt-build build --skip-git-ops     # build and test the rebased branch
./mnt-build dev-kernel tag --kversion X.Y.Z
```

Then push the tag yourself and bump `DEFAULT_KERNEL_VERSION` in `scripts/config.py`. Tags are never moved. A changed stack on a released version gets the next `-reformN`.
