#!/usr/bin/env python3
"""Fail when the Home Assistant, OpenWrt and frontend views of a limit disagree.

The same names and limits are encoded three times: in the integration's
``const.py``, in the OpenWrt rpcd/ucode backend that enforces them, and in the
panel JavaScript that mirrors them for the browser. A silent drift rejects
valid networks on one side or accepts oversized ones on the other, so every
shared value is parsed statically and compared exactly.

Checked pairs and invariants:

* ``NAME_MAX_BYTES``, ``MAX_CLIENTS`` and ``MAX_NETWORKS`` against the ucode
  ``MAX_NAME``, ``MAX_CLIENTS`` and ``MAX_NETWORKS``.
* ``DEFAULT_NETWORK`` against the ucode ``DEFAULT`` literal.
* ``ID_RE`` against the ucode ``valid_id`` pattern and ``NETWORK_RE`` against
  ``valid_network``; only the anchors are normalised, the bodies must match.
  Python patterns must use ``\\A`` and ``\\Z``: Python's ``$`` also matches
  before a trailing newline, while JavaScript and ucode ``$`` does not.
* ``NAME_MAX_BYTES`` in the panel JavaScript must be declared and referenced by
  code, not only mentioned in a comment.
* ``ASSET_VERSION`` against the panel's ``./qr.js?v=`` cache-buster, and the
  panel module must import ``ASSET_VERSION`` from the integration constants and
  reference it in code.
* ``strings.json`` and ``translations/en.json`` must be byte identical.
* ``manifest.json`` must list ``domain``, then ``name``, then every remaining
  key in strict alphabetical order.

    python3 scripts/check_bounds_parity.py [--root PATH] [--quiet]

Exit code 0 means parity, 1 means a mismatch or a missing source file.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CONST_REL = "custom_components/edge_wifi/const.py"
UCODE_REL = "openwrt/files/usr/share/rpcd/ucode/edge-wifi"
PANEL_JS_REL = "custom_components/edge_wifi/frontend/edge-wifi-panel.js"
PANEL_PY_REL = "custom_components/edge_wifi/panel.py"
STRINGS_REL = "custom_components/edge_wifi/strings.json"
TRANSLATIONS_REL = "custom_components/edge_wifi/translations/en.json"
MANIFEST_REL = "custom_components/edge_wifi/manifest.json"

CONST_VERSION = "ASSET_VERSION"

# Python constant -> ucode constant, all plain integers.
NUMERIC_PAIRS = (
    ("NAME_MAX_BYTES", "MAX_NAME"),
    ("MAX_CLIENTS", "MAX_CLIENTS"),
    ("MAX_NETWORKS", "MAX_NETWORKS"),
)

# Python constant -> ucode name of the equivalent regular expression.
REGEX_PAIRS = (
    ("ID_RE", "valid_id"),
    ("NETWORK_RE", "valid_network"),
)

# JavaScript byte-limit constants, most specific first.
JS_NAME_LIMITS = ("NAME_MAX_BYTES", "NAME_MAX", "MAX_NAME_BYTES", "MAX_NAME")

ASSET_REFERENCE = re.compile(r"\./qr\.js\?v=")

PYTHON_ANCHOR_START = "\\A"
PYTHON_ANCHOR_END = "\\Z"


def constant_value(node: ast.expr) -> tuple[str, object] | None:
    """Classify a module-level constant without executing the module."""
    if isinstance(node, ast.Call):
        function = node.func
        name = function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")
        if name != "compile" or not node.args:
            return None
        argument = node.args[0]
        if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
            return "regex", argument.value
        return None
    try:
        value = ast.literal_eval(node)
    except ValueError, TypeError, SyntaxError, RecursionError:
        return None
    if isinstance(value, bool):
        return "literal", value
    if isinstance(value, int):
        return "int", value
    if isinstance(value, str):
        return "str", value
    return "literal", value


def read_const(path: Path) -> dict[str, tuple[str, object]]:
    """Module-level constants, including ``re.compile`` patterns."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    values: dict[str, tuple[str, object]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [target.id for target in node.targets if isinstance(target, ast.Name)]
            value_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
            value_node = node.value
        else:
            continue
        if value_node is None:
            continue
        parsed = constant_value(value_node)
        if parsed is None:
            continue
        for target in targets:
            values[target] = parsed
    return values


