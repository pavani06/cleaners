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


def views(text):
    """text as written, as Python spells names (NFKC), and so word by word, where a sign as in os™ adds no letters."""
    by_word = re.sub(r"\w+", lambda word: normalize("NFKC", word[0]), text)
    return text, normalize("NFKC", text), normalize("NFC", by_word)  # NFC: an accent joins the word before it


def stands(names, text_views, own_views=("", "", "")):
    """True when a spelling of a name is a whole word in a view of a text, more often than in the same view of own."""
    words = {name: re.compile(rf"(?<!\w){re.escape(name)}(?!\w)") for name in names}  # \b misses combining signs
    return any(name in view and len(word.findall(view)) > len(word.findall(own))  # `in` first: it is fast
               for name, word in words.items() for view, own in zip(text_views, own_views))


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
    texts[path] = views(text)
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
        statement, bound, judged = views(ast.get_source_segment(text, node)), defaultdict(set), set()
        for alias in node.names:
            name, export = alias.asname or alias.name.split(".")[0], alias.asname == alias.name
            parts = re.split(r"[\s.\\]+", ast.get_source_segment(text, alias))  # as written: `a.b as c`, `a.b` or `b`
            bound[name] |= {name, parts[-1 if alias.asname else 0], parts[0] if export else name}
            if name != "*" and not export:  # an export, `x as x`, is kept on purpose: it only adds its spellings
                judged.add(name)
        for name in judged:  # one decision per name: one spelling cannot undo what another finds
            dotted = {f"{stem}.{spelling}" for stem in (module, parsed) for spelling in bound[name]}
            taken = (takers[parsed, name] | takers[parsed, "*"]) - {path}
            if not (stands(bound[name], texts[path], statement) or taken
                    or any(stands(dotted, texts[other]) for other in paths if other != path)):
                unused.add(name)
    for name in sorted(unused):
        print(f"{path}: {name} is imported and never used")
