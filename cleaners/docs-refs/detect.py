"""Print each relative link in a tracked Markdown file that names no tracked file or folder.

Not checked: a link out of the repo, such as GitHub's ../../issues, and one with a backslash or unpaired parentheses.
"""
import re
import sys
from pathlib import Path
from posixpath import dirname, join, normpath
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from check_docs import CODE, SCHEME, prose  # noqa: E402

# [a](<my file.md>), [a](b.md "Title"), [a](a(b).md), [a](my%20file.md) and [a](/from/the/root.md) are all valid links.
LINK = re.compile(r"\]\(\s*(<[^<>]*>|(?:[^\s()]|\([^\s()]*\))*)(?:\s[^)]*)?\)")

paths = set(sys.stdin.read().splitlines())
folders = {str(parent) for path in paths for parent in Path(path).parents}

for doc in sorted(p for p in paths if p.endswith(".md") and Path(p).is_file()):
    for number, line in prose(Path(doc).read_text(encoding="utf-8", errors="replace")):
        for target in LINK.findall(CODE.sub("", line)):
            link = target[1:-1] if target.startswith("<") else target
            if SCHEME.match(link.lower()) or link.startswith("//") or "\\" in link:
                continue
            link = unquote(link.split("#")[0].split("?")[0])
            path = normpath(link.lstrip("/") or "." if link.startswith("/") else join(dirname(doc), link))
            if not link or path == ".." or path.startswith("../"):
                continue
            if path not in paths and path not in folders:
                print(f"{doc}:{number}: link to '{target}' names no tracked file")
