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
    try:
        codec = codecs.lookup(tokenize.detect_encoding(iter(raw.splitlines(True)).__next__)[0]).name
        text = raw.decode(codec)
        unix = text.replace("\r\n", "\n")  # 3.11 misses a backslash before \r, Python's readers differ on a lone one
        return (codec, text, ast.parse(unix)) if text == raw.decode("utf-8-sig") and "\r" not in unix else abstain(why)
    except (SyntaxError, ValueError, LookupError):
        abstain(why)


def views(text):  # as the detector has them: as written, as Python spells names, and so word by word
    return text, normalize("NFKC", text), normalize("NFC", re.sub(r"\w+", lambda bit: normalize("NFKC", bit[0]), text))


asked = json.load(sys.stdin)
path, _, name = asked["finding"].removesuffix(" is imported and never used").rpartition(": ")
allow = [re.sub(r"\*\*/?|.", lambda bit: GLOB.get(bit[0]) or re.escape(bit[0]), glob) for glob in asked["allow"]]
if (not any(re.fullmatch(glob, path, re.DOTALL) for glob in allow) or re.search(r"[\ud800-\udfff]", path)  # not UTF-8
        or re.match("[.][gG](?:[iI]\u0307?|[\u0130\u0131])[tT][hH][uU][bB]/", path)):  # .github, as the engine has it
    abstain("the fixer may not write this file")
data = Path(path).read_bytes()
encoding, text, tree = read(data, "the file is not UTF-8, declares an encoding that reads otherwise, or has a lone \\r")
found = [(alias, node) for node in tree.body if isinstance(node, ast.Import | ast.ImportFrom)
         for alias in node.names if (alias.asname or alias.name.split(".")[0]) == name]
item, node = found[0] if len(found) == 1 else abstain("two items bind the name")
top, *parts = (item.name if isinstance(node, ast.Import) else "." * node.level + (node.module or "")).split(".")
own = {part for file in Path().rglob("*.py") for part in (file.stem, *file.parent.parts)}  # and every folder above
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
        or not re.fullmatch(rb"[^,()\\#]+,?[ \t\f]*(?:#.*)?\r?\n", lines[item.lineno - 1])):
    abstain("the names do not stand one on each line")
else:
    del lines[item.lineno - 1]
new = data[:len(data) - len(text.encode())] + b"".join(lines)  # a byte order mark is in data and not in text
coding, left, after = read(new, "without it, the file is no Python")
node.names.remove(item)
sub = rf"(?<![\w.]){top}\s*\.\s*{[*parts, item.name][0]}(?!\w)"  # as xml.dom, which `import xml` alone does not load
if ((coding, ast.get_docstring(after)) != (encoding, ast.get_docstring(tree))
        or new.endswith(b"\n") > data.endswith(b"\n") or node.names and ast.dump(after.body[at]) != ast.dump(node)
        or top not in ("os", "sys") and re.search(sub, left) and not re.search(rf"^(?:import|from) {sub}", left, re.M)):
    abstain("without it, the file would gain a last line end, another encoding, docstring or import, or lose a module")
for one in ast.walk(tree):
    for alias in one.names if isinstance(one, ast.Import | ast.ImportFrom) and one is not node else ():
        typed = re.split(r"[\s.\\]+", ast.get_source_segment(text, alias))[-1 if alias.asname else 0]
        word = re.compile(rf"(?<!\w)(?:{re.escape(typed)}|{re.escape(alias.asname or alias.name.split('.')[0])})(?!\w)")
        uses = [[len(word.findall(v)) for v in views(part)] for part in (text, left, ast.get_source_segment(text, one))]
        if alias.name != "*" and any(was > stays <= its for was, stays, its in zip(*uses)):
            abstain("the name of another import would stand nowhere else in the file")
answer = json.dumps({"files": {path: new.decode()}}, ensure_ascii=False).encode() + b"\n"
sys.stdout.buffer.write(answer if len(answer) <= 1_000_000 else abstain("the file is too long for the engine"))
