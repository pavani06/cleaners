"""Take one unused name out of its import when the module is Python's own; abstain on any shape with no settled answer.
It cuts bytes, so every byte that stays is the file's own. The card's fix cases show each shape."""
import ast
import io
import json
import re
import sys
import tokenize
from pathlib import Path
from unicodedata import normalize

BLANK, END = rb"[ \t\f]*", rb"[ \t\f]*(?:#.*)?[\r\n]*"
GLOB = {"**/": "(?:[^/]+/)*", "**": ".+", "*": "[^/]*", "?": "[^/]"}


def abstain(why):
    print(json.dumps({"abstain": why}))
    sys.exit()


def covers(glob, path):
    return re.fullmatch(re.sub(r"\*\*/?|.", lambda bit: GLOB.get(bit[0]) or re.escape(bit[0]), glob), path, re.DOTALL)


def text_of(data):  # without a byte order mark
    try:
        text, declared = data.decode("utf-8-sig"), data.decode(tokenize.detect_encoding(io.BytesIO(data).readline)[0])
    except (SyntaxError, ValueError, LookupError):
        abstain("the file is not UTF-8, or declares an encoding that does not read it")
    return text if text == declared else abstain("the file reads otherwise in the encoding it declares")


def words(text):
    return re.findall(r"\w+", normalize("NFKC", text))


asked = json.load(sys.stdin)
path, _, name = asked["finding"].removesuffix(" is imported and never used").rpartition(": ")
if (not any(covers(glob, path) for glob in asked["allow"]) or re.search(r"[\ud800-\udfff]", path)  # a name not in UTF-8
        or re.match("\\.gi\u0307?thub/", path, re.IGNORECASE)):  # .github, as loosely as the engine compares it
    abstain("the fixer may not write this file")
data = Path(path).read_bytes()
text = text_of(data)
lines = re.findall(rb"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+", text.encode())  # as Python counts: a form feed ends no line
names = [(alias.asname or alias.name.split(".")[0], alias, node) for node in ast.parse(text).body
         if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names]
if len(found := [(alias, node) for bound, alias, node in names if bound == name]) != 1:
    abstain("two items bind the name")
item, node = found[0]
top = (item.name if isinstance(node, ast.Import) else "." * node.level + (node.module or "")).split(".")[0]
if top not in sys.stdlib_module_names or any(any(Path().rglob(file)) for file in (f"{top}.py", f"{top}/__init__.py")):
    abstain("the module is not the standard library's, or may be the project's own")
first, last = node.lineno - 1, node.end_lineno
if (not re.fullmatch(BLANK, lines[first][:node.col_offset]) or first and lines[first - 1].rstrip(b"\r\n").endswith(b"\\")
        or not re.fullmatch(BLANK + b";?" + END, lines[last - 1][node.end_col_offset:])):
    abstain("the statement shares a line with something else")
if len(node.names) == 1:
    if first and lines[last - 1][-1:] not in b"\r\n":
        abstain("the file has no last line end, and would gain one")
    del lines[first:last]
elif last - first == 1:
    one, two = node.names[-2:] if item is node.names[-1] else node.names[(at := node.names.index(item)):at + 2]
    if not re.fullmatch(b"," + BLANK, lines[first][one.end_col_offset:two.col_offset]):
        abstain("a blank stands before the comma")
    start, end = (one.col_offset, two.col_offset) if item is one else (one.end_col_offset, two.end_col_offset)
    lines[first] = lines[first][:start] + lines[first][end:]
elif any(re.match(BLANK + b",", line) for line in lines[first:last]) or not all(
        one.lineno == one.end_lineno and re.fullmatch(BLANK, lines[one.lineno - 1][:one.col_offset])
        and re.fullmatch(BLANK + b",?" + END, lines[one.lineno - 1][one.end_col_offset:]) for one in node.names):
    abstain("the names do not stand one on each line")
else:
    del lines[item.lineno - 1]
new = data[:len(data) - len(text.encode())] + b"".join(lines)
old, left = words(text), words(text_of(new))
for bound, _, other in names:
    if other is not node and old.count(bound) > left.count(bound) <= words(ast.get_source_segment(text, other)).count(bound):
        abstain("another import would lose the only mention of its name")
if len(answer := json.dumps({"files": {path: new.decode()}})) >= 1_000_000:  # the engine takes no more, line end included
    abstain("the file is too long for an answer")
print(answer)