class UcodeLiteral:
    """A small parser for ucode literal values: objects, arrays and scalars."""

    def __init__(self, text: str, index: int) -> None:
        self.text = text
        self.index = index

    def peek(self) -> str:
        return self.text[self.index : self.index + 1]

    def skip_space(self) -> None:
        while self.index < len(self.text) and self.text[self.index].isspace():
            self.index += 1

    def parse(self) -> object:
        self.skip_space()
        char = self.peek()
        if char == "{":
            return self.parse_object()
        if char == "[":
            return self.parse_array()
        if char in "\"'`":
            return self.parse_string()
        if char == "-" or char.isdigit():
            return self.parse_number()
        return self.parse_word()

    def parse_object(self) -> dict[str, object]:
        self.index += 1
        result: dict[str, object] = {}
        while True:
            self.skip_space()
            if self.peek() == "}":
                self.index += 1
                return result
            key = self.parse_key()
            self.skip_space()
            if self.peek() != ":":
                raise ValueError("expected ':' in an object literal")
            self.index += 1
            result[key] = self.parse()
            self.skip_space()
            if self.peek() == ",":
                self.index += 1
                continue
            if self.peek() == "}":
                self.index += 1
                return result
            raise ValueError("unterminated object literal")

    def parse_array(self) -> list[object]:
        self.index += 1
        result: list[object] = []
        while True:
            self.skip_space()
            if self.peek() == "]":
                self.index += 1
                return result
            result.append(self.parse())
            self.skip_space()
            if self.peek() == ",":
                self.index += 1
                continue
            if self.peek() == "]":
                self.index += 1
                return result
            raise ValueError("unterminated array literal")

    def parse_key(self) -> str:
        self.skip_space()
        char = self.peek()
        if char in "\"'`":
            return self.parse_string()
        match = re.compile(r"[A-Za-z_$][\w$]*").match(self.text, self.index)
        if match is None:
            raise ValueError("unsupported object key")
        self.index = match.end()
        return match.group(0)

    def parse_string(self) -> str:
        quote = self.text[self.index]
        self.index += 1
        pieces: list[str] = []
        while self.index < len(self.text):
            char = self.text[self.index]
            if char == "\\":
                escaped = self.text[self.index + 1 : self.index + 2]
                pieces.append({"n": "\n", "t": "\t", "r": "\r"}.get(escaped, escaped))
                self.index += 2
                continue
            if char == quote:
                self.index += 1
                return "".join(pieces)
            pieces.append(char)
            self.index += 1
        raise ValueError("unterminated string literal")

    def parse_number(self) -> int | float:
        match = re.compile(r"-?\d+(?:\.\d+)?").match(self.text, self.index)
        if match is None:
            raise ValueError("unsupported number")
        self.index = match.end()
        literal = match.group(0)
        return int(literal) if "." not in literal else float(literal)

    def parse_word(self) -> object:
        match = re.compile(r"[A-Za-z_$][\w$]*").match(self.text, self.index)
        if match is None:
            raise ValueError("unsupported literal")
        self.index = match.end()
        word = match.group(0)
        if word == "true":
            return True
        if word == "false":
            return False
        if word in {"null", "nil"}:
            return None
        raise ValueError(f"identifier {word} is not a literal")


def ucode_value(text: str, name: str) -> object | None:
    """The literal assigned to ``name`` in ucode source, if it is a literal."""
    match = re.compile(rf"(?<![\w$.]){re.escape(name)}\s*=\s*").search(text)
    if match is None:
        return None
    try:
        return UcodeLiteral(text, match.end()).parse()
    except ValueError:
        return None


def ucode_number(text: str, name: str) -> int | None:
    match = re.compile(rf"(?<![\w$.]){re.escape(name)}\s*=\s*(\d+)\s*[;,\n]").search(text)
    return int(match.group(1)) if match is not None else None


def read_regex_literal(source: str) -> str | None:
    """The body of a JavaScript regex literal starting at ``source[0]``."""
    if not source.startswith("/"):
        return None
    index = 1
    body: list[str] = []
    in_class = False
    while index < len(source):
        char = source[index]
        if char == "\\" and index + 1 < len(source):
            body.append(char)
            body.append(source[index + 1])
            index += 2
            continue
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "/" and not in_class:
            return "".join(body)
        body.append(char)
        index += 1
    return None


def ucode_regex(text: str, name: str) -> str | None:
    """The pattern of ``name``, whether it is a literal, a string or a function."""
    position = text.find(name)
    while position >= 0:
        tail = text[position + len(name) : position + len(name) + 400]
        stripped = tail.lstrip()
        if stripped.startswith("="):
            stripped = stripped[1:].lstrip()
        direct = read_regex_literal(stripped)
        if direct is not None:
            return direct
        if stripped.startswith(('"', "'")):
            quote = stripped[0]
            end = stripped.find(quote, 1)
            if end > 0:
                return stripped[1:end]
        embedded = re.compile(r"(?<![\w/])/(?![/\\*])").search(tail)
        if embedded is not None:
            found = read_regex_literal(tail[embedded.start() :])
            if found is not None:
                return found
        position = text.find(name, position + 1)
    return None


