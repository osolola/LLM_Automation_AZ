"""Stage 1: deterministic parser for DeltaV FHX exports.

FHX is DeltaV's native configuration export: UTF-16 text made of nested
blocks of the form::

    KEYWORD ATTR="value" ATTR=value
    {
      PROPERTY="value"
      PROPERTY= { X=1 Y=2 }
      CHILD_KEYWORD NAME="..." { ... }
    }

Strings use ``""`` to escape a quote, long strings are split into adjacent
literals (``"abc" "def"``), and ``/* ... */`` comments can appear anywhere
outside strings (including commented-out blocks).

The parser works in two layers:

1. :func:`parse_fhx_tree` - a generic tokenizer + recursive-descent parser that
   turns any FHX file into a tree of :class:`FhxNode`. It knows nothing about
   DeltaV semantics, so it handles any module type.
2. :class:`FhxModuleExtractor` - walks the tree for one module class and builds
   the spec structure (header, parameters, alarms, function blocks, module
   blocks, SFC command blocks, command table) plus LLM-sized *sections*.

Run directly to parse a file without any LLM::

    python -m src.ingest.fhx_parser data/input/MY_EM_CLASS.fhx
"""

from __future__ import annotations

import argparse
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.ingest.parser_defaults import (
    KNOWN_OPTION_SETS,
    MAX_SECTION_CHARS,
    PARAMETER_BATCH_SIZE,
    SYSTEM_PARAMETER_DEFAULTS,
)
from src.utils import chunked, read_text_auto, safe_filename, setup_logging, write_json

OUTPUT_DIR = Path("data/extracted")

logger = logging.getLogger(__name__)

# =============================================================================
# Layer 1: generic FHX tree
# =============================================================================

_TOKEN_RE = re.compile(
    r"""
      (?P<ws>\s+)
    | (?P<comment>/\*.*?\*/)
    | (?P<string>"(?:[^"]|"")*")
    | (?P<punct>[{}=])
    | (?P<word>(?:[^\s={}"/]|/(?!\*))+)
    """,
    re.DOTALL | re.VERBOSE,
)


@dataclass
class Token:
    """A lexical token. ``kind`` is one of ``S`` (string), ``W`` (word), ``{``, ``}``, ``=``."""

    kind: str
    value: str
    line: int


def tokenize(text: str) -> list[Token]:
    """Split FHX text into tokens, dropping whitespace and comments.

    Args:
        text: Decoded FHX text.

    Returns:
        Token list with 1-based line numbers.
    """
    tokens: list[Token] = []
    line = 1
    pos = 0
    for m in _TOKEN_RE.finditer(text):
        if m.start() != pos:  # unmatched char (e.g. an unterminated string) - skip it
            logger.debug("Skipping unrecognized text at line %d", line)
        kind = m.lastgroup
        tok = m.group(0)
        if kind == "string":
            tokens.append(Token("S", tok[1:-1].replace('""', '"'), line))
        elif kind == "punct":
            tokens.append(Token(tok, tok, line))
        elif kind == "word":
            tokens.append(Token("W", tok, line))
        line += tok.count("\n")
        pos = m.end()
    return tokens


@dataclass
class FhxNode:
    """A keyword block in an FHX file.

    Attributes:
        keyword: Block keyword, e.g. ``MODULE_CLASS`` or ``ATTRIBUTE_INSTANCE``.
        attrs: Header attributes written before the ``{`` (``NAME``, ``TYPE``...).
        props: ``KEY=value`` properties inside the body. Values are ``str``,
            ``dict`` (inline ``{ ... }`` structs) or ``list`` when a key repeats.
        children: Nested keyword blocks.
        line: Line number of the keyword in the source file.
    """

    keyword: str
    attrs: dict[str, Any] = field(default_factory=dict)
    props: dict[str, Any] = field(default_factory=dict)
    children: list[FhxNode] = field(default_factory=list)
    line: int = 0

    @property
    def name(self) -> str:
        """The block's ``NAME`` attribute (empty string if absent)."""
        return str(self.attrs.get("NAME", self.props.get("NAME", "")))

    def get(self, key: str, default: Any = "") -> Any:
        """Look up a property, falling back to header attributes.

        Args:
            key: Property name.
            default: Value returned when missing.

        Returns:
            The property value.
        """
        if key in self.props:
            return self.props[key]
        return self.attrs.get(key, default)

    def find(self, keyword: str, name: str | None = None) -> FhxNode | None:
        """Return the first direct child with ``keyword`` (and ``name`` if given)."""
        for child in self.children:
            if child.keyword == keyword and (name is None or child.name == name):
                return child
        return None

    def find_all(self, keyword: str) -> list[FhxNode]:
        """Return all direct children with ``keyword``."""
        return [c for c in self.children if c.keyword == keyword]

    def walk(self) -> Iterator[FhxNode]:
        """Yield this node and all descendants depth-first."""
        yield self
        for child in self.children:
            yield from child.walk()


