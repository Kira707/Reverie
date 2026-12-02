"""Absolute command denials shared by the runtime and sandbox worker."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path, PureWindowsPath

POLICY_PATH = Path(__file__).resolve().parent.parent / "data" / "command_policy.json"

# These forms dispatch another command, or change how the shell finds command positions.
_INDIRECT_COMMANDS = frozenset({
    ".", "source", "eval", "exec", "command", "builtin", "env", "xargs", "busybox", "alias", "hash",
    "time", "timeout", "nice", "nohup", "stdbuf", "setsid", "ash", "csh", "tcsh",
    "if", "then", "elif", "else", "fi", "for", "while", "until", "do", "done", "case",
    "esac", "in", "function", "select", "coproc", "!",
    "invoke-expression", "iex", "invoke-command", "icm", "start-process", "saps",
    "set-alias", "new-alias", "import-alias", "sal", "nal", "import-module", "ipmo",
})
_DESTRUCTIVE_COMMANDS = frozenset({"rm", "rmdir", "del", "erase", "remove-item", "ri", "rd"})
_OPERATORS = re.compile(r"\|&|\|\||&&|>>|<>|>&[0-9-]+|<&[0-9-]+|[;|&()<>\n]")
_PARAMETER = re.compile(r"\$(?:\{[A-Za-z_][A-Za-z0-9_]*\}|[A-Za-z_][A-Za-z0-9_]*)")
_EXECUTABLE = re.compile(r"(?:[A-Za-z]:)?[\w./\\ +,-]+")
_ENCODED_OPTION = re.compile(r"-(?:e|ec|en|enc|enco\w*|encodedarguments)(?:[:=].*)?", re.I)
_ALIAS_PROVIDER = re.compile(r"(?:alias|function):", re.I)
_FIND_DISPATCH = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete"})


class CommandDenied(ValueError):
    pass


@lru_cache(maxsize=1)
def denied_executables() -> frozenset[str]:
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    return frozenset(name.lower() for name in policy["denied_executables"])


def ensure_executable_allowed(executable: str, denylist: frozenset[str] | None = None) -> str:
    name = PureWindowsPath(executable).name.lower().rstrip(" .")
    stem = PureWindowsPath(name).stem
    denied = denied_executables() if denylist is None else denylist
    if {name, stem} & (denied | _INDIRECT_COMMANDS | _DESTRUCTIVE_COMMANDS):
        raise CommandDenied(f"Executable '{executable}' is forbidden by sandbox command policy")
    return name.removesuffix(".exe")


def ensure_argv_allowed(argv: list[str], denylist: frozenset[str] | None = None) -> None:
    executable = ensure_executable_allowed(argv[0], denylist)
    if executable == "find" and _FIND_DISPATCH.intersection(argv[1:]):
        raise CommandDenied("find command dispatch and deletion are forbidden by sandbox command policy")


def _shell_tokens(command: str, powershell: bool) -> Iterator[tuple[str, bool]]:
    """Recognize literal words and separators. Reject syntax that obscures command positions."""
    index = 0
    while index < len(command):
        char = command[index]
        if char in " \t":
            index += 1
            continue
        if char == "#":
            end = command.find("\n", index)
            index = end if end >= 0 else len(command)
            continue
        if command.startswith(("<<", "<#", '@"', "@'"), index):
            raise CommandDenied("Here-documents, here-strings and block comments are unsupported")
        operator = _OPERATORS.match(command, index)
        if operator:
            yield operator[0], True
            index = operator.end()
            continue

        word = []
        quote = ""
        while index < len(command):
            char = command[index]
            if not quote and char in " \t\n;|&()<>":
                break
            index += 1
            if char == quote:
                if powershell and command[index:index + 1] == quote:
                    word.append(char)
                    index += 1
                else:
                    quote = ""
            elif not quote and char in "'\"":
                quote = char
            elif char == "\\" and not powershell and quote != "'":
                if index == len(command):
                    raise CommandDenied("Unterminated shell escape")
                next_char = command[index]
                if quote and next_char not in '\\$`"\n':
                    word.append(char)
                else:
                    if next_char != "\n":
                        word.append(next_char)
                    index += 1
            elif quote != "'" and char == "`":
                raise CommandDenied("Shell backticks and PowerShell escape sequences are unsupported")
            elif quote != "'" and char == "$":
                parameter = _PARAMETER.match(command, index - 1)
                if parameter:
                    word.append(parameter[0])
                    index = parameter.end()
                elif command[index:index + 1] in ("(", "{") or (powershell and not quote):
                    raise CommandDenied("Shell command substitution or dynamic expressions are unsupported")
                else:
                    word.append(char)
            elif not quote and char in "{}":
                raise CommandDenied("Shell blocks and script blocks are unsupported")
            elif powershell and (char in "\u2018\u2019\u201c\u201d" or (not quote and char.isspace())):
                raise CommandDenied("Unsupported PowerShell quote or whitespace")
            else:
                word.append(char)
        if quote:
            raise CommandDenied("Unterminated shell quote")
        yield "".join(word), False


def ensure_shell_allowed(
    command: str, *, powershell: bool = False, denylist: frozenset[str] | None = None,
) -> None:
    executable = None
    redirect = False
    call_operator = False
    if powershell:
        command = command.replace("\r\n", "\n").replace("\r", "\n")
    for word, operator in _shell_tokens(command, powershell):
        if operator:
            if powershell and word in ("(", ")"):
                raise CommandDenied("PowerShell expression groups are unsupported")
            if call_operator:
                raise CommandDenied("PowerShell call operator requires a literal executable")
            if redirect:
                raise CommandDenied("Shell redirection requires a literal target")
            if word in ("<", ">", ">>", "<>"):
                redirect = True
            elif not word.startswith((">&", "<&")):
                executable = None
                call_operator = powershell and word == "&"
            continue
        if powershell and (word == "--%" or _ENCODED_OPTION.fullmatch(word)):
            raise CommandDenied("Encoded commands and PowerShell stop-parsing syntax are forbidden")
        if powershell and _ALIAS_PROVIDER.match(word):
            raise CommandDenied("PowerShell alias and function provider paths are unsupported")
        if redirect:
            redirect = False
        elif executable is None:
            if not _EXECUTABLE.fullmatch(word) or not word.strip():
                raise CommandDenied("Shell command requires a literal executable at each command position")
            executable = ensure_executable_allowed(word, denylist)
            call_operator = False
        elif executable == "find" and word in _FIND_DISPATCH:
            raise CommandDenied(f"find {word} is forbidden by sandbox command policy")
    if redirect:
        raise CommandDenied("Shell redirection requires a target")
    if call_operator:
        raise CommandDenied("PowerShell call operator requires a literal executable")


def uses_powershell(sandbox: object) -> bool:
    return getattr(sandbox, "command_environment", "") == "Windows / PowerShell"
