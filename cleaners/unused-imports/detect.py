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


def spellings(text):
    """text as written, as Python spells names (NFKC), and so word by word, where a sign as in os™ adds no letters."""
    by_word = re.sub(r"\w+", lambda word: normalize("NFKC", word[0]), text)
    return text, normalize("NFKC", text), normalize("NFC", by_word)  # NFC: an accent joins the word before it


def mentions(name, texts):
    """How often name stands as a whole word in each of the spellings of a text."""
    # not \b, which finds no edge after a name that ends in a combining sign
    return [len(re.findall(rf"(?<!\w){re.escape(word)}(?!\w)", text)) if word in text else 0  # `in` first: it is fast
            for word, text in zip(spellings(name), texts)]


paths = sorted({path for path in sys.stdin.read().splitlines() if path.endswith(".py")})
if missing := sum(not Path(path).is_file() for path in paths):
    sys.exit(f"{missing} listed Python file(s) are not in this copy, so what they take from the others cannot be told")

warnings.simplefilter("ignore")  # what Python says about a file it parses would stand beside the reason on stderr
texts, imports, unreadable = {}, {}, 0
takers = defaultdict(set)  # (last part of a module, name) -> the files that import that name from it
for path in paths:
    try:
        with tokenize.open(path) as file:  # decodes as the file declares
            text = file.read()
        tree = ast.parse(text)
    except (SyntaxError, ValueError, LookupError, RecursionError, MemoryError):
        unreadable += 1
        continue
    texts[path] = spellings(text)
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
    text, module, unused = texts[path][0], basename(path).removesuffix(".py"), set()
    parsed = normalize("NFKC", module)  # as the parser spells it in another file's import
    for node in imports[path]:
        own_lines = "\n".join(text.split("\n")[node.lineno - 1:node.end_lineno]).lower()
        if "noqa" in own_lines or "unused-import" in own_lines:
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "__future__" and not node.level:
            continue
        statement = spellings(ast.get_source_segment(text, node))
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            if name == "*" or alias.asname == alias.name:
                continue
            if any(found > own for found, own in zip(mentions(name, texts[path]), mentions(name, statement))):
                continue
            taken = (takers[parsed, name] | takers[parsed, "*"]) - {path}
            others = (texts[other] for other in paths if other != path)
            if not taken and not any(any(mentions(f"{module}.{name}", other)) for other in others):
                unused.add(name)
    for name in sorted(unused):
        print(f"{path}: {name} is imported and never used")