class _TreeBuilder:
    """Recursive-descent parser over a token list. Tolerant of truncated input."""

    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.i = 0
        self.unclosed_blocks = 0

    def _peek(self, offset: int = 0) -> Token | None:
        j = self.i + offset
        return self.tokens[j] if j < len(self.tokens) else None

    def _next(self) -> Token:
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def _value(self) -> Any:
        tok = self._peek()
        if tok is None:
            return ""
        self.i += 1
        if tok.kind == "{":
            struct: dict[str, Any] = {}
            while (nxt := self._peek()) is not None and nxt.kind != "}":
                key = self._next().value
                if (eq := self._peek()) is not None and eq.kind == "=":
                    self.i += 1
                    struct[key] = self._value()
                else:
                    struct.setdefault("_flags", []).append(key)
            if self._peek() is not None:
                self.i += 1  # consume '}'
            return struct
        if tok.kind == "S":
            value = tok.value
            while (nxt := self._peek()) is not None and nxt.kind == "S":  # split literal
                value += self._next().value
            return value
        return tok.value

    def parse_body(self, closing: bool) -> tuple[dict[str, Any], list[FhxNode]]:
        """Parse properties and child blocks until ``}`` (or EOF at top level)."""
        props: dict[str, Any] = {}
        repeated: set[str] = set()
        children: list[FhxNode] = []
        while (tok := self._peek()) is not None:
            if tok.kind == "}":
                self.i += 1
                if closing:
                    break
                logger.warning("Unbalanced '}' at line %d ignored", tok.line)
                continue
            if tok.kind != "W":
                logger.debug("Unexpected token %r at line %d", tok.value, tok.line)
                self.i += 1
                continue
            self.i += 1
            nxt = self._peek()
            if nxt is not None and nxt.kind == "=":
                self.i += 1
                value = self._value()
                if tok.value in props:
                    if tok.value not in repeated:
                        props[tok.value] = [props[tok.value]]
                        repeated.add(tok.value)
                    props[tok.value].append(value)
                else:
                    props[tok.value] = value
                continue
            node = FhxNode(keyword=tok.value, line=tok.line)
            while (h := self._peek()) is not None:
                after = self._peek(1)
                if h.kind == "W" and after is not None and after.kind == "=":
                    self.i += 2
                    node.attrs[h.value] = self._value()
                elif h.kind == "{":
                    self.i += 1
                    node.props, node.children = self.parse_body(closing=True)
                    break
                else:
                    break  # block without a body
            children.append(node)
        else:
            if closing:  # reached EOF inside a block
                self.unclosed_blocks += 1
        return props, children


def parse_fhx_tree(text: str) -> list[FhxNode]:
    """Parse FHX text into a list of top-level :class:`FhxNode` blocks.

    Args:
        text: Decoded FHX text.

    Returns:
        Top-level blocks (SCHEMA, ENUMERATION_SET, FUNCTION_BLOCK_DEFINITION, MODULE_CLASS, ...).
    """
    builder = _TreeBuilder(tokenize(text))
    _, nodes = builder.parse_body(closing=False)
    if builder.unclosed_blocks:
        logger.warning("File ended inside %d open block(s) - export may be truncated; results may be incomplete",
                       builder.unclosed_blocks)
    return nodes


_GRAPHIC_KEYWORDS: frozenset[str] = frozenset(
    {"GRAPHICS", "BOX_GRAPHIC", "TEXT_GRAPHIC", "WIRE", "SEGMENT", "CATEGORY", "EXPOSED_PARAMETER"}
)
_GRAPHIC_PROPS: frozenset[str] = frozenset({"RECTANGLE", "POSITION", "ORIGIN", "END", "ID", "HELP_ID"})


def _quote(value: Any) -> str:
    if isinstance(value, dict):
        inner = " ".join(f"{k}={_quote(v)}" for k, v in value.items() if k != "_flags")
        return "{ " + inner + " }"
    if isinstance(value, list):
        return " ".join(_quote(v) for v in value)
    s = str(value)
    if re.fullmatch(r"[A-Za-z0-9_.\-+$]+", s):
        return s
    return '"' + s.replace('"', '""') + '"'


def render_fhx(node: FhxNode, indent: int = 0, skip_children: frozenset[str] = frozenset()) -> str:
    """Re-serialize a node as compact FHX, dropping graphics/layout noise.

    This is what the LLM sees as "raw source" for a section.

    Args:
        node: Node to render.
        indent: Indent level.
        skip_children: Extra child keywords to omit.

    Returns:
        FHX-like text.
    """
    pad = "  " * indent
    header = " ".join([node.keyword] + [f"{k}={_quote(v)}" for k, v in node.attrs.items() if k not in ("user", "time")])
    lines = [pad + header]
    body: list[str] = []
    for key, value in node.props.items():
        if key in _GRAPHIC_PROPS:
            continue
        values = value if isinstance(value, list) else [value]
        body.extend(f"{pad}  {key}={_quote(v)}" for v in values)
    for child in node.children:
        if child.keyword in _GRAPHIC_KEYWORDS or child.keyword in skip_children:
            continue
        body.append(render_fhx(child, indent + 1, skip_children))
    if body:
        lines += [pad + "{"] + body + [pad + "}"]
    return "\n".join(lines)


# =============================================================================
# Layer 2: DeltaV semantics
# =============================================================================

TYPE_NAMES: dict[str, str] = {
    "BOOLEAN": "Boolean",
    "FLOAT": "Floating point",
    "UNICODE_STRING": "String",
    "ASCII_STRING": "String",
    "ENUMERATION_VALUE": "Named Set",
    "BIT_ENUMERATION": "Option bitstring",
    "INT8": "8 bit signed integer",
    "INT16": "16 bit signed integer",
    "INT32": "32 bit signed integer",
    "UINT8": "8 bit unsigned integer",
    "UINT16": "16 bit unsigned integer",
    "UINT32": "32 bit unsigned integer",
    "INT": "Integer",
    "UINT": "Unsigned integer",
    "INTERNAL_REFERENCE": "Internal reference",
    "EXTERNAL_REFERENCE": "External reference",
    "DYNAMIC_REFERENCE": "Dynamic reference",
    "BOOLEAN_WITH_STATUS": "Boolean with status",
    "DISCRETE_WITH_STATUS": "Discrete with status",
    "FLOAT_WITH_STATUS": "Floating point with status",
    "MODE": "Mode",
    "EVENT": "Alarm",
    "EXPRESSION": "Expression",
    "CONDITION": "Condition",
    "ASSIGN": "Assignment",
}

CONNECTION_NAMES: dict[str, str] = {
    "INPUT": "Input",
    "OUTPUT": "Output",
    "INTERNAL_SOURCE": "Internal read only",
    "INTERNAL_SINK": "Internal write only",
}

ALGORITHM_NAMES: dict[str, str] = {
    "COMMAND_DRIVEN_ALGORITHM": "Command Driven",
    "STATE_DRIVEN_ALGORITHM": "State Driven",
    "FBD_ALGORITHM": "FBD",
    "SFC_ALGORITHM": "SFC",
}

OWNERSHIP_NAMES: dict[str, str] = {"OWNED": "Private", "SHARED": "Shared"}

_MODULE_KEYWORDS: tuple[str, ...] = ("MODULE_CLASS", "MODULE_INSTANCE", "MODULE_TEMPLATE")