def normalise_regex(source: str, *, python: bool = False) -> str:
    """The pattern body without anchors; only the anchors are syntax, not meaning.

    Python patterns must use ``\\A`` and ``\\Z``: Python's ``$`` also matches
    before a trailing newline, while JavaScript and ucode ``$`` does not, so a
    shared ``^...$`` body would accept ``"abc\\n"`` on the Python side only.
    """
    source = source.strip()
    if python:
        if not source.startswith(PYTHON_ANCHOR_START) or not source.endswith(PYTHON_ANCHOR_END):
            raise ValueError(
                "must be anchored with \\A and \\Z; Python's $ also matches before a "
                "trailing newline"
            )
        return source[len(PYTHON_ANCHOR_START) : -len(PYTHON_ANCHOR_END)]
    source = re.sub(r"^(?:\\A|\^)", "", source)
    return re.sub(r"(?:\\Z|\$)$", "", source)


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, default=repr)


def read_text(root: Path, relative: str, errors: list[str]) -> str | None:
    path = root / relative
    if not path.is_file():
        errors.append(f"{relative} is missing")
        return None
    return path.read_text(encoding="utf-8")


def compare_numbers(
    consts: dict[str, tuple[str, object]],
    ucode_text: str,
    errors: list[str],
    verified: list[str],
) -> None:
    for python_name, ucode_name in NUMERIC_PAIRS:
        value = consts.get(python_name)
        if value is None or value[0] != "int":
            errors.append(f"{CONST_REL} does not define {python_name} as an integer")
            continue
        limit = ucode_number(ucode_text, ucode_name)
        if limit is None:
            errors.append(f"{UCODE_REL} does not define {ucode_name} as an integer")
            continue
        if limit != value[1]:
            errors.append(
                f"{python_name}: {CONST_REL} {value[1]} != {UCODE_REL} {ucode_name} {limit}"
            )
            continue
        verified.append(f"{python_name:<18} {value[1]:<6} {UCODE_REL}::{ucode_name}")


def compare_defaults(
    consts: dict[str, tuple[str, object]],
    ucode_text: str,
    errors: list[str],
    verified: list[str],
) -> None:
    python_value = consts.get("DEFAULT_NETWORK")
    if python_value is None or python_value[0] not in {"literal", "str", "int"}:
        errors.append(f"{CONST_REL} does not define DEFAULT_NETWORK as a literal")
        return
    ucode_literal = ucode_value(ucode_text, "DEFAULT")
    if ucode_literal is None:
        errors.append(f"{UCODE_REL} does not define DEFAULT as a literal")
        return
    if canonical(ucode_literal) != canonical(python_value[1]):
        errors.append(
            f"DEFAULT_NETWORK: {CONST_REL} {canonical(python_value[1])} "
            f"!= {UCODE_REL} DEFAULT {canonical(ucode_literal)}"
        )
        return
    verified.append(f"{'DEFAULT_NETWORK':<18} {canonical(python_value[1]):<6} {UCODE_REL}::DEFAULT")


def compare_regexes(
    consts: dict[str, tuple[str, object]],
    ucode_text: str,
    errors: list[str],
    verified: list[str],
) -> None:
    for python_name, ucode_name in REGEX_PAIRS:
        value = consts.get(python_name)
        if value is None or value[0] != "regex":
            errors.append(f"{CONST_REL} does not define {python_name} as a compiled pattern")
            continue
        ucode_source = ucode_regex(ucode_text, ucode_name)
        if ucode_source is None:
            errors.append(f"{UCODE_REL} does not define {ucode_name} as a pattern")
            continue
        try:
            python_source = normalise_regex(str(value[1]), python=True)
        except ValueError as error:
            errors.append(f"{python_name}: {CONST_REL} {error}")
            continue
        if normalise_regex(ucode_source) != python_source:
            errors.append(
                f"{python_name}: {CONST_REL} {python_source!r} "
                f"!= {UCODE_REL} {ucode_name} {normalise_regex(ucode_source)!r}"
            )
            continue
        verified.append(f"{python_name:<18} {python_source:<6} {UCODE_REL}::{ucode_name}")


