"""Take one unused name out of its import when the module is Python's own; abstain on any shape with no settled answer.
It cuts bytes, so every byte that stays is the file's own. The card's fix cases show each shape."""
import ast
import codecs
import json
import re
import sys
import tokenize
from pathlib import Path
from unicodedata import normalize

GLOB = {"**/": "(?:[^/]+/)*", "**": ".+", "*": "[^/]*", "?": "[^/]"}


def abstain(why):
    print(json.dumps({"abstain": why}))
    sys.exit()


def read(raw, why):  # the encoding, the text and the tree that Python reads in these bytes, which must be UTF-8
    try:  # without \r, because Python 3.11 misses a last backslash before one
        codec = codecs.lookup(tokenize.detect_encoding(iter(raw.splitlines(True)).__next__)[0]).name
        text = raw.decode(codec)
        return (codec, text, ast.parse(text.replace("\r\n", "\n"))) if text == raw.decode("utf-8-sig") else abstain(why)
    except (SyntaxError, ValueError, LookupError):
        abstain(why)


def words(text):
    return re.findall(r"\w+", normalize("NFKC", text))


asked = json.load(sys.stdin)
path, _, name = asked["finding"].removesuffix(" is imported and never used").rpartition(": ")
allow = [re.sub(r"\*\*/?|.", lambda bit: GLOB.get(bit[0]) or re.escape(bit[0]), glob) for glob in asked["allow"]]
if (not any(re.fullmatch(glob, path, re.DOTALL) for glob in allow) or re.search(r"[\ud800-\udfff]", path)  # not UTF-8
        or re.match("[.][gG](?:[iI]\u0307?|[\u0130\u0131])[tT][hH][uU][bB]/", path)):  # .github, as the engine has it
    abstain("the fixer may not write this file")
data = Path(path).read_bytes()
encoding, text, tree = read(data, "the file is not UTF-8, or reads otherwise in the encoding it declares")
names = [(alias.asname or alias.name.split(".")[0], alias, node) for node in tree.body
         if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names]
if len(found := [(alias, node) for bound, alias, node in names if bound == name]) != 1:
    abstain("two items bind the name")
item, node = found[0]
top, *parts = (item.name if isinstance(node, ast.Import) else "." * node.level + (node.module or "")).split(".")
own = {part for file in Path().rglob("*.py") for part in (file.stem, file.parent.name)}  # its modules, packages
if top not in sys.stdlib_module_names or top not in sys.builtin_module_names and own & {top, *parts, item.name}:
    abstain("the module is not the standard library's, or may be the project's own")
at = tree.body.index(node)
lines = text.encode().splitlines(True)
first, last = node.lineno - 1, node.end_lineno
if [len(read(b"".join(lines[:end]), "a line runs on into the next")[2].body) for end in (first, last)] != [at, at + 1]:
    abstain("the statement shares a line with another")
if len(node.names) == 1:
    del lines[first:last]
elif last - first == 1:  # the last item goes with the comma before it, any other with the one after it
    start, comma = (node.names[-2].end_col_offset, b"") if item is node.names[-1] else (item.col_offset, rb",[ \t\f]*")
    lines[first] = lines[first][:start] + re.sub(comma, b"", lines[first][item.end_col_offset:], count=1)
elif (any(one.end_lineno == two.lineno for one, two in zip(node.names, node.names[1:]))
        or not re.fullmatch(rb"[^,()\\#]+,?[ \t\f]*(?:#.*)?[\r\n]*", lines[item.lineno - 1])):
    abstain("the names do not stand one on each line")
else:
    del lines[item.lineno - 1]
new = data[:len(data) - len(text.encode())] + b"".join(lines)  # a byte order mark is in data and not in text
if new.endswith((b"\r", b"\n")) and not data.endswith((b"\r", b"\n")):
    abstain("the file has no last line end, and would gain one")
coding, now, after = read(new, "without it, the file is no Python")
node.names.remove(item)
if ((coding, ast.get_docstring(after)) != (encoding, ast.get_docstring(tree))
        or node.names and ast.dump(after.body[at]) != ast.dump(node)):
    abstain("without it, Python would read another encoding, docstring or import")
old, now = words(text), words(now)
for bound, _, one in names:
    if one is not node and old.count(bound) > now.count(bound) <= words(ast.get_source_segment(text, one)).count(bound):
        abstain("the name of another import would stand nowhere else in the file")
answer = json.dumps({"files": {path: new.decode()}}, ensure_ascii=False).encode() + b"\n"
if len(answer) > 1_000_000:  # the engine takes no more
    abstain("the file is too long for an answer")
sys.stdout.buffer.write(answer)