def fhx_bool(value: Any, default: bool = False) -> bool:
    """Convert an FHX ``T``/``F`` flag to ``bool``."""
    if value in (None, ""):
        return default
    return str(value).strip().upper() in ("T", "TRUE", "YES", "1")


def _fmt_scalar(value: Any) -> str:
    if isinstance(value, dict):
        return "; ".join(f"{k}={_fmt_scalar(v)}" for k, v in value.items() if k != "_flags")
    s = str(value)
    return {"T": "True", "F": "False"}.get(s, s)


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def format_minutes(minutes: Any) -> str:
    """Format a minute count the way DeltaV prints shelving timeouts.

    Args:
        minutes: Minutes (e.g. ``1438560``).

    Returns:
        e.g. ``"999 Days 0 Hours 0 Minutes"``.
    """
    total = _to_int(minutes)
    days, rem = divmod(total, 1440)
    hours, mins = divmod(rem, 60)
    return f"{days} Days {hours} Hours {mins} Minutes"


def param_sort_key(name: str) -> str:
    """Sort key matching DeltaV's printout order (``_`` sorts before letters)."""
    return name.upper().replace("_", " ")


@dataclass
class ValueInfo:
    """Interpretation of an ``ATTRIBUTE_INSTANCE``'s ``VALUE`` block."""

    kind: str  # scalar | named_set | bitstring | expression | reference | alarm | struct | none
    value: str = ""
    named_set: dict[str, str] | None = None
    bitstring_set: str | None = None
    bitstring_flags: list[dict[str, Any]] | None = None
    expression: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def interpret_value(instance: FhxNode | None) -> ValueInfo:
    """Interpret the ``VALUE`` block of an ``ATTRIBUTE_INSTANCE``.

    Handles scalars (``CV``), named sets (``SET``/``STRING_VALUE``), option
    bitstrings (``ENUM_SET`` + ``OPTIONn``), expressions, references, alarms
    and struct values (modes, actions...).

    Args:
        instance: The ATTRIBUTE_INSTANCE node, or ``None``.

    Returns:
        A :class:`ValueInfo`.
    """
    if instance is None:
        return ValueInfo(kind="none")
    vnode = instance.find("VALUE")
    props: dict[str, Any] = dict(vnode.props) if vnode else {}
    if not props and isinstance(instance.props.get("VALUE"), dict):
        props = instance.props["VALUE"]
    if not props:
        return ValueInfo(kind="none")
    if "PRIORITY_NAME" in props or "ATYP" in props:
        return ValueInfo(kind="alarm", raw=props)
    if "SET" in props:
        return ValueInfo(
            kind="named_set",
            named_set={"set_name": str(props["SET"]), "named_value": str(props.get("STRING_VALUE", ""))},
            raw=props,
        )
    if "ENUM_SET" in props:
        set_name = str(props["ENUM_SET"])
        names = KNOWN_OPTION_SETS.get(set_name, {})
        set_bits = {int(k[6:]) for k, v in props.items() if re.fullmatch(r"OPTION\d+", k) and fhx_bool(v)}
        if names:
            flags = [{"flag_name": names[b], "value": b in set_bits} for b in sorted(names)]
            flags += [{"flag_name": f"OPTION{b}", "value": True} for b in sorted(set_bits - set(names))]
        else:
            flags = [{"flag_name": f"OPTION{b}", "value": True} for b in sorted(set_bits)]
        return ValueInfo(kind="bitstring", bitstring_set=set_name, bitstring_flags=flags, raw=props)
    if "EXPRESSION" in props:
        return ValueInfo(kind="expression", expression=str(props["EXPRESSION"]), raw=props)
    if "REF" in props:
        return ValueInfo(kind="reference", value=str(props["REF"]), raw=props)
    if "CV" in props:
        return ValueInfo(kind="scalar", value=_fmt_scalar(props["CV"]), raw=props)
    return ValueInfo(kind="struct", value=_fmt_scalar(props), raw=props)


def _inferred_type(info: ValueInfo) -> str:
    """Guess a parameter type for system parameters that have no ATTRIBUTE declaration."""
    if info.kind == "named_set":
        return "Named Set"
    if info.kind == "bitstring":
        return "Option bitstring"
    if info.kind == "expression":
        return "Expression"
    if info.kind == "reference":
        return "Internal reference"
    if info.kind == "scalar":
        v = info.value
        if v in ("True", "False"):
            return "Boolean"
        if re.fullmatch(r"-?\d+", v):
            return "Integer"
        if re.fullmatch(r"-?\d*\.\d+(e[-+]?\d+)?", v, re.IGNORECASE):
            return "Floating point"
        return "String"
    return ""


