"""Runs the Solidity library straight from the compiler's syntax tree, in exact integers.

`Library.call` executes a function one syntax node at a time with Solidity's rules: every operation
is checked against the range of its type and panics outside it, division truncates toward zero,
structs in memory are shared and structs written to storage are copied. It takes plain integers and
numbers the solver chooses alike.

Three things come from the caller, in `given`: storage slots that are read in assembly, the current
epoch, and the calls into f02. A syntax node the interpreter does not know stops the proof. `evm.py`
runs the interpreter and the compiled library side by side.
"""

from __future__ import annotations

import copy
import hashlib
import json
import pathlib
import shutil
import subprocess
import tempfile
from decimal import Decimal

from .engine import ProofError

HERE = pathlib.Path(__file__).resolve().parent / "foundry"
SOURCE = HERE.parent.parent / "solidity" / "OpenStreams.sol"
RANGES = {f"uint{bits}": (0, 2**bits - 1) for bits in (8, 64, 160, 256)}
RANGES |= {f"int{bits}": (-(2 ** (bits - 1)), 2 ** (bits - 1) - 1) for bits in (64, 256)}
RANGES |= {"Epoch": RANGES["uint64"], "FixedU18": RANGES["uint256"], "address": RANGES["uint160"], "bool": (0, 1)}


class Panic(Exception):
    """The transaction reverts with a panic: 0x11 for an overflow, 0x12 for a division by zero."""


class Reverted(Exception):
    """The transaction reverts with a custom error."""


class Struct(dict):
    """A struct. Python shares it on assignment, as Solidity does in memory."""


# ---- from source to syntax tree ----------------------------------------------------------------------


