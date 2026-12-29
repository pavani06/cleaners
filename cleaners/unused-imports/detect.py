"""Print each name that a Python file imports at its top level and that stands nowhere else in the file.

A name counts wherever it stands, in a string or a comment too: the detector may miss an unused import rather than print
one that `__all__`, a quoted annotation or a doctest uses. Refuses when it cannot know: a listed Python file is not in
this copy or cannot be read, and it may be the one that takes a name from another file.
"""
import ast
import re
import sys
import tokenize
import warnings
from collections import defaultdict
from pathlib import Path
from posixpath import basename
from unicodedata import normalize


def mentions(name, text):
    """How often name stands in text as a whole word, in the spelling Python gives to names (NFKC)."""
    return len(re.findall(rf"\b{re.escape(name)}\b", normalize("NFKC", text)))


paths = sorted({path for path in sys.stdin.read().splitlines() if path.endswith(".py")})
if missing := sum(not Path(path).is_file() for path in paths):
    sys.exit(f"{missing} listed Python file(s) are not in this copy, so what they take from the others cannot be told")

warnings.simplefilter("ignore")  # what Python says about a file it parses would stand beside the reason on stderr
texts, imports, unreadable = {}, {}, 0
takers = defaultdict(set)  # (last part of a module, name) -> the files that import that name from it
for path in paths:
    try:
        with tokenize.open(path) as file:  # decodes as the file declares
            texts[path] = file.read()
        tree = ast.parse(texts[path])
    except (SyntaxError, ValueError, LookupError, RecursionError, MemoryError):
        unreadable += 1
        continue
    imports[path] = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                takers[node.module.split(".")[-1], alias.name].add(path)
if unreadable:
    sys.exit(f"{unreadable} listed Python file(s) do not decode or do not parse, so what they use cannot be told")

for path in paths:
    if basename(path) in ("__init__.py", "conftest.py"):  # they import for others to use
        continue
    text, module, unused = texts[path], basename(path).removesuffix(".py"), set()
    for node in imports[path]:
        own_lines = "\n".join(text.split("\n")[node.lineno - 1:node.end_lineno]).lower()
        if "noqa" in own_lines or "unused-import" in own_lines or getattr(node, "module", "") == "__future__":
            continue
        statement = ast.get_source_segment(text, node)
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            if name == "*" or alias.asname == alias.name or mentions(name, text) > mentions(name, statement):
                continue
            taken = (takers[module, name] | takers[module, "*"]) - {path}
            if not taken and not any(mentions(f"{module}.{name}", texts[other]) for other in paths if other != path):
                unused.add(name)
    for name in sorted(unused):
        print(f"{path}: {name} is imported and never used")