class FhxDocument:
    """Index over a parsed FHX file: enumeration sets, definitions and modules."""

    def __init__(self, nodes: list[FhxNode], source: Path | None = None) -> None:
        """Index top-level nodes.

        Args:
            nodes: Output of :func:`parse_fhx_tree`.
            source: Path of the source file (for reporting).
        """
        self.nodes = nodes
        self.source = source
        self.enum_sets: dict[str, FhxNode] = {}
        self.fb_definitions: dict[str, FhxNode] = {}
        self.fb_templates: dict[str, FhxNode] = {}
        self.modules: dict[str, FhxNode] = {}
        for node in nodes:
            if node.keyword == "ENUMERATION_SET":
                self.enum_sets[node.name] = node
            elif node.keyword == "FUNCTION_BLOCK_DEFINITION":
                self.fb_definitions[node.name] = node
            elif node.keyword == "FUNCTION_BLOCK_TEMPLATE":
                self.fb_templates[node.name] = node
            elif node.keyword in _MODULE_KEYWORDS:
                self.modules[node.name] = node

    @classmethod
    def from_file(cls, path: Path) -> FhxDocument:
        """Read and parse an FHX file.

        Args:
            path: Path to the ``.fhx`` file.

        Returns:
            The indexed document.
        """
        text = read_text_auto(path)
        nodes = parse_fhx_tree(text)
        logger.info("Parsed %s: %d top-level blocks", path.name, len(nodes))
        return cls(nodes, path)

    def main_module(self, name: str | None = None) -> FhxNode:
        """Pick the module class this export is about.

        The main module is the one not embedded in another module as a
        ``MODULE_BLOCK`` (sub-module classes such as valves are exported too).
        Equipment module classes are preferred.

        Args:
            name: Explicit module name to select.

        Returns:
            The module node.

        Raises:
            ValueError: If no module block exists in the file.
        """
        if name:
            if name not in self.modules:
                raise ValueError(f"Module {name!r} not found; available: {sorted(self.modules)}")
            return self.modules[name]
        if not self.modules:
            raise ValueError("No MODULE_CLASS / MODULE_INSTANCE / MODULE_TEMPLATE found in file")
        embedded = {
            str(n.attrs.get("MODULE", ""))
            for m in self.modules.values()
            for n in m.walk()
            if n.keyword == "MODULE_BLOCK"
        }
        roots = [m for m in self.modules.values() if m.name not in embedded] or list(self.modules.values())
        roots.sort(key=lambda m: ("Equipment Module" not in str(m.attrs.get("CATEGORY", "")), -m.line))
        return roots[0]

    def enum_entries(self, set_name: str) -> dict[int, str]:
        """Return ``{value: name}`` for an enumeration set defined in the file."""
        node = self.enum_sets.get(set_name)
        if node is None:
            return {}
        return {_to_int(e.attrs.get("VALUE")): str(e.attrs.get("NAME", "")) for e in node.find_all("ENTRY")}