def _skip_quoted(source: str, index: int) -> int:
    """Index just past the string literal that starts at ``index``."""
    quote = source[index]
    index += 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return index


def _skip_comment(source: str, index: int) -> int:
    """Index just past the comment that starts at ``index``, or the end."""
    if source.startswith("//", index):
        end = source.find("\n", index + 2)
        return len(source) if end < 0 else end
    if source.startswith("/*", index):
        end = source.find("*/", index + 2)
        return len(source) if end < 0 else end + 2
    return index


def _copy_template_expression(source: str, index: int, out: list[str]) -> int:
    """Copy one ``${...}`` expression, dropping nested string text."""
    depth = 0
    while index < len(source):
        char = source[index]
        if char == "/" and (source.startswith("//", index) or source.startswith("/*", index)):
            index = _skip_comment(source, index)
            out.append(" ")
            continue
        if char in "'\"":
            index = _skip_quoted(source, index)
            out.append(" ")
            continue
        if char == "`":
            index = _copy_template_body(source, index, out)
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            if depth == 0:
                return index + 1
            depth -= 1
        out.append(char)
        index += 1
    return index


def _copy_template_body(source: str, index: int, out: list[str]) -> int:
    """Copy the expressions of a template literal and drop its literal text."""
    index += 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "`":
            return index + 1
        if char == "$" and source.startswith("{", index + 1):
            index = _copy_template_expression(source, index + 2, out)
            continue
        index += 1
    return index


def javascript_code(source: str) -> str:
    """JavaScript with comments and string text removed, keeping real code.

    There is no parser here, so this scanner blanks comments and literals while
    preserving template expressions such as ``${NAME_MAX_BYTES}`` that are code
    references rather than prose.
    """
    out: list[str] = []
    index = 0
    while index < len(source):
        char = source[index]
        if char == "/" and (source.startswith("//", index) or source.startswith("/*", index)):
            index = _skip_comment(source, index)
            out.append(" ")
            continue
        if char in "'\"":
            index = _skip_quoted(source, index)
            out.append(" ")
            continue
        if char == "`":
            index = _copy_template_body(source, index, out)
            continue
        out.append(char)
        index += 1
    return "".join(out)


def check_frontend(
    consts: dict[str, tuple[str, object]],
    root: Path,
    errors: list[str],
    verified: list[str],
) -> None:
    name_value = consts.get("NAME_MAX_BYTES")
    if name_value is None or name_value[0] != "int":
        errors.append(f"{CONST_REL} does not define NAME_MAX_BYTES as an integer")
        name_limit = None
    else:
        name_limit = name_value[1]

    script = read_text(root, PANEL_JS_REL, errors)
    if script is None:
        return
    code = javascript_code(script)

    found_limit: int | None = None
    found_name = ""
    for candidate in JS_NAME_LIMITS:
        match = re.compile(rf"\b{re.escape(candidate)}\s*=\s*(\d+)\b").search(code)
        if match is not None:
            found_limit, found_name = int(match.group(1)), candidate
            break
    if found_limit is None:
        limit_hint = (
            f"const NAME_MAX_BYTES = {name_limit};"
            if name_limit is not None
            else ("const NAME_MAX_BYTES = <limit>;")
        )
        errors.append(
            f"{PANEL_JS_REL} does not define a byte-limit constant; add "
            f"`{limit_hint}` and use it for the name checks"
        )
    elif name_limit is not None and found_limit != name_limit:
        errors.append(f"NAME_MAX_BYTES: {CONST_REL} {name_limit} != {PANEL_JS_REL} {found_limit}")
    elif len(re.findall(rf"\b{re.escape(found_name)}\b", code)) < 2:
        errors.append(f"{PANEL_JS_REL} declares {found_name} but never uses it in code")
    else:
        verified.append(f"NAME_MAX_BYTES      {found_limit:<6} {PANEL_JS_REL}::{found_name}")

    asset = consts.get(CONST_VERSION)
    if asset is None or asset[0] not in {"str", "int"}:
        errors.append(f"{CONST_REL} does not define {CONST_VERSION} as a string or integer")
        return
    asset_text = str(asset[1])
    reference_found = False
    for number, line in enumerate(script.splitlines(), start=1):
        if not ASSET_REFERENCE.search(line):
            continue
        reference_found = True
        if CONST_VERSION in line:
            verified.append(f"{CONST_VERSION:<18} {asset_text:<6} {PANEL_JS_REL}:{number}")
            continue
        literal = re.compile(r"\./qr\.js\?v=(?P<version>[^\"'`&)\s]+)").search(line)
        if literal is not None and literal.group("version") == asset_text:
            verified.append(f"{CONST_VERSION:<18} {asset_text:<6} {PANEL_JS_REL}:{number}")
            continue
        errors.append(f"{PANEL_JS_REL}:{number} does not version ./qr.js with {CONST_VERSION}")
    if not reference_found:
        errors.append(f"{PANEL_JS_REL} never references ./qr.js?v=")


