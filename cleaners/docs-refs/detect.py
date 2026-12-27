"""Print each relative link in a tracked Markdown file that names no tracked file or folder."""
import re
import sys
from pathlib import Path
from posixpath import dirname, join, normpath
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from check_docs import SCHEME, links  # noqa: E402

paths = set(sys.stdin.read().splitlines())
folders = {str(parent) for path in paths for parent in Path(path).parents}

for doc in sorted(p for p in paths if p.endswith(".md") and Path(p).is_file()):
    for number, target, _ in links(doc, Path(doc).read_text(encoding="utf-8", errors="replace")):
        # [a](<my file.md>), [a](b.md "Title"), [a](my%20file.md) and [a](/from/the/root.md) are all valid links.
        link = target.strip()
        link = link[1:].split(">")[0] if link.startswith("<") else link.split(" ")[0]
        if SCHEME.match(link.lower()):  # <https://a.b> and HTTPS://a.b, which links() takes for paths
            continue
        link = unquote(link.split("#")[0].split("?")[0])
        # A line reference under a user's home points to a local file, not the repo root.
        if re.fullmatch(r"/home/[^/]+/.+:[0-9]+", link):
            continue
        path = normpath(link.lstrip("/") or "." if link.startswith("/") else join(dirname(doc), link))
        # shortcut: a link out of the repo (GitHub's ../../issues) or with a parenthesis in its path is not checked.
        if not link or path == ".." or path.startswith("../") or "(" in link:
            continue
        if path not in paths and path not in folders:
            print(f"{doc}:{number}: link to '{target}' names no tracked file")