@dataclass
class Section:
    """A unit of work for the Stage 2 LLM.

    Attributes:
        section_id: Unique, stable identifier (e.g. ``params:VALVE_1:2``).
        kind: Key of :data:`schemas.SECTION_SCHEMAS`.
        title: Human-readable label.
        owner: Owning object path (``""`` for the module itself).
        source_text: Compact FHX text the LLM extracts from.
        parsed: Deterministic Stage 1 result in the target schema's shape.
    """

    section_id: str
    kind: str
    title: str
    owner: str
    source_text: str
    parsed: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-friendly dict."""
        return {
            "section_id": self.section_id,
            "kind": self.kind,
            "title": self.title,
            "owner": self.owner,
            "source_chars": len(self.source_text),
            "source_text": self.source_text,
            "parsed": self.parsed,
        }


class FhxModuleExtractor:
    """Builds the spec structure for one module from an :class:`FhxDocument`."""

    def __init__(self, doc: FhxDocument, module_name: str | None = None) -> None:
        """Select the module to extract.

        Args:
            doc: Parsed document.
            module_name: Optional explicit module name.
        """
        self.doc = doc
        self.module = doc.main_module(module_name)
        self.module_path = f"{self.module.attrs.get('CATEGORY', '')}/{self.module.name}".lstrip("/")
        self.warnings: list[str] = []
        self.sections: list[Section] = []

    # ---- parameters -----------------------------------------------------

    @staticmethod
    def _instances(node: FhxNode) -> dict[str, FhxNode]:
        return {i.name: i for i in node.find_all("ATTRIBUTE_INSTANCE")}

    @staticmethod
    def _scoped(overrides: dict[str, FhxNode], block_name: str) -> dict[str, FhxNode]:
        """Return overrides addressed to ``block_name/...`` with that prefix removed."""
        prefix = block_name + "/"
        return {k[len(prefix):]: v for k, v in overrides.items() if k.startswith(prefix)}

    @staticmethod
    def _overlay(base: dict[str, FhxNode], overrides: dict[str, FhxNode]) -> dict[str, FhxNode]:
        """Overlay instance overrides on definition defaults.

        An override that only changes flags (e.g. ``EXPOSE=T``) has no ``VALUE``
        block; in that case the definition's value is kept.
        """
        merged = dict(base)
        for name, over in overrides.items():
            inner = merged.get(name)
            if inner is not None and over.find("VALUE") is None and "VALUE" not in over.props:
                over = FhxNode(over.keyword, dict(over.attrs), inner.props | over.props,
                               [c for c in inner.children if c.keyword == "VALUE"] + over.children, over.line)
            merged[name] = over
        return merged

    def build_parameters(
        self, decls: list[FhxNode], instances: dict[str, FhxNode]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
        """Merge ATTRIBUTE declarations with ATTRIBUTE_INSTANCE values.

        Args:
            decls: ``ATTRIBUTE`` nodes (type, group, connection, read-only).
            instances: Name -> ``ATTRIBUTE_INSTANCE`` (values); names containing
                ``/`` belong to contained blocks and are ignored here.

        Returns:
            ``(parameters, alarms, expressions)`` where ``expressions`` maps
            parameter name -> embedded ST code.
        """
        decl_by_name = {d.name: d for d in decls}
        names = list(decl_by_name) + [n for n in instances if "/" not in n and n not in decl_by_name]
        params: list[dict[str, Any]] = []
        alarms: list[dict[str, Any]] = []
        expressions: dict[str, str] = {}
        for name in sorted(names, key=param_sort_key):
            decl = decl_by_name.get(name)
            inst = instances.get(name)
            info = interpret_value(inst)
            raw_type = str(decl.attrs.get("TYPE", "")) if decl else ""
            if info.kind == "alarm" or raw_type == "EVENT":
                alarms.append(self._alarm(name, info, inst))
                continue
            if info.kind == "expression" and info.expression:
                expressions[name] = info.expression
            ptype = TYPE_NAMES.get(raw_type, raw_type.replace("_", " ").title()) if raw_type else _inferred_type(info)
            if info.kind == "bitstring" and ptype in ("", "Unsigned integer", "32 bit unsigned integer"):
                ptype = "Option bitstring"
            connection = str(decl.get("CONNECTION", "")) if decl else ""
            param: dict[str, Any] = {
                "parameter_name": name,
                "parameter_value": info.value if info.kind not in ("expression",) else (info.expression or ""),
                "linked": False,
                "parameter_category": str(decl.get("GROUP", "")) if decl else "",
                "connection_type": CONNECTION_NAMES.get(connection, "Internal"),
                "parameter_type": ptype,
                # DeltaV prints Protected=True for parameters that are not configurable.
                "protected": not fhx_bool(decl.get("CONFIGURABLE"), default=True) if decl else False,
                "named_set": info.named_set,
                "bitstring_flags": info.bitstring_flags,
                "bitstring_set_name": info.bitstring_set,
            }
            if decl is None:
                param["_declared"] = False
                default = SYSTEM_PARAMETER_DEFAULTS.get(name)
                if default:  # built-in DeltaV parameter with known printout properties
                    param["parameter_category"], param["parameter_type"], param["protected"] = default
                else:
                    param["_type_inferred"] = True  # unknown system parameter: type guessed from value
            params.append(param)
        return params, alarms, expressions

    @staticmethod
    def _alarm(name: str, info: ValueInfo, inst: FhxNode | None) -> dict[str, Any]:
        raw = info.raw
        fclass = str(raw.get("ALARM_FUNCTIONAL_CLASSIFICATION", "0"))
        return {
            "name": name,
            "linked": fhx_bool(inst.get("EXPOSE"), default=True) if inst else True,
            "limit": _to_float(raw.get("LIMIT", 0)),
            "priority": str(raw.get("PRIORITY_NAME", "")),
            "enabled": fhx_bool(raw.get("ENAB"), default=True),
            "inverted": fhx_bool(raw.get("INV")),
            "parameter_path": str(raw.get("ALMATTR", "")),
            "alarm_type": str(raw.get("ATYP", "")),
            "shelving_timeout": format_minutes(raw["SUPPTIMEOUT"]) if "SUPPTIMEOUT" in raw else "",
            "functional_classification": "Not classified" if fclass in ("0", "") else fclass,
            "limit_path": str(raw.get("LIMATTR", "")),
            "p1_parameter_path": str(raw.get("PARAM1", "")),
            "p2_parameter_path": str(raw.get("PARAM2", "")),
        }

    # ---- header -----------------------------------------------------------

    def _algorithm_node(self, node: FhxNode) -> FhxNode | None:
        for child in node.children:
            if child.keyword in ALGORITHM_NAMES:
                return child
        return None

    def extract_header(self) -> dict[str, Any]:
        """Extract module metadata and history recorder configuration."""
        m = self.module
        algo = self._algorithm_node(m)
        recorders = []
        for inst in m.find_all("ATTRIBUTE_INSTANCE"):
            for hist in inst.find_all("HISTORY_DATA_POINT"):
                recorders.append(
                    {
                        "value_recorded": f"{inst.name}.{hist.attrs.get('FIELD', 'CV')}",
                        "enabled": fhx_bool(hist.get("ENABLED"), default=True),
                        "display_rep": str(hist.get("DATA_REPRESENTATION", "")).title(),
                        "data_char": str(hist.get("DATA_CHARACTERISTIC", "")).title(),
                        "period": _to_int(hist.get("SAMPLE_PERIOD_SECONDS")),
                        "deviation": _to_int(hist.get("DEVIATION_LIMIT_FOR_COMPRESSION")),
                        "at_least": _to_int(hist.get("RECORD_AT_LEAST_EVERY_MINUTES")),
                        "compression": fhx_bool(hist.get("COMPRESSION_ENABLED")),
                    }
                )
        period = m.get("PERIOD", "")
        return {
            "name": m.name,
            "description": str(m.get("DESCRIPTION", "")),
            "path": self.module_path,
            "algorithm_type": ALGORITHM_NAMES.get(algo.keyword, algo.keyword) if algo else "",
            "execution_period": f"{period} sec" if period != "" else "",
            "detail_graphic": str(m.get("DETAIL_DISPLAY", "")),
            "faceplate_graphic": str(m.get("INSTRUMENT_AREA_DISPLAY", "")),
            "signature_policy": str(m.get("ELECTRONIC_SIGNATURE_POLICY", "")),
            "history_recorders": recorders,
        }

    # ---- function blocks ---------------------------------------------------

    def _sfc(self, definition: FhxNode | None) -> FhxNode | None:
        return definition.find("SFC_ALGORITHM") if definition else None

    def collect_function_blocks(
        self, container: FhxNode, overrides: dict[str, FhxNode], rel_prefix: str = ""
    ) -> tuple[list[dict[str, Any]], list[tuple[FhxNode, FhxNode | None, dict[str, FhxNode], str]]]:
        """Recursively collect function / composite blocks under ``container``.

        Composite blocks are descended into, so nested blocks (e.g. the hold
        monitors HM01..HM16 inside MONITOR) are emitted with a full path.
        SFC composites are returned separately as command candidates.

        Args:
            container: Module or composite definition node.
            overrides: Instance values visible at this level (keys relative to container).
            rel_prefix: Path of ``container`` relative to the module.

        Returns:
            ``(function_blocks, sfc_blocks)``; each SFC item is
            ``(fb_node, definition, merged_instances, rel_path)``.
        """
        blocks: list[dict[str, Any]] = []
        sfc_blocks: list[tuple[FhxNode, FhxNode | None, dict[str, FhxNode], str]] = []
        for fb in container.find_all("FUNCTION_BLOCK"):
            def_name = str(fb.attrs.get("DEFINITION", ""))
            definition = self.doc.fb_definitions.get(def_name)
            rel_path = f"{rel_prefix}{fb.name}"
            merged = self._overlay(self._instances(definition) if definition else {}, self._scoped(overrides, fb.name))
            if self._sfc(definition) is not None:
                sfc_blocks.append((fb, definition, merged, rel_path))
                continue
            decls = definition.find_all("ATTRIBUTE") if definition else []
            params, alarms, expressions = self.build_parameters(decls, merged)
            params.extend(_alarm_row(a) for a in alarms)
            code = None
            if expressions:
                code = expressions[next(iter(expressions))] if len(expressions) == 1 else "\n\n".join(
                    f"(* ---- {k} ---- *)\n{v}" for k, v in expressions.items()
                )
            template = self.doc.fb_templates.get(def_name)
            is_composite = definition is not None and bool(definition.find_all("FUNCTION_BLOCK") or decls)
            description = str(fb.get("DESCRIPTION", "")) or (str(template.get("DESCRIPTION", "")) if template else "")
            blocks.append(
                {
                    "name": rel_path,
                    "path": f"{self.module_path}/{rel_path}",
                    "definition_name": def_name,
                    "object_type": "Composite Block" if is_composite else "Function Block",
                    "scan_multiplier": _to_int(fb.get("SCAN_MULTIPLIER", 1), 1),
                    "description": description,
                    "parameters": params,
                    "expression_code": code,
                    "code_summary": None,
                }
            )
            if definition is not None:
                nested, nested_sfc = self.collect_function_blocks(definition, merged, rel_path + "/")
                blocks.extend(nested)
                sfc_blocks.extend(nested_sfc)
        return blocks, sfc_blocks

    # ---- module blocks -----------------------------------------------------

    def collect_module_blocks(self, overrides: dict[str, FhxNode]) -> list[dict[str, Any]]:
        """Extract embedded module blocks (e.g. valve control modules)."""
        out = []
        for mb in self.module.find_all("MODULE_BLOCK"):
            class_name = str(mb.attrs.get("MODULE", ""))
            cls = self.doc.modules.get(class_name)
            merged = self._overlay(self._instances(cls) if cls else {}, self._scoped(overrides, mb.name))
            if cls is None:
                self.warnings.append(f"Module block {mb.name}: class {class_name} not in export; only overrides parsed")
            params, alarms, _ = self.build_parameters(cls.find_all("ATTRIBUTE") if cls else [], merged)
            params.extend(_alarm_row(a) for a in alarms)
            ownership = str(mb.get("OWNERSHIP", ""))
            out.append(
                {
                    "name": mb.name,
                    "path": f"{self.module_path}/{mb.name}",
                    "class_name": class_name,
                    "ownership_type": OWNERSHIP_NAMES.get(ownership, ownership.title()),
                    "description": str(mb.get("DESCRIPTION", "")),
                    "parameters": params,
                }
            )
        return out

    # ---- SFC commands --------------------------------------------------------

    def extract_command(
        self, fb: FhxNode, definition: FhxNode | None, merged: dict[str, FhxNode], rel_path: str, states: dict[int, str]
    ) -> dict[str, Any]:
        """Extract steps, actions and transitions of one SFC command composite.

        Args:
            fb: The ``FUNCTION_BLOCK`` node (e.g. ``COMMAND_00000``).
            definition: Its ``FUNCTION_BLOCK_DEFINITION``.
            merged: Instance values for the composite.
            rel_path: Path relative to the module.
            states: Command-set enumeration ``{value: state name}``.

        Returns:
            A dict in :class:`schemas.CommandBlock` shape.
        """
        sfc = self._sfc(definition)
        assert sfc is not None
        initial = str(sfc.get("INITIAL_STEP", ""))
        steps = []
        for step in sfc.find_all("STEP"):
            actions = []
            for act in step.find_all("ACTION"):
                delay = act.get("DELAY_EXPRESSION", "") or act.get("DELAY_TIME", "")
                actions.append(
                    {
                        "action_id": act.name,
                        "description": str(act.get("DESCRIPTION", "")),
                        "action_expression": str(act.get("EXPRESSION", "")),
                        "delay_expression": str(delay),
                        "confirm_expression": str(act.get("CONFIRM_EXPRESSION", "")),
                        "confirm_timeout": str(act.get("CONFIRM_TIME_OUT", "")),
                        "action_type": str(act.get("ACTION_TYPE", "")).title() or None,
                        "qualifier": str(act.get("QUALIFIER", "")) or None,
                        "code_summary": None,
                    }
                )
            steps.append(
                {
                    "name": step.name,
                    "description": str(step.get("DESCRIPTION", "")),
                    "is_start_step": step.name == initial,
                    "actions": actions,
                }
            )
        incoming: dict[str, list[str]] = {}
        outgoing: dict[str, list[str]] = {}
        for c in sfc.find_all("STEP_TRANSITION_CONNECTION"):
            incoming.setdefault(str(c.attrs.get("TRANSITION")), []).append(str(c.attrs.get("STEP")))
        for c in sfc.find_all("TRANSITION_STEP_CONNECTION"):
            outgoing.setdefault(str(c.attrs.get("TRANSITION")), []).append(str(c.attrs.get("STEP")))
        transitions = [
            {
                "name": t.name,
                "description": str(t.get("DESCRIPTION", "")),
                "expression": str(t.get("EXPRESSION", "")),
                "is_termination": fhx_bool(t.get("TERMINATION")),
                "from_steps": incoming.get(t.name, []),
                "to_steps": outgoing.get(t.name, []),
                "code_summary": None,
            }
            for t in sfc.find_all("TRANSITION")
        ]
        index = re.search(r"(\d+)$", fb.name)
        state = states.get(int(index.group(1)), "") if index else ""
        if index and not state and states:
            self.warnings.append(f"{fb.name}: no entry {int(index.group(1))} in command set")
        enabled_info = interpret_value(merged.get("ENABLED"))
        return {
            "name": rel_path,
            "state_name": state,
            "maximum_time": 0.0,  # not stored in FHX; DeltaV default is 0 (no limit)
            "enabled": enabled_info.value != "False" if enabled_info.kind == "scalar" else True,
            "description": str(fb.get("DESCRIPTION", "")),
            "steps": steps,
            "transitions": transitions,
        }

    # ---- orchestration -------------------------------------------------------

    def extract(self) -> dict[str, Any]:
        """Run the full deterministic extraction and build LLM sections.

        Returns:
            A dict in :class:`schemas.EquipmentModuleClass` shape.
        """
        m = self.module
        overrides = self._instances(m)
        header = self.extract_header()
        params, alarms, _ = self.build_parameters(m.find_all("ATTRIBUTE"), overrides)
        function_blocks, sfc_blocks = self.collect_function_blocks(m, overrides)
        module_blocks = self.collect_module_blocks(overrides)

        algo = self._algorithm_node(m)
        command_set = str(algo.get("COMMAND_SET", "")) if algo else ""
        states = self.doc.enum_entries(command_set) if command_set else {}
        if command_set and not states:
            self.warnings.append(f"Command set {command_set} not defined in export; state names unresolved")
        command_blocks = [self.extract_command(fb, d, merged, path, states) for fb, d, merged, path in sfc_blocks]
        command_table = [
            {"command": c["name"], "state_name": c["state_name"], "maximum_time": c["maximum_time"], "enabled": c["enabled"]}
            for c in command_blocks
        ]
        result = {
            "header": header,
            "parameters": params,
            "alarm_parameters": alarms,
            "function_blocks": function_blocks,
            "module_blocks": module_blocks,
            "command_blocks": command_blocks,
            "command_table": command_table,
        }
        self._build_sections(result, overrides)
        return result

    # ---- sections for Stage 2 ---------------------------------------------------

    def _render_params(self, names: list[str], decls: dict[str, FhxNode], instances: dict[str, FhxNode]) -> str:
        parts = []
        for n in names:
            if n in decls:
                parts.append(render_fhx(decls[n]))
            if n in instances:
                inst = instances[n]
                parts.append(render_fhx(FhxNode(inst.keyword, {"NAME": n}, inst.props, inst.children)))
        return "\n".join(parts)

    def _add_param_sections(
        self, owner: str, params: list[dict[str, Any]], decls: dict[str, FhxNode], instances: dict[str, FhxNode]
    ) -> None:
        for idx, batch in enumerate(chunked(params, PARAMETER_BATCH_SIZE)):
            names = [p["parameter_name"] for p in batch]
            text = self._render_params(names, decls, instances)
            self.sections.append(
                Section(
                    section_id=f"params:{owner or self.module.name}:{idx}",
                    kind="parameters",
                    title=f"Parameters {owner or self.module.name} [{idx + 1}]",
                    owner=owner,
                    source_text=_truncate(text),
                    parsed={"parameters": [_public(p) for p in batch]},
                )
            )

    def _build_sections(self, result: dict[str, Any], overrides: dict[str, FhxNode]) -> None:
        m = self.module
        header_node = FhxNode(m.keyword, dict(m.attrs), dict(m.props))
        algo = self._algorithm_node(m)
        if algo:
            header_node.children.append(FhxNode(algo.keyword, {}, {k: v for k, v in algo.props.items()}))
        for inst in m.find_all("ATTRIBUTE_INSTANCE"):
            if inst.find("HISTORY_DATA_POINT"):
                header_node.children.append(FhxNode(inst.keyword, {"NAME": inst.name}, {}, inst.find_all("HISTORY_DATA_POINT")))
        self.sections.append(
            Section("header", "header", "Module header", "", render_fhx(header_node), result["header"])
        )

        decls = {d.name: d for d in m.find_all("ATTRIBUTE")}
        self._add_param_sections("", result["parameters"], decls, overrides)

        alarm_names = [a["name"] for a in result["alarm_parameters"]]
        if alarm_names:
            self.sections.append(
                Section(
                    "alarms", "alarms", "Alarm parameters", "",
                    _truncate(self._render_params(alarm_names, decls, overrides)),
                    {"alarms": result["alarm_parameters"]},
                )
            )

        for fb in result["function_blocks"]:
            node = _find_by_path(m, self.doc, fb["name"])
            definition = self.doc.fb_definitions.get(fb["definition_name"])
            src = render_fhx(node) if node else ""
            if definition is not None:
                src += "\n" + render_fhx(definition, skip_children=frozenset({"FUNCTION_BLOCK", "ATTRIBUTE", "ATTRIBUTE_INSTANCE", "FBD_ALGORITHM"}))
            if fb["expression_code"]:
                src += f'\nEXPRESSION_CODE="{fb["expression_code"]}"'
            meta = {k: v for k, v in fb.items() if k != "parameters"} | {"parameters": []}
            self.sections.append(Section(f"fb:{fb['name']}", "function_block", f"Function block {fb['name']}", "", _truncate(src), meta))
            if fb["parameters"]:
                fb_decls = {d.name: d for d in definition.find_all("ATTRIBUTE")} if definition else {}
                fb_inst = _merged_instances_for_path(m, self.doc, fb["name"])
                self._add_param_sections(fb["name"], fb["parameters"], fb_decls, fb_inst)

        for mb in result["module_blocks"]:
            node = m.find("MODULE_BLOCK", mb["name"])
            meta = {k: v for k, v in mb.items() if k != "parameters"} | {"parameters": []}
            self.sections.append(Section(f"mb:{mb['name']}", "module_block", f"Module block {mb['name']}", "", render_fhx(node) if node else "", meta))
            cls = self.doc.modules.get(mb["class_name"])
            mb_inst = self._overlay(self._instances(cls) if cls else {}, self._scoped(overrides, mb["name"]))
            mb_decls = {d.name: d for d in cls.find_all("ATTRIBUTE")} if cls else {}
            self._add_param_sections(mb["name"], mb["parameters"], mb_decls, mb_inst)

        for cmd in result["command_blocks"]:
            node = _find_by_path(m, self.doc, cmd["name"])
            definition = self.doc.fb_definitions.get(str(node.attrs.get("DEFINITION", ""))) if node else None
            sfc = self._sfc(definition)
            src = render_fhx(node) if node else ""
            if algo is not None and algo.get("COMMAND_SET"):
                set_node = self.doc.enum_sets.get(str(algo.get("COMMAND_SET")))
                src += f"\nCOMMAND_SET={algo.get('COMMAND_SET')}\n" + (render_fhx(set_node) if set_node else "")
            enabled = _merged_instances_for_path(m, self.doc, cmd["name"]).get("ENABLED")
            if enabled is not None:
                src += "\n" + render_fhx(FhxNode("ATTRIBUTE_INSTANCE", {"NAME": "ENABLED"}, enabled.props, enabled.children))
            if sfc is not None:
                src += "\n" + render_fhx(sfc)
            if len(src) > MAX_SECTION_CHARS:
                self.warnings.append(f"Command {cmd['name']} source is {len(src)} chars (> {MAX_SECTION_CHARS}); sent untruncated")
            self.sections.append(Section(f"cmd:{cmd['name']}", "command_block", f"Command {cmd['name']}", "", src, cmd))


def _alarm_row(alarm: dict[str, Any]) -> dict[str, Any]:
    """Represent an alarm of a contained block as a parameter-table row (value = priority)."""
    return {
        "parameter_name": alarm["name"], "parameter_value": alarm["priority"], "linked": alarm["linked"],
        "parameter_category": "", "connection_type": "Internal", "parameter_type": "Alarm", "protected": False,
        "named_set": None, "bitstring_flags": None, "bitstring_set_name": None,
    }


def _truncate(text: str) -> str:
    if len(text) <= MAX_SECTION_CHARS:
        return text
    return text[:MAX_SECTION_CHARS] + "\n/* ... truncated ... */"


def _public(param: dict[str, Any]) -> dict[str, Any]:
    """Drop internal ``_``-prefixed bookkeeping keys."""
    return {k: v for k, v in param.items() if not k.startswith("_")}


def _find_by_path(module: FhxNode, doc: FhxDocument, rel_path: str) -> FhxNode | None:
    """Resolve ``A/B/C`` to the FUNCTION_BLOCK node, descending through definitions."""
    container: FhxNode | None = module
    node: FhxNode | None = None
    for part in rel_path.split("/"):
        if container is None:
            return None
        node = container.find("FUNCTION_BLOCK", part)
        if node is None:
            return None
        container = doc.fb_definitions.get(str(node.attrs.get("DEFINITION", "")))
    return node


def _merged_instances_for_path(module: FhxNode, doc: FhxDocument, rel_path: str) -> dict[str, FhxNode]:
    """Instance values for a nested block: definition defaults overlaid by every enclosing override."""
    overrides = FhxModuleExtractor._instances(module)
    container: FhxNode | None = module
    merged: dict[str, FhxNode] = {}
    for part in rel_path.split("/"):
        node = container.find("FUNCTION_BLOCK", part) if container else None
        definition = doc.fb_definitions.get(str(node.attrs.get("DEFINITION", ""))) if node else None
        merged = FhxModuleExtractor._overlay(
            FhxModuleExtractor._instances(definition) if definition else {}, FhxModuleExtractor._scoped(overrides, part)
        )
        overrides, container = merged, definition
    return merged


def strip_internal(obj: Any) -> Any:
    """Recursively remove ``_``-prefixed bookkeeping keys from parser output."""
    if isinstance(obj, dict):
        return {k: strip_internal(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [strip_internal(v) for v in obj]
    return obj


def parse_fhx_file(path: Path, module_name: str | None = None) -> dict[str, Any]:
    """Stage 1 entry point: parse an FHX file into structured JSON.

    Args:
        path: Path to the ``.fhx`` file.
        module_name: Optional module to extract when the file holds several roots.

    Returns:
        ``{"source_file", "module_name", "module", "sections", "stats", "warnings"}``.
        ``module`` is in :class:`schemas.EquipmentModuleClass` shape.
    """
    doc = FhxDocument.from_file(path)
    extractor = FhxModuleExtractor(doc, module_name)
    module = extractor.extract()
    undeclared = [p["parameter_name"] for p in module["parameters"] if p.get("_declared") is False]
    inferred = [p["parameter_name"] for p in module["parameters"] if p.get("_type_inferred")]
    stats = {
        "parameters": len(module["parameters"]),
        "system_parameters": len(undeclared),
        "system_parameters_type_inferred": len(inferred),
        "alarm_parameters": len(module["alarm_parameters"]),
        "function_blocks": len(module["function_blocks"]),
        "module_blocks": len(module["module_blocks"]),
        "command_blocks": len(module["command_blocks"]),
        "sfc_steps": sum(len(c["steps"]) for c in module["command_blocks"]),
        "sfc_actions": sum(len(s["actions"]) for c in module["command_blocks"] for s in c["steps"]),
        "sfc_transitions": sum(len(c["transitions"]) for c in module["command_blocks"]),
        "sections": len(extractor.sections),
    }
    for w in extractor.warnings:
        logger.warning(w)
    return {
        "source_file": path.name,
        "module_name": extractor.module.name,
        "module": strip_internal(module),
        "sections": [s.to_dict() for s in extractor.sections],
        "stats": stats,
        "warnings": extractor.warnings,
        "system_parameters": undeclared,
        "type_inferred_parameters": inferred,
    }


def regex_fallback_summary(text: str) -> dict[str, list[str]]:
    """Last-resort regex scan used when the tree parser finds no module.

    Args:
        text: Decoded FHX text.

    Returns:
        Names of modules, attributes, function blocks and SFC steps found.
    """
    return {
        "modules": re.findall(r'^(?:MODULE_CLASS|MODULE_INSTANCE|MODULE_TEMPLATE)\s+NAME="([^"]+)"', text, re.MULTILINE),
        "attributes": re.findall(r'^\s*ATTRIBUTE\s+NAME="([^"]+)"', text, re.MULTILINE),
        "function_blocks": re.findall(r'^\s*FUNCTION_BLOCK\s+NAME="([^"]+)"', text, re.MULTILINE),
        "steps": re.findall(r'^\s*STEP\s+NAME="([^"]+)"', text, re.MULTILINE),
    }


def main() -> None:
    """CLI: parse an FHX file and write ``data/extracted/<name>_stage1.json``."""
    ap = argparse.ArgumentParser(description="Stage 1 deterministic FHX parser")
    ap.add_argument("fhx", type=Path, help="Path to .fhx file")
    ap.add_argument("--module", help="Module name to extract (default: auto-detect)")
    ap.add_argument("--out", type=Path, default=OUTPUT_DIR)
    args = ap.parse_args()
    setup_logging(args.out, name="fhx_parser")
    try:
        result = parse_fhx_file(args.fhx, args.module)
    except ValueError as exc:
        logger.error("Tree parse failed (%s); regex fallback summary follows", exc)
        print(regex_fallback_summary(read_text_auto(args.fhx)))
        raise SystemExit(1) from exc
    out = args.out / f"{safe_filename(result['module_name'])}_stage1.json"
    write_json(out, result)
    print(f"Module {result['module_name']}: {result['stats']}")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