def project(variants: dict[str, tuple[str, str]] | None = None, tests: bool = False) -> pathlib.Path:
    """A Foundry project in a temporary folder: the library, the pinned files it imports, and any
    edited copy of the library under another file name."""
    for line in (HERE / "vendor" / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        if hashlib.sha256((HERE / "vendor" / name).read_bytes()).hexdigest() != digest:
            raise ProofError(f"vendor/{name} is not the pinned file")
    root = pathlib.Path(tempfile.mkdtemp(prefix="backed-streams-proofs-"))
    shutil.copytree(HERE / "vendor" / "solstice", root / "src")
    shutil.copytree(HERE / "vendor" / "fvm-solidity", root / "fvm-solidity")
    shutil.copy(SOURCE, root / "src")
    shutil.copy(HERE / "foundry.toml", root)
    source = SOURCE.read_text()
    for name, (old, new) in (variants or {}).items():
        if source.count(old) != 1:
            raise ProofError(f"OpenStreams.sol: expected exactly one '{old}', found {source.count(old)}")
        (root / "src" / f"{name}.sol").write_text(source.replace(old, new))
    if tests:
        shutil.copytree(HERE / "test", root / "test")
    return root


def forge(root: pathlib.Path, *arguments: str) -> subprocess.CompletedProcess:
    if shutil.which("forge") is None:
        raise ProofError("Foundry is not installed: https://getfoundry.sh")
    return subprocess.run(["forge", *arguments], cwd=root, capture_output=True, text=True)


def compiled(variants: dict[str, tuple[str, str]] | None = None) -> dict[str, Library]:
    """The library and its variants, as the compiler reads them."""
    root = project(variants)
    try:
        built = forge(root, "build", "--ast", "--build-info", "--force")
        if built.returncode:
            raise ProofError(f"the library does not compile:\n{built.stdout}{built.stderr}")
        (info,) = (root / "out" / "build-info").glob("*.json")
        sources = {name: unit["ast"] for name, unit in json.loads(info.read_text())["output"]["sources"].items()}
    finally:
        shutil.rmtree(root)  # our own temporary folder
    return {name: Library(sources, f"src/{name}.sol") for name in ("OpenStreams", *(variants or {}))}


def kind(node: dict) -> str:
    return node["typeDescriptions"]["typeString"]


def in_storage(node: dict) -> bool:
    """Does this name or expression denote storage? Declarations say so in a field of their own."""
    if node["nodeType"] == "VariableDeclaration":
        return node["storageLocation"] == "storage"
    return " storage " in f"{kind(node)} "


# ---- running it --------------------------------------------------------------------------------------


class Library:
    def __init__(self, sources: dict[str, dict], path: str):
        self.nodes: dict[int, dict] = {}
        for tree in sources.values():
            self._index(tree)
        self.structs = {n["name"]: n for n in self.nodes.values() if n["nodeType"] == "StructDefinition"}
        (library,) = (node for node in sources[path]["nodes"] if node["nodeType"] == "ContractDefinition")
        self.functions = {n["name"]: n for n in library["nodes"] if n["nodeType"] == "FunctionDefinition"}
        self.structs |= {n["name"]: n for n in library["nodes"] if n["nodeType"] == "StructDefinition"}
        self.given: dict[str, object] = {}  # name of a function, bare or "Library.function" -> what to run instead

    def _index(self, node) -> None:
        if isinstance(node, list):
            for child in node:
                self._index(child)
        elif isinstance(node, dict):
            if "id" in node and "nodeType" in node:
                self.nodes[node["id"]] = node
            for child in node.values():
                self._index(child)

    def call(self, name: str, *arguments):
        return self._function(self.functions[name], arguments)

    def struct(self, name: str) -> Struct:
        """A struct of this name with every field at zero."""
        return self._zero_struct(self.structs[name])

    # ---- values

    def _zero_struct(self, definition: dict) -> Struct:
        return Struct({member["name"]: self.zero(member["typeName"]) for member in definition["members"]})

    def zero(self, type_node: dict):
        if type_node["nodeType"] == "ArrayTypeName":
            return []
        if kind(type_node) == "bool":
            return False
        if kind(type_node) in RANGES:
            return 0
        definition = self.nodes[type_node["referencedDeclaration"]]
        if definition["nodeType"] == "UserDefinedValueTypeDefinition":
            return 0
        if definition["nodeType"] == "StructDefinition":
            return self._zero_struct(definition)
        raise ProofError(f"no default value for {kind(type_node)}")

    @staticmethod
    def fits(value, type_name: str):
        """The value, if its type can hold it. A checked operation panics otherwise."""
        if type_name.startswith("int_const"):
            return value
        low, high = RANGES[type_name]
        if value < low or value > high:
            raise Panic(0x11)
        return value

    # ---- statements

    def _function(self, node: dict, arguments):
        if node["name"] in self.given:
            return self.given[node["name"]](*arguments)
        local = {}
        for parameter, value in zip(node["parameters"]["parameters"], arguments, strict=True):
            local[parameter["id"]] = value
        returned = node["returnParameters"]["parameters"]
        for parameter in returned:
            local[parameter["id"]] = self.zero(parameter["typeName"])
        done, value = self._run(node["body"], local)
        if done and value is not None:
            return value
        return local[returned[0]["id"]] if returned else None

    def _run(self, node: dict, local: dict) -> tuple[bool, object]:
        """(has the function returned, what)."""
        what = node["nodeType"]
        if what == "Block":
            for statement in node["statements"]:
                done, value = self._run(statement, local)
                if done:
                    return True, value
            return False, None
        if what == "VariableDeclarationStatement":
            (declared,) = node["declarations"]
            value = node.get("initialValue")
            local[declared["id"]] = self._loaded(value, local, declared) if value else self.zero(declared["typeName"])
            return False, None
        if what == "ExpressionStatement":
            self.value(node["expression"], local)
            return False, None
        if what == "IfStatement":
            if self.value(node["condition"], local):
                return self._run(node["trueBody"], local)
            return self._run(node["falseBody"], local) if node.get("falseBody") else (False, None)
        if what == "ForStatement":
            if node.get("initializationExpression"):
                self._run(node["initializationExpression"], local)
            while self.value(node["condition"], local):
                done, value = self._run(node["body"], local)
                if done:
                    return True, value
                self._run(node["loopExpression"], local)
            return False, None
        if what == "Return":
            return True, self.value(node["expression"], local) if node.get("expression") else None
        if what == "RevertStatement":
            raise Reverted(node["errorCall"]["expression"]["name"])
        if what == "EmitStatement":
            return False, None
        raise ProofError(f"statement not modelled: {what}")

    # ---- expressions

    def value(self, node: dict, local: dict):
        handler = getattr(self, f"_{node['nodeType']}", None)
        if handler is None:
            raise ProofError(f"expression not modelled: {node['nodeType']}")
        return handler(node, local)

    def _loaded(self, node: dict, local: dict, target: dict):
        """The value of an expression, copied if it moves from storage into memory or between slots."""
        value = self.value(node, local)
        to_pointer = target.get("nodeType") == "VariableDeclaration" and in_storage(target)
        if isinstance(value, Struct) and not to_pointer and (in_storage(node) or in_storage(target)):
            return copy.deepcopy(value)
        return value

    def _Literal(self, node, local):
        if node["kind"] == "bool":
            return node["value"] == "true"
        if node["kind"] != "number" or node.get("subdenomination"):
            raise ProofError(f"literal not modelled: {node['value']}")
        return int(Decimal(node["value"].replace("_", "")))

    def _Identifier(self, node, local):
        target = node["referencedDeclaration"]
        if target in local:
            return local[target]
        declared = self.nodes.get(target, {})
        if declared.get("nodeType") == "VariableDeclaration" and declared.get("constant"):
            return self.value(declared["value"], {})
        raise ProofError(f"name not modelled: {node['name']}")

    def _MemberAccess(self, node, local):
        declared = self.nodes.get(node.get("referencedDeclaration"), {})
        if declared.get("nodeType") == "EnumValue":
            return declared["name"]
        owner = self.value(node["expression"], local)
        if node["memberName"] == "length":
            return len(owner)
        return owner[node["memberName"]]

    def _IndexAccess(self, node, local):
        return self.value(node["baseExpression"], local)[self.value(node["indexExpression"], local)]

    def _TupleExpression(self, node, local):
        (inner,) = node["components"]
        return self.value(inner, local)

    def _Conditional(self, node, local):
        return self.value(node["trueExpression" if self.value(node["condition"], local) else "falseExpression"], local)

    def _Assignment(self, node, local):
        left, operator = node["leftHandSide"], node["operator"]
        if operator == "=":
            value = self._loaded(node["rightHandSide"], local, left)
        elif operator in ("+=", "-="):
            change = self.value(node["rightHandSide"], local)
            value = self._arithmetic(operator[0], self.value(left, local), change, kind(left))
        else:
            raise ProofError(f"assignment not modelled: {operator}")
        self._store(left, value, local)
        return value

    def _store(self, left: dict, value, local: dict) -> None:
        if left["nodeType"] == "Identifier":
            local[left["referencedDeclaration"]] = value
        elif left["nodeType"] == "MemberAccess":
            self.value(left["expression"], local)[left["memberName"]] = value
        elif left["nodeType"] == "IndexAccess":
            self.value(left["baseExpression"], local)[self.value(left["indexExpression"], local)] = value
        else:
            raise ProofError(f"assignment not modelled: to {left['nodeType']}")

    def _UnaryOperation(self, node, local):
        operator, inner = node["operator"], node["subExpression"]
        if operator == "-":
            return self.fits(-self.value(inner, local), kind(node))
        if operator == "!":
            return not self.value(inner, local)
        if operator == "++" and node["prefix"]:
            value = self._arithmetic("+", self.value(inner, local), 1, kind(inner))
            self._store(inner, value, local)
            return value
        if operator == "delete":
            old = self.value(inner, local)
            zero = self._cleared(old)
            self._store(inner, zero, local)
            return None
        raise ProofError(f"operator not modelled: {operator}")

    def _cleared(self, value):
        if isinstance(value, Struct):
            return Struct({name: self._cleared(part) for name, part in value.items()})
        return [] if isinstance(value, list) else False if isinstance(value, bool) else 0

    def _arithmetic(self, operator: str, left, right, type_name: str):
        if operator == "+":
            return self.fits(left + right, type_name)
        if operator == "-":
            return self.fits(left - right, type_name)
        if operator == "*":
            return self.fits(left * right, type_name)
        return self.fits(self.divided(left, right), type_name)

    def _BinaryOperation(self, node, local):
        operator, left = node["operator"], self.value(node["leftExpression"], local)
        if operator == "||":
            return True if left else self.value(node["rightExpression"], local)
        if operator == "&&":
            return self.value(node["rightExpression"], local) if left else False
        right = self.value(node["rightExpression"], local)
        if operator in ("+", "-", "*", "/"):
            if node.get("function"):
                raise ProofError(f"operator defined in assembly not modelled: {operator} on {kind(node)}")
            return self._arithmetic(operator, left, right, kind(node))
        compare = {"<": lambda: left < right, ">": lambda: left > right, "<=": lambda: left <= right,
                   ">=": lambda: left >= right, "==": lambda: left == right, "!=": lambda: left != right}  # fmt: skip
        if operator not in compare:
            raise ProofError(f"operator not modelled: {operator}")
        return compare[operator]()

    @staticmethod
    def divided(a, b):
        """Division that truncates toward zero."""
        if b == 0:
            raise Panic(0x12)
        if b < 0:
            a, b = -a, -b
        return a // b if a >= 0 else -(-a // b)

    def _FunctionCall(self, node, local):
        target, arguments = node["expression"], node["arguments"]
        if target["nodeType"] == "NewExpression":
            element = target["typeName"]["baseType"]
            return [self.zero(element) for _ in range(self.value(arguments[0], local))]
        if target.get("name") == "require":
            if not self.value(arguments[0], local):
                raise Reverted(arguments[1]["expression"]["name"])
            return None
        if node["kind"] == "typeConversion":
            return self.converted(self.value(arguments[0], local), kind(node))
        if node["kind"] == "structConstructorCall":
            if node["names"]:
                raise ProofError("named struct fields are not modelled")
            fields = self.nodes[target["referencedDeclaration"]]["members"]
            return Struct({f["name"]: self._loaded(a, local, f) for f, a in zip(fields, arguments, strict=True)})
        if target["nodeType"] == "MemberAccess":
            return self._member_call(target, arguments, local)
        function = self.nodes.get(target.get("referencedDeclaration"), {})
        if target["nodeType"] != "Identifier" or function.get("nodeType") != "FunctionDefinition":
            raise ProofError(f"call not modelled: {target.get('name', target['nodeType'])}")
        parameters = function["parameters"]["parameters"]
        return self._function(function, [self._loaded(a, local, p) for a, p in zip(arguments, parameters, strict=True)])

    def _member_call(self, target: dict, arguments: list, local: dict):
        name, owner = target["memberName"], target["expression"]
        if name in ("wrap", "unwrap"):
            return self.value(arguments[0], local)
        if kind(owner).startswith("type(library"):
            outside = f"{owner['name']}.{name}"
            if outside not in self.given:
                raise ProofError(f"call not modelled: {outside}")
            return self.given[outside](*(copy.deepcopy(self.value(a, local)) for a in arguments))
        if name == "push":
            self.value(owner, local).append(copy.deepcopy(self.value(arguments[0], local)))
            return None
        if name == "pop":
            self.value(owner, local).pop()
            return None
        raise ProofError(f"call not modelled: {name}")

    @staticmethod
    def converted(value, type_name: str):
        """A conversion keeps the bits. Between 256-bit types that moves the top half by 2 ** 256."""
        low, high = RANGES[type_name]
        if value > high:
            return value - 2**256
        return value + 2**256 if value < low else value
