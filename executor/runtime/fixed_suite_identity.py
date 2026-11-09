"""S11 (F1 mitigation): what the trusted parent can know about a fixed unittest run
without trusting the candidate-controlled child process.

1. ``fixed_test_ids`` derives the frozen suite's test IDs from the test_public.py
   source by AST only (no import, no execution).
2. ``candidate_source_guard`` rejects candidate modules that reference the Python
   machinery a candidate would need to replace the loader, the result class or the
   proof file from inside the shared interpreter.

Both are mitigations recorded in the receipt. They do not make the in-process
execution of candidate code a trusted boundary; the independent lead/CTO Read
review of the candidate source remains required.
"""

import ast
from pathlib import Path

DENIED_MODULES = {
    "unittest",
    "importlib",
    "builtins",
    "ctypes",
    "gc",
    "inspect",
    "atexit",
    "signal",
    "threading",
    "_thread",
    "multiprocessing",
    "subprocess",
    "socket",
    "code",
    "codeop",
    "runpy",
    "marshal",
    "faulthandler",
    "tracemalloc",
    "site",
    "sitecustomize",
    "usercustomize",
}
DENIED_SYS_ATTRIBUTES = {
    "modules",
    "meta_path",
    "path_hooks",
    "path_importer_cache",
    "settrace",
    "setprofile",
    "addaudithook",
    "_getframe",
    "excepthook",
    "displayhook",
    "stdout",
    "stderr",
    "stdin",
    "__stdout__",
    "__stderr__",
    "exit",
    "path",
}
DENIED_NAMES = {
    "__import__",
    "exec",
    "eval",
    "compile",
    "globals",
    "locals",
    "vars",
    "setattr",
    "delattr",
    "__builtins__",
    "__loader__",
    "__spec__",
    "breakpoint",
}
DENIED_DUNDER = {
    "__dict__",
    "__class__",
    "__subclasses__",
    "__globals__",
    "__code__",
    "__closure__",
    "__builtins__",
}


def fixed_test_ids(public_path):
    """unittest IDs of the frozen test_public.py: module.Class.method, by AST only."""
    tree = ast.parse(Path(public_path).read_bytes(), filename=str(public_path))
    ids = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [
            base.id
            if isinstance(base, ast.Name)
            else base.attr
            if isinstance(base, ast.Attribute)
            else ""
            for base in node.bases
        ]
        if "TestCase" not in bases:
            continue
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith(
                "test"
            ):
                ids.append("test_public." + node.name + "." + item.name)
    if not ids:
        raise ValueError("Frozen public suite defines no TestCase test methods")
    return sorted(ids)


def _attribute_chain(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return list(reversed(parts))
    return None


def candidate_source_guard(task_root, *, exclude=("test_public.py",)):
    """Static deny-list scan of every candidate .py in the task root."""
    task_root = Path(task_root)
    violations = []
    for path in sorted(task_root.glob("*.py")):
        if path.name in exclude:
            continue
        try:
            tree = ast.parse(path.read_bytes(), filename=str(path))
        except SyntaxError as error:
            violations.append(
                {
                    "file": path.name,
                    "line": error.lineno,
                    "reason": "syntax error: " + str(error.msg),
                }
            )
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in DENIED_MODULES:
                        violations.append(
                            {
                                "file": path.name,
                                "line": node.lineno,
                                "reason": "import " + alias.name,
                            }
                        )
            elif isinstance(node, ast.ImportFrom):
                if (node.module or "").split(".")[0] in DENIED_MODULES or node.level:
                    violations.append(
                        {
                            "file": path.name,
                            "line": node.lineno,
                            "reason": "from " + str(node.module) + " import",
                        }
                    )
                for alias in node.names:
                    if alias.name in DENIED_SYS_ATTRIBUTES and (node.module or "") == "sys":
                        violations.append(
                            {
                                "file": path.name,
                                "line": node.lineno,
                                "reason": "from sys import " + alias.name,
                            }
                        )
            elif isinstance(node, ast.Attribute):
                chain = _attribute_chain(node)
                if (
                    chain
                    and chain[0] == "sys"
                    and len(chain) > 1
                    and chain[1] in DENIED_SYS_ATTRIBUTES
                ):
                    violations.append(
                        {"file": path.name, "line": node.lineno, "reason": ".".join(chain)}
                    )
                elif node.attr in DENIED_DUNDER:
                    violations.append(
                        {"file": path.name, "line": node.lineno, "reason": "attribute " + node.attr}
                    )
            elif isinstance(node, ast.Name) and node.id in DENIED_NAMES:
                violations.append(
                    {"file": path.name, "line": node.lineno, "reason": "name " + node.id}
                )
    return violations
