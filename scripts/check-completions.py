#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check that the bash and zsh completions match the mnt-build parser.

Exits 1 and lists each mismatch: a subcommand, option or action the parser
has and a completion lacks, or one a completion offers that the parser lacks.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from mnt_build import build_parser  # noqa: E402


def parser_words() -> dict[str, set[str]]:
    """Options and positional choices for each subcommand. -h is left out."""
    sub = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    words = {}
    for name, sp in sub.choices.items():
        found = set()
        for action in sp._actions:
            found.update(o for o in action.option_strings if o != "-h")
            if not action.option_strings and action.choices:
                found.update(action.choices)
        words[name] = found
    return words


def bash_words(text: str, commands) -> tuple[set[str], set[str], dict[str, set[str]]]:
    listed = set(re.search(r'local subcommands="([^"]*)"', text).group(1).split())
    matched = set(re.search(r"\n\s+([a-z|-]+)\)\n\s+subcmd=", text).group(1).split("|"))
    words = {}
    for name in commands:
        m = re.search(rf'local {name.replace("-", "_")}_opts="([^"]*)"', text)
        words[name] = set(m.group(1).split()) - {"-h"} if m else set()
    return listed, matched, words


def zsh_words(text: str, commands) -> tuple[set[str], dict[str, set[str]]]:
    listed = set(re.search(r"'1:subcommand:\(([^)]*)\)'", text).group(1).split())
    words = {}
    for name in commands:
        block = re.search(rf"\n    {re.escape(name)}\)\n(.*?);;", text, re.S)
        found = set()
        if block:
            body = block.group(1).replace("_arguments -s", "")
            found.update(re.findall(r"(?<![\w-])(--?[A-Za-z][\w-]*)", body))
            for choices in re.findall(r"::action:\(([^)]*)\)", body):
                found.update(choices.split())
        words[name] = found
    return listed, words


def main() -> int:
    expected = parser_words()
    commands = set(expected)
    bash = (ROOT / "completions" / "mnt-build.bash").read_text()
    zsh = (ROOT / "completions" / "_mnt-build").read_text()
    problems = []

    def compare(where: str, have: set[str], want: set[str]) -> None:
        for word in sorted(want - have):
            problems.append(f"{where}: missing {word}")
        for word in sorted(have - want):
            problems.append(f"{where}: not in the parser: {word}")

    b_listed, b_matched, b_words = bash_words(bash, commands)
    compare("bash subcommand list", b_listed, commands)
    compare("bash subcommand match", b_matched, commands)
    z_listed, z_words = zsh_words(zsh, commands)
    compare("zsh subcommand list", z_listed, commands)
    for name in sorted(commands):
        compare(f"bash {name}", b_words[name], expected[name])
        compare(f"zsh {name}", z_words[name], expected[name])

    for line in problems:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
