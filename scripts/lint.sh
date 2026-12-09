#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# Static checks that need no build. Exits 1 if any fail.
#
# Needs: python3, pyflakes, python3-yaml, shellcheck, zsh.
set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

mapfile -t shell_files < <(git ls-files --cached --others --exclude-standard '*.sh' mnt-build completions/mnt-build.bash)
mapfile -t python_files < <(git ls-files --cached --others --exclude-standard 'scripts/*.py' scripts/boot-x86)
mapfile -t yaml_files < <(git ls-files --cached --others --exclude-standard '.github/*.yml')

failed=()
check() {
  local name="$1"
  shift
  echo "== $name"
  "$@" || failed+=("$name")
}

check "python syntax" python3 -m py_compile "${python_files[@]}"
check "pyflakes" python3 -m pyflakes "${python_files[@]}"
check "bash syntax" bash -c 'for f; do bash -n "$f" || exit 1; done' _ "${shell_files[@]}"
check "shellcheck" shellcheck -S warning "${shell_files[@]}"
check "zsh syntax" zsh -n completions/_mnt-build
check "completions" python3 scripts/check-completions.py
check "workflow yaml" python3 -c '
import sys, yaml
for f in sys.argv[1:]:
    yaml.safe_load(open(f))' "${yaml_files[@]}"

if ((${#failed[@]})); then
  echo "FAILED: ${failed[*]}"
  exit 1
fi
echo "All checks passed."