def check_panel_module(root: Path, errors: list[str], verified: list[str]) -> None:
    source = read_text(root, PANEL_PY_REL, errors)
    if source is None:
        return
    tree = ast.parse(source)
    imported = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = node.module or ""
        if not module.endswith("const"):
            continue
        if any(alias.name == CONST_VERSION for alias in node.names):
            imported = True
            break
    if not imported:
        errors.append(f"{PANEL_PY_REL} does not import {CONST_VERSION} from .const")
        return
    referenced = any(
        (isinstance(node, ast.Name) and node.id == CONST_VERSION and isinstance(node.ctx, ast.Load))
        or (isinstance(node, ast.Attribute) and node.attr == CONST_VERSION)
        for node in ast.walk(tree)
    )
    if not referenced:
        errors.append(f"{PANEL_PY_REL} imports {CONST_VERSION} but never references it in code")
        return
    verified.append(f"{CONST_VERSION:<18} {'used':<6} {PANEL_PY_REL} (imported and referenced)")


def check_translations(root: Path, errors: list[str], verified: list[str]) -> None:
    strings = root / STRINGS_REL
    translation = root / TRANSLATIONS_REL
    if not strings.is_file():
        errors.append(f"{STRINGS_REL} is missing")
        return
    if not translation.is_file():
        errors.append(f"{TRANSLATIONS_REL} is missing")
        return
    if strings.read_bytes() != translation.read_bytes():
        errors.append(f"{TRANSLATIONS_REL} must match {STRINGS_REL} byte for byte")
        return
    verified.append(f"{'translations':<18} {'ok':<6} {TRANSLATIONS_REL} == {STRINGS_REL}")


def check_manifest(root: Path, errors: list[str], verified: list[str]) -> None:
    source = read_text(root, MANIFEST_REL, errors)
    if source is None:
        return
    try:
        manifest = json.loads(source)
    except ValueError as error:
        errors.append(f"{MANIFEST_REL} is not valid JSON: {error}")
        return
    if not isinstance(manifest, dict):
        errors.append(f"{MANIFEST_REL} is not a JSON object")
        return
    keys = list(manifest)
    expected = ["domain", "name"]
    if keys[:2] != expected:
        errors.append(f"{MANIFEST_REL} must start with {expected}, found {keys[:2]}")
        return
    remainder = keys[2:]
    if remainder != sorted(remainder):
        errors.append(
            f"{MANIFEST_REL} keys after domain and name are not alphabetical: {remainder}"
        )
        return
    verified.append(f"{'manifest':<18} {'ok':<6} {MANIFEST_REL} key order")


def check(root: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    verified: list[str] = []
    const_source = read_text(root, CONST_REL, errors)
    ucode_text = read_text(root, UCODE_REL, errors)

    consts: dict[str, tuple[str, object]] = {}
    if const_source is not None:
        try:
            consts = read_const(root / CONST_REL)
        except SyntaxError as error:
            errors.append(f"{CONST_REL} is not valid Python: {error}")

    if ucode_text is not None:
        compare_numbers(consts, ucode_text, errors, verified)
        compare_defaults(consts, ucode_text, errors, verified)
        compare_regexes(consts, ucode_text, errors, verified)

    check_frontend(consts, root, errors, verified)
    check_panel_module(root, errors, verified)
    check_translations(root, errors, verified)
    check_manifest(root, errors, verified)
    return errors, verified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare HA, OpenWrt and frontend bounds.")
    parser.add_argument(
        "--root", default=None, help="repository root to inspect (default: this checkout)"
    )
    parser.add_argument("--quiet", action="store_true", help="print only mismatches and the result")
    arguments = parser.parse_args(argv)
    root = Path(arguments.root).resolve() if arguments.root else ROOT

    errors, verified = check(root)
    if not arguments.quiet:
        for line in verified:
            print(f"  {line}")
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        print(f"Bounds parity failed: {len(errors)} problem(s).", file=sys.stderr)
        return 1
    print(
        f"Bounds parity holds: {len(verified)} value(s) agree across "
        f"{CONST_REL}, {UCODE_REL} and the frontend."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
