"""Read a ``run_with_credential`` command without a shell.

The runner has always handed the whole string to the platform shell. Most
commands do not need one: they are a program and its arguments, sometimes with
a glob, a leading ``~`` or a ``NAME=value`` prefix. This module splits a command
the way that shell would, and names the shell features it uses, if any.

* A command with no features is *plain*. :func:`expand` turns it into a program,
  its arguments and the assignments in front of it.
* Anything else needs a shell. :attr:`Parsed.features` says why, in terms a
  person can act on.

It reads POSIX ``sh`` quoting on Linux and macOS, and ``cmd.exe`` quoting on
Windows. It does not run anything, and it is not a sandbox: a plain
``python -c`` can still do whatever Python can.
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field
from typing import Mapping

# code -> (what it is, what to do instead)
FEATURES: dict[str, tuple[str, str]] = {
    "pipe": ("a pipe (|)", "run the first command and read its output from the result"),
    "sequence": ("several commands in one (;, &&, || or a new line)", "make one call per command"),
    "background": ("a background command (&)", "quote the & if it is part of an argument, such as a URL"),
    "redirect": ("a redirect (< or >)", "read stdout and stderr from the result"),
    "subshell": ("a subshell ( )", "make one call per command"),
    "substitution": ("a command substitution ($( ) or backticks)", "run that command first and pass its output"),
    "variable": ("a shell variable this call does not set", "pass its value in extra_env"),
    "expansion": ("a parameter expansion such as ${NAME:-x} or $1", "write the value out"),
    "brace": ("a brace expansion ({a,b})", "write each word out"),
    "globstar": ("a ** glob", "name the files, or use one * per folder"),
    "tilde-user": ("a ~user path", "write the full path"),
    "comment": ("a # comment", "leave the comment out, or quote the #"),
    "builtin": ("a shell builtin such as cd or export", "use workdir for cd and extra_env for export"),
    "shell-program": ("another shell (such as sh -c)", "pass the inner command itself"),
    "glob-program": ("a wildcard in the program's name", "write the program's name out"),
    "quote": ("a quote that is not closed", "close the quote"),
    "empty": ("no program", "name the program to run"),
}

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PERCENT = re.compile(r"%([^%\s=]+)%")
_GLOB = re.compile(r"[*?\[]")
# ``[`` alone is a program.
_GLOB_PROGRAM = re.compile(r"[*?]|\[.+\]")
_BRACE = re.compile(r"\{[^{}\s]*(?:,|\.\.)[^{}\s]*\}")

# Words only a shell understands. Names that also exist as programs (echo, test,
# printf, true, pwd, kill) are not here.
_BUILTINS = frozenset({
    ".", "alias", "bg", "break", "builtin", "case", "cd", "command", "continue", "do", "done", "elif", "else", "esac",
    "eval", "exec", "exit", "export", "fg", "fi", "for", "function", "getopts", "hash", "if", "in",
    "jobs", "local", "popd", "pushd", "read", "readonly", "return", "select", "set", "shift",
    "source", "then", "times", "trap", "type", "ulimit", "umask", "unalias", "unset", "until", "wait",
    "while", "{", "}", "!", "[[",
})
_CMD_BUILTINS = frozenset({
    "assoc", "break", "call", "cd", "chdir", "cls", "color", "copy", "date", "del", "dir", "echo",
    "endlocal", "erase", "exit", "for", "ftype", "goto", "if", "md", "mkdir", "mklink", "move",
    "path", "pause", "popd", "prompt", "pushd", "rd", "rem", "ren", "rename", "rmdir", "set",
    "setlocal", "shift", "start", "time", "title", "type", "ver", "verify", "vol",
})
_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "ash", "fish"})
_POWERSHELLS = frozenset({"powershell", "pwsh"})


@dataclass(frozen=True)
class Piece:
    """Part of one word. ``var`` is a variable to expand, else ``text`` is literal."""

    text: str
    quoted: bool = False
    var: str | None = None


@dataclass(frozen=True)
class Word:
    pieces: tuple[Piece, ...]

    def value(self, variables: Mapping[str, str]) -> str | None:
        """The word with its variables filled in. None when one is not known."""
        out: list[str] = []
        for piece in self.pieces:
            if piece.var is None:
                out.append(piece.text)
                continue
            known = lookup(variables, piece.var)
            if known is None:
                return None
            out.append(known)
        return "".join(out)

    @property
    def raw(self) -> str:
        return "".join(piece.text for piece in self.pieces)

    @property
    def bare(self) -> bool:
        """True when nothing in the word was quoted."""
        return not any(piece.quoted for piece in self.pieces)


@dataclass
class Parsed:
    """One command string. ``segments`` are the simple commands a shell would run."""

    segments: list[list[Word]] = field(default_factory=list)
    features: list[str] = field(default_factory=list)
    unset: list[str] = field(default_factory=list)
    posix: bool = True

    @property
    def plain(self) -> bool:
        return not self.features

    def add(self, feature: str) -> None:
        if feature not in self.features:
            self.features.append(feature)

    def programs(self) -> list[str]:
        """The program name of each simple command, without its folder or ``.exe``."""
        names = []
        for words in self.segments:
            rest = _skip_assignments(words)
            if rest:
                names.append(program_name(rest[0].raw))
        return names


@dataclass
class Invocation:
    """A plain command, ready for ``Popen`` with ``shell=False``."""

    argv: list[str]
    assignments: dict[str, str]


def lookup(variables: Mapping[str, str], name: str, *, windows: bool | None = None) -> str | None:
    """One variable. Windows variable names ignore case."""
    if name in variables:
        return variables[name]
    if os.name == "nt" if windows is None else windows:
        for key, value in variables.items():
            if key.upper() == name.upper():
                return value
    return None


def program_name(token: str) -> str:
    """Basename without a Windows launcher suffix, case-folded."""
    name = token.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _skip_assignments(words: list[Word]) -> list[Word]:
    index = 0
    while index < len(words) and is_assignment(words[index]):
        index += 1
    return words[index:]


def is_assignment(word: Word) -> bool:
    """``NAME=value``, with the name and the ``=`` outside quotes."""
    first = word.pieces[0] if word.pieces else None
    return bool(first and not first.quoted and first.var is None and _ASSIGNMENT.match(first.text))


class _Builder:
    """Collects the words and simple commands while a string is read."""

    def __init__(self, parsed: Parsed) -> None:
        self.parsed = parsed
        self.words: list[Word] = []
        self.pieces: list[Piece] = []
        self.started = False

    def text(self, value: str, *, quoted: bool = False) -> None:
        self.started = True
        if self.pieces and self.pieces[-1].var is None and self.pieces[-1].quoted == quoted:
            last = self.pieces[-1]
            self.pieces[-1] = Piece(last.text + value, quoted)
        else:
            self.pieces.append(Piece(value, quoted))

    def variable(self, name: str, spelled: str, *, quoted: bool) -> None:
        self.started = True
        self.pieces.append(Piece(spelled, quoted, name))

    def end_word(self) -> None:
        if self.started:
            self.words.append(Word(tuple(self.pieces)))
        self.pieces = []
        self.started = False

    def end_segment(self) -> None:
        self.end_word()
        if self.words:
            self.parsed.segments.append(self.words)
        self.words = []


def parse(command: str, variables: Mapping[str, str], *, posix: bool | None = None,
          environment: Mapping[str, str] | None = None) -> Parsed:
    """Split ``command`` and name the shell features it uses.

    ``variables`` are the names this call sets: the injected one and the keys of
    ``extra_env``. Any other ``$NAME`` is a feature, because only a shell could
    fill it in. ``environment`` is what the child would inherit; ``cmd.exe``
    leaves ``%NAME%`` alone when it is not in there.
    """
    if posix is None:
        posix = os.name != "nt"
    parsed = Parsed(posix=posix)
    text = command.strip()
    if posix:
        _parse_posix(text, parsed)
    else:
        _parse_windows(text, parsed, variables, environment or {})
    _check_words(parsed, variables)
    if not parsed.segments and not parsed.features:
        parsed.add("empty")
    return parsed


def _parse_posix(text: str, parsed: Parsed) -> None:
    build = _Builder(parsed)
    index, size = 0, len(text)
    in_double = False

    while index < size:
        char = text[index]
        nxt = text[index + 1] if index + 1 < size else ""

        if char == "\\":
            if not nxt:
                build.text("\\")
                index += 1
            elif nxt == "\n":
                index += 2
            elif in_double and nxt not in '$`"\\':
                build.text("\\" + nxt, quoted=True)
                index += 2
            else:
                build.text(nxt, quoted=True)
                index += 2
            continue

        if char == '"':
            in_double = not in_double
            build.text("", quoted=True)
            index += 1
            continue

        if char == "$":
            index = _dollar(text, index, build, parsed, quoted=in_double)
            continue

        if char == "`":
            parsed.add("substitution")
            end = text.find("`", index + 1)
            build.text(text[index:] if end < 0 else text[index:end + 1], quoted=True)
            index = size if end < 0 else end + 1
            continue

        if in_double:
            build.text(char, quoted=True)
            index += 1
            continue

        if char == "'":
            end = text.find("'", index + 1)
            if end < 0:
                parsed.add("quote")
                build.text(text[index:], quoted=True)
                break
            build.text(text[index + 1:end], quoted=True)
            index = end + 1
            continue

        if char in " \t":
            build.end_word()
            index += 1
            continue

        if char == "#" and not build.started:
            parsed.add("comment")
            end = text.find("\n", index)
            index = size if end < 0 else end
            continue

        if char in "|&;<>()\n":
            index = _operator(text, index, build, parsed)
            continue

        build.text(char)
        index += 1

    if in_double:
        parsed.add("quote")
    build.end_segment()


def _operator(text: str, index: int, build: _Builder, parsed: Parsed) -> int:
    """Handle one unquoted operator and return the index after it."""
    char, pair = text[index], text[index:index + 2]
    if pair in ("&&", "||"):
        parsed.add("sequence")
        build.end_segment()
        return index + 2
    if char in ";\n":
        parsed.add("sequence")
        build.end_segment()
        return index + 1
    if char == "|":
        parsed.add("pipe")
        build.end_segment()
        return index + 1
    if char == "&":
        if pair == "&>" or text[index - 1:index] in ("<", ">"):
            parsed.add("redirect")
            return index + 1
        parsed.add("background")
        build.end_segment()
        return index + 1
    if char in "()":
        parsed.add("subshell")
        build.end_segment()
        return index + 1
    parsed.add("redirect")
    build.end_word()
    return index + 1


def _dollar(text: str, index: int, build: _Builder, parsed: Parsed, *, quoted: bool) -> int:
    """Handle ``$`` in POSIX text and return the index after what it introduces."""
    rest = text[index + 1:]
    if rest.startswith("("):
        parsed.add("substitution")
        depth, end = 0, index + 1
        while end < len(text):
            if text[end] == "(":
                depth += 1
            elif text[end] == ")":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        build.text(text[index:end + 1], quoted=True)
        return end + 1
    if rest.startswith("{"):
        end = text.find("}", index)
        inner = text[index + 2:end] if end >= 0 else ""
        if _NAME.fullmatch(inner):
            build.variable(inner, text[index:end + 1], quoted=quoted)
        else:
            parsed.add("expansion")
            build.text(text[index:] if end < 0 else text[index:end + 1], quoted=True)
        return len(text) if end < 0 else end + 1
    match = _NAME.match(rest)
    if match:
        build.variable(match.group(0), "$" + match.group(0), quoted=quoted)
        return index + 1 + match.end()
    if rest[:1] and rest[0] in "0123456789@*#?$!-":
        parsed.add("expansion")
        build.text(text[index:index + 2], quoted=True)
        return index + 2
    if rest[:1] == "'" and not quoted:
        # $'..' is bash quoting. dash passes the dollar through, so shells disagree.
        parsed.add("expansion")
    build.text("$", quoted=quoted)
    return index + 1


def _parse_windows(text: str, parsed: Parsed, variables: Mapping[str, str],
                   environment: Mapping[str, str]) -> None:
    """``cmd.exe`` operators, then the usual Windows argument quoting."""
    build = _Builder(parsed)
    index, size = 0, len(text)
    in_double = False
    groups = 0

    while index < size:
        char = text[index]

        if char == "\\":
            end = index
            while end < size and text[end] == "\\":
                end += 1
            count = end - index
            if end < size and text[end] == '"':
                build.text("\\" * (count // 2), quoted=in_double)
                index = end
                if count % 2:
                    build.text('"', quoted=True)
                    index = end + 1
            else:
                build.text("\\" * count, quoted=in_double)
                index = end
            continue

        if char == '"':
            in_double = not in_double
            build.text("", quoted=True)
            index += 1
            continue

        if char == "%":
            match = _PERCENT.match(text, index)
            name = match.group(1) if match else ""
            if match and lookup(variables, name, windows=True) is not None:
                build.variable(name, match.group(0), quoted=in_double)
                index = match.end()
                continue
            if match and lookup(environment, name, windows=True) is not None:
                build.variable(name, match.group(0), quoted=in_double)
                index = match.end()
                continue

        if char == "$":
            braced = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
            match = braced.match(text, index)
            name = (match.group(1) or match.group(2)) if match else ""
            if match and lookup(variables, name, windows=True) is not None:
                build.variable(name, match.group(0), quoted=in_double)
                index = match.end()
                continue

        if in_double:
            build.text(char, quoted=True)
            index += 1
            continue

        if char == "^" and index + 1 < size:
            build.text(text[index + 1], quoted=True)
            index += 2
            continue

        if char in " \t":
            build.end_word()
            index += 1
            continue

        if char in "(@" and not build.words and not build.started:
            # ``(`` starts a group, and ``@`` only hides the command's echo.
            if char == "(":
                parsed.add("subshell")
                groups += 1
            index += 1
            continue

        if char == ")" and groups:
            groups -= 1
            build.end_segment()
            index += 1
            continue

        if char in "|&<>\n":
            index = _operator(text, index, build, parsed)
            continue

        build.text(char)
        index += 1

    # cmd.exe closes an open quote at the end of the line.
    build.end_segment()


def _check_words(parsed: Parsed, variables: Mapping[str, str]) -> None:
    """Features that depend on a whole word, or on where the word stands."""
    windows = not parsed.posix
    for words in parsed.segments:
        rest = _skip_assignments(words)
        for place, word in enumerate(words):
            for piece in word.pieces:
                if piece.var is not None:
                    if lookup(variables, piece.var, windows=windows) is None:
                        parsed.add("variable")
                        if piece.var not in parsed.unset:
                            parsed.unset.append(piece.var)
                elif not piece.quoted:
                    if parsed.posix and _BRACE.search(piece.text):
                        parsed.add("brace")
                    if "**" in piece.text:
                        parsed.add("globstar")
            head = _tilde_part(word, prefix=place < len(words) - len(rest))
            if parsed.posix and head and head.startswith("~") and not re.match(r"~(/|$)", head):
                parsed.add("tilde-user")

        if not rest:
            # Only assignments. After ``&`` or ``;`` that is still a command.
            if len(parsed.segments) == 1 and parsed.plain:
                parsed.add("empty")
            continue
        first = rest[0]
        if first.bare:
            builtins = _BUILTINS if parsed.posix else _CMD_BUILTINS
            name = first.raw if parsed.posix else first.raw.casefold()
            if name in builtins:
                parsed.add("builtin")
        if _starts_a_shell(rest, variables):
            parsed.add("shell-program")
        program = real_program(rest, variables)
        if parsed.posix and program and any(
            piece.var is None and not piece.quoted and _GLOB_PROGRAM.search(piece.text)
            for piece in program[0].pieces
        ):
            parsed.add("glob-program")


def _tilde_part(word: Word, *, prefix: bool = False) -> str:
    """The unquoted start of the word. ``prefix``: it is an assignment before the program."""
    if not word.pieces or word.pieces[0].quoted or word.pieces[0].var is not None:
        return ""
    text = word.pieces[0].text
    if prefix:
        text = text.split("=", 1)[1]
    if len(word.pieces) > 1 and "/" not in text:
        # ``~"name"`` or ``~$NAME``: a shell leaves both alone.
        return ""
    return text


# Programs that start the program named after their own options: the options that
# take the next word, then how many words come before that program.
_LAUNCHERS: dict[str, tuple[frozenset[str], int]] = {
    "env": (frozenset({"-u", "--unset", "-C", "--chdir", "-a", "--argv0", "-P"}), 0),
    "timeout": (frozenset({"-k", "--kill-after", "-s", "--signal"}), 1),
    "nohup": (frozenset(), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "ionice": (frozenset({"-c", "--class", "-n", "--classdata"}), 0),
    "setsid": (frozenset(), 0),
    "stdbuf": (frozenset({"-i", "--input", "-o", "--output", "-e", "--error"}), 0),
    "time": (frozenset({"-f", "--format", "-o", "--output"}), 0),
    "chrt": (frozenset({"-T", "-P", "-D"}), 1),
    "taskset": (frozenset(), 1),
    "sudo": (frozenset("-C -D -g -h -p -R -r -T -t -U -u --chdir --group --host --prompt --user".split()), 0),
    "doas": (frozenset({"-C", "-u"}), 0),
    "xargs": (frozenset("-a -d -E -I -L -n -P -s --arg-file --delimiter --max-args --max-procs".split()), 0),
    "busybox": (frozenset(), 0),
    "toybox": (frozenset(), 0),
    "command": (frozenset(), 0),
    "exec": (frozenset({"-a"}), 0),
}


def real_program(words: list[Word], variables: Mapping[str, str]) -> list[Word]:
    """The words from the program that ends up running.

    Leaves out ``NAME=value`` prefixes and launchers such as ``env`` and ``timeout``.
    """
    return _launched(words, variables)[0]


def _launched(words: list[Word], variables: Mapping[str, str]) -> tuple[list[Word], bool]:
    """The words from the program that runs, and whether ``env -S`` makes that program out of one word."""
    rest = _skip_assignments(words)
    splits = False
    while rest and program_name(spelled(rest[0], variables)) in _LAUNCHERS:
        launcher = program_name(spelled(rest[0], variables))
        valued, before = _LAUNCHERS[launcher]
        index = 1
        while index < len(rest):
            text = spelled(rest[index], variables)
            # Only -i, -0 and -v can stand before the S. In ``-uPATHS`` it is part of a name.
            if launcher == "env" and re.match(r"-[i0v]*S|--s", text):
                # What follows the S is the text to split, not more options.
                splits = True
                index += 1
            elif _takes_next_word(text, valued):
                index += 2
            elif text.startswith("-") or is_assignment(rest[index]):
                index += 1
            else:
                break
        rest = rest[index + before:]
    return rest, splits


def _takes_next_word(option: str, valued: frozenset[str]) -> bool:
    """Whether the value of this option is the next word: ``-u NAME``, also as ``-iu NAME``."""
    if option in valued:
        return True
    if not re.fullmatch(r"-[A-Za-z0-9]{2,}", option):
        return False
    first = next((place for place, letter in enumerate(option) if f"-{letter}" in valued), None)
    return first == len(option) - 1


def spelled(word: Word, variables: Mapping[str, str]) -> str:
    """The word with its variables filled in, or as written when one is not known."""
    value = word.value(variables)
    return word.raw if value is None else value


def split_variables(words: list[Word], variables: Mapping[str, str]) -> list[Word]:
    """The words as a shell passes them on: an unquoted variable is split at its spaces.

    Only for a command that a shell runs. :func:`expand` never splits.
    """
    out: list[Word] = []
    for word in words:
        parts: list[list[Piece]] = [[]]
        for piece in word.pieces:
            value = None if piece.var is None or piece.quoted else lookup(variables, piece.var)
            if value is None or not re.search(r"\s", value):
                parts[-1].append(piece)
                continue
            for position, text in enumerate(re.split(r"\s+", value)):
                if position:
                    parts.append([])
                if text:
                    parts[-1].append(Piece(text))
        out.extend(Word(tuple(part)) for part in parts if part)
    return out


def _starts_a_shell(words: list[Word], variables: Mapping[str, str]) -> bool:
    """``sh -c``, ``cmd /c`` or a PowerShell command, also behind ``env`` or ``timeout``."""
    launched, splits = _launched(words, variables)
    if splits:
        return True
    rest = [spelled(word, variables) for word in launched]
    if not rest:
        return False
    name = program_name(rest[0])
    if name in _SHELLS:
        for token in rest[1:]:
            if token == "--command" or re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", token):
                return True
            if not token.startswith(("-", "+")):
                return False
        # A bare shell reads its commands from stdin.
        return True
    if name == "cmd":
        return True
    if name in _POWERSHELLS:
        return not any(token.casefold() in ("-file", "-f") for token in rest[1:])
    return False


def describe(parsed: Parsed) -> str:
    """The features a command uses, as one phrase."""
    labels = []
    for code in parsed.features:
        label = FEATURES[code][0]
        if code == "variable" and parsed.unset:
            shown = [f"${name}" if parsed.posix else f"%{name}%" for name in parsed.unset]
            label += f" ({', '.join(shown)})"
        labels.append(label)
    return ", ".join(labels)


def advice(parsed: Parsed) -> str:
    """How to write the same command without a shell."""
    tips: list[str] = []
    for code in parsed.features:
        tip = FEATURES[code][1]
        if tip not in tips:
            tips.append(tip)
    text = "; ".join(tips)
    return text[:1].upper() + text[1:] + "."


def expand(parsed: Parsed, variables: Mapping[str, str], *, workdir: str | None = None,
           home: str | None = None) -> Invocation:
    """Turn a plain command into arguments, doing the few things a shell did for it.

    Fills in the variables this call sets, a leading ``~`` and unquoted globs.
    A glob is read relative to ``workdir``, skips hidden files unless it starts
    with a dot, and stays as written when nothing matches, as in ``sh``. The text
    of a variable is never split into words or treated as a glob.
    """
    if not parsed.plain or len(parsed.segments) != 1:
        raise ValueError("the command needs a shell")
    home = home if home is not None else os.path.expanduser("~")
    words = parsed.segments[0]
    rest = _skip_assignments(words)
    assignments: dict[str, str] = {}
    for word in words[: len(words) - len(rest)]:
        name, value = _with_home(word, variables, home, prefix=True).split("=", 1)
        assignments[name] = value
    argv: list[str] = []
    for word in rest:
        argv.extend(_glob(word, variables, workdir, home))
    return Invocation(argv, assignments)


def _fill(piece: Piece, variables: Mapping[str, str]) -> str:
    if piece.var is None:
        return piece.text
    return lookup(variables, piece.var) or ""


def _with_home(word: Word, variables: Mapping[str, str], home: str, *, prefix: bool = False) -> str:
    text = "".join(_fill(piece, variables) for piece in word.pieces)
    if not _tilde_part(word, prefix=prefix).startswith("~"):
        return text
    if prefix:
        name, value = text.split("=", 1)
        return f"{name}={home}{value[1:]}"
    return home + text[1:]


def _glob(word: Word, variables: Mapping[str, str], workdir: str | None, home: str) -> list[str]:
    literal = _with_home(word, variables, home)
    if not any(p.var is None and not p.quoted and _GLOB.search(p.text) for p in word.pieces):
        return [literal]
    pattern = "".join(
        piece.text if piece.var is None and not piece.quoted else glob.escape(_fill(piece, variables))
        for piece in word.pieces
    )
    if _tilde_part(word).startswith("~"):
        pattern = glob.escape(home) + pattern[1:]
    try:
        found = sorted(glob.glob(pattern, root_dir=workdir))
    except (OSError, re.error):
        found = []
    return found or [literal]
