import ast
from collections.abc import Iterator

import harnessed.events as events


def _imports(module: ast.Module) -> dict[str, str]:
    bindings = {}
    for node in module.body:
        if isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            if node.module:
                prefix += f"{node.module}."
            for item in node.names:
                bindings[item.asname or item.name] = prefix + item.name
        elif isinstance(node, ast.Import):
            for item in node.names:
                root = item.name.split(".")[0]
                bindings[item.asname or root] = item.name if item.asname else root
    return bindings


def _qualified(expr: ast.expr, imports: dict[str, str]) -> str:
    match expr:
        case ast.Subscript():
            return _qualified(expr.value, imports)
        case ast.Attribute():
            return f"{_qualified(expr.value, imports)}.{expr.attr}"
        case ast.Name():
            return imports.get(expr.id, expr.id)
        case _:
            return ""


def _assignments(body: list[ast.stmt]) -> Iterator[tuple[str, ast.expr]]:
    for node in body:
        match node:
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                yield name, value
            case ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value):
                yield name, value


def _event_name(expr: ast.expr, imports: dict[str, str]) -> str:
    root = expr
    while isinstance(root, ast.Attribute):
        root = root.value
    if not isinstance(root, ast.Name):
        raise ValueError(f"line {expr.lineno}: emits needs named event classes")
    path = _qualified(expr, imports)
    # Built-in namespaces keep the full class name as the plugin member.
    match path.split("."):
        case ["harnessed", "events", namespace, member]:
            group = vars(events).get(namespace)
            if isinstance(group, type) and isinstance(kind := vars(group).get(member), type):
                return kind.__name__
    return path.rsplit(".", 1)[-1]


def _members(expr: ast.expr, imports: dict[str, str]) -> dict[str, str]:
    if not isinstance(expr, ast.Tuple):
        raise ValueError(f"line {expr.lineno}: emits needs a tuple or a local tuple constant")
    members = {}
    for item in expr.elts:
        name = _event_name(item, imports)
        if name in members:
            raise ValueError(f"line {item.lineno}: duplicate event name {name}")
        members[name] = ast.unparse(item)
    return members


def _declarations(body: list[ast.stmt]) -> list[ast.stmt]:
    """A sibling .pyi replaces the whole module, including non-event declarations."""
    declarations = []
    for node in body:
        match node:
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                node.body = [ast.Expr(ast.Constant(Ellipsis))]
            case ast.ClassDef():
                node.body = _declarations(node.body)
            case ast.If():
                if "__name__" in ast.unparse(node.test):
                    continue
                node.body = _declarations(node.body)
                if node.orelse:
                    node.orelse = _declarations(node.orelse)
            case ast.Import() | ast.ImportFrom() | ast.Assign() | ast.AnnAssign() | ast.TypeAlias():
                pass
            case _:
                continue
        declarations.append(node)
    return declarations or [ast.Expr(ast.Constant(Ellipsis))]


class _Module:
    def __init__(self, tree: ast.Module) -> None:
        self._imports = _imports(tree)
        self._constants = dict(_assignments(tree.body))
        self._plugins = {"harnessed.Plugin", "harnessed.plugin.Plugin"}
        self._aliases: set[str] = set()
        self.has_tags = False
        self.has_members = False

    def expand(self, node: ast.ClassDef) -> Iterator[ast.stmt]:
        for decorator in node.decorator_list:
            if (
                isinstance(decorator, ast.Call)
                and _qualified(decorator.func, self._imports) == "harnessed.event"
            ):
                self._discriminator(node, decorator)
        if any(_qualified(base, self._imports) in self._plugins for base in node.bases):
            self._plugins.add(node.name)
            yield from self._bindings(node)
        yield node

    def _discriminator(self, node: ast.ClassDef, decorator: ast.Call) -> None:
        args = [*decorator.args, *(kw.value for kw in decorator.keywords if kw.arg == "tag")]
        if len(args) != 1:
            raise ValueError(f"line {decorator.lineno}: expected one event tag")
        tag = ast.unparse(args[0])
        field = ast.parse(f"type: _typing.Literal[{tag}] = _dc.field(default={tag}, kw_only=True)")
        node.body.extend(field.body)
        self.has_tags = True

    def _bindings(self, node: ast.ClassDef) -> Iterator[ast.stmt]:
        attrs = dict(_assignments(node.body))
        expr = attrs.get("emits")
        if expr is None:
            return
        if isinstance(expr, ast.Name):
            expr = self._constants.get(expr.id, expr)
        bindings = []
        for name, value in _members(expr, self._imports).items():
            if name in attrs:
                raise ValueError(f"line {node.lineno}: {node.name}.{name} is already declared")
            # A bare ProgressEvent = ProgressEvent can resolve to its own class member.
            if name == value:
                alias = f"_{name}"
                if name not in self._aliases:
                    if alias in self._imports or alias in self._constants:
                        raise ValueError(f"line {node.lineno}: reserved stub name {alias}")
                    self._aliases.add(name)
                    yield from ast.parse(f"{alias} = {value}").body
                value = alias
            bindings.extend(ast.parse(f"{name}: _typing.TypeAlias = {value}").body)
            self.has_members = True
        node.body[:0] = bindings


def render_stub(source: str, filename: str) -> str | None:
    """Derive class aliases and literal tags without importing the plugin or evaluating it."""
    tree = ast.parse(source, filename)
    module = _Module(tree)
    expanded = []
    for node in _declarations(tree.body):
        if isinstance(node, ast.ClassDef):
            expanded.extend(module.expand(node))
        else:
            expanded.append(node)
    if not module.has_members and not module.has_tags:
        return None
    _add_stub_imports(expanded, has_tags=module.has_tags)
    tree.body = expanded
    return ast.unparse(tree) + "\n"


def _add_stub_imports(body: list[ast.stmt], *, has_tags: bool) -> None:
    # Keep __future__ imports first, even in a combined plugin and event module.
    index = 0
    for node in body:
        if not isinstance(node, ast.ImportFrom) or node.module != "__future__":
            break
        index += 1
    imports = "import typing as _typing"
    if has_tags:
        imports = "import dataclasses as _dc\n" + imports
    extras = ast.parse(imports)
    body[index:index] = extras.body
