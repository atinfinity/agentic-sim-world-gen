"""Render an argparse parser as Markdown (docs/cli.md).

The text comes from the parser's own names, help strings and defaults, with no terminal-width wrapping,
so the output does not depend on the Python version (``format_help()`` does). All use of argparse's
private attributes (``_actions``, ``_SubParsersAction``) is in this file.
"""

from __future__ import annotations

import argparse

TITLE = "# CLI reference"
INTRO = (
    "Generated file: do not edit it. Change the help strings in `src/agentic_sim_world_gen/cli.py`, then run\n"
    "`python scripts/make_cli_reference.py`."
)


def intro_of(text: str) -> str:
    """The one paragraph under the title of an existing reference (the only part that differs by language)."""
    head = text.split("\n\n", 2)
    return head[1] if len(head) > 2 and head[0] == TITLE else INTRO


def _metavar(a: argparse.Action) -> str:
    if a.metavar:
        return str(a.metavar)
    if a.choices:
        return "{" + ",".join(str(c) for c in a.choices) + "}"
    return (a.dest or "").upper() if a.option_strings else (a.dest or "")


def _value(a: argparse.Action) -> str:
    """The value part of an argument: ``OUT``, ``Q [Q ...]``, ``[X ...]``; empty for flags."""
    if a.nargs == 0:
        return ""
    if isinstance(a.metavar, tuple):
        return " ".join(a.metavar)
    m = _metavar(a)
    if a.nargs in (None, 1):
        return m
    if a.nargs == "?":
        return f"[{m}]"
    if a.nargs == "*":
        return f"[{m} ...]"
    if a.nargs == "+":
        return f"{m} [{m} ...]"
    return " ".join([m] * int(a.nargs))


def _name(a: argparse.Action) -> str:
    return f"{a.option_strings[0]} {_value(a)}".strip() if a.option_strings else _value(a)


def _usage_part(a: argparse.Action) -> str:
    return f"[{_name(a)}]" if a.option_strings else _name(a)


def _default(a: argparse.Action) -> str | None:
    d = a.default
    if d is None or d is argparse.SUPPRESS or d is False or d == [] or a.nargs == 0:
        return None
    if isinstance(d, str) and not d:
        return None
    return str(d)


def _arguments(p: argparse.ArgumentParser) -> list[argparse.Action]:
    return [a for a in p._actions if not isinstance(a, (argparse._HelpAction, argparse._SubParsersAction))]


def _bullet(a: argparse.Action) -> str:
    line = f"- `{_name(a)}`"
    if a.option_strings[1:]:
        line = f"- `{', '.join(a.option_strings)}" + (f" {_value(a)}" if _value(a) else "") + "`"
    if a.help and a.help is not argparse.SUPPRESS:
        line += f" — {a.help}"
    d = _default(a)
    if d is not None:
        line += f" (default: `{d}`)"
    return line


def _section(prog: str, name: str, help_: str, p: argparse.ArgumentParser) -> list[str]:
    args = _arguments(p)
    out = [f"## {prog} {name}", ""]
    if help_:
        out += [help_, ""]
    usage = " ".join([f"{prog} {name}"] + [_usage_part(a) for a in args])
    out += ["```", usage, "```", ""]
    if args:
        out += [_bullet(a) for a in args] + [""]
    return out


def render(parser: argparse.ArgumentParser, intro: str = INTRO) -> str:
    out = [TITLE + "\n\n" + intro + "\n"]
    top = [a for a in _arguments(parser) if a.option_strings]
    if top:
        out += ["Options of every run:", ""] + [_bullet(a) for a in top] + [""]
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            helps = {c.dest: c.help or "" for c in a._choices_actions}
            for name, sp in a.choices.items():
                out += _section(parser.prog, name, helps.get(name, ""), sp)
    return "\n".join(out).rstrip("\n") + "\n"


def subcommands(parser: argparse.ArgumentParser) -> list[str]:
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            return list(a.choices)
    return []
