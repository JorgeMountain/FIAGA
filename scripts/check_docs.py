"""Validate local documentation without installing the FIAGA application."""

import json
import posixpath
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

INLINE_LINK = re.compile(r"\]\((?:<([^>\n]+)>|([^\s)]+))(?:\s+\"[^\"\n]*\")?\)")


FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+)")
# The diagram viewers build links from repository paths prefixed with @.
DIAGRAM_DOC = re.compile(r"@((?:docs/[\w./-]+|README)\.md)\b")


def markdown_anchors(text):
    """Read ATX headings, including repeated titles, outside fenced code."""
    anchors = set()
    fence = None
    for line in text.splitlines():
        if fence:
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = None
            continue
        if match := FENCE.match(line):
            fence = match[1]
        elif match := HEADING.match(line):
            heading = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", match[1].strip())
            slug = re.sub(r"[^\w -]", "", heading.lower()).strip().replace(" ", "-")
            candidate = slug
            index = 0
            while candidate in anchors:
                index += 1
                candidate = f"{slug}-{index}"
            anchors.add(candidate)
    return anchors


def check_file(path, root, tracked=None):
    root = root.resolve()
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        raise ValueError("archivo vacío")
    suffix = path.suffix.lower()
    if suffix == ".json":
        json.loads(text)
    elif suffix == ".svg":
        ET.fromstring(text)
    elif suffix == ".html":
        for match in DIAGRAM_DOC.finditer(text):
            if not (root / match[1]).is_file() or (tracked is not None and match[1] not in tracked):
                raise ValueError(f"documento de diagrama inexistente: {match[1]}")
    if suffix != ".md":
        return
    source = path.resolve().relative_to(root).as_posix()
    for match in INLINE_LINK.finditer(text):
        url = urlsplit(match[1] or match[2])
        if url.scheme or url.netloc:
            continue
        relative = unquote(url.path)
        folder = "" if relative.startswith("/") else posixpath.dirname(source)
        name = source
        if relative:
            name = posixpath.normpath(posixpath.join(folder, relative.lstrip("/")))
        target = (root / name).resolve()
        line = text.count("\n", 0, match.start()) + 1
        if (not target.is_relative_to(root) or not target.exists()
                or (tracked is not None and name not in tracked)):
            raise ValueError(f"enlace local inválido en la línea {line}: {name}")
        if url.fragment and target.suffix.lower() == ".md" and target.is_file():
            anchors = markdown_anchors(target.read_text(encoding="utf-8-sig"))
            if unquote(url.fragment) not in anchors:
                raise ValueError(f"ancla inválida en la línea {line}: {name}#{url.fragment}")


def main():
    root = Path.cwd().resolve()
    files = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    # Compare paths with Git's exact spelling even on case-insensitive Windows.
    paths = [Path(name) for name in files if name]
    tracked = {item.as_posix() for path in paths for item in (path, *path.parents)}
    count = 0
    errors = []
    for path in paths:
        if path.suffix.lower() not in {".md", ".rst"} and not (
            path.parts[0] == "docs" and path.suffix.lower() in {".txt", ".json", ".html", ".svg"}
        ):
            continue
        try:
            check_file(path, root, tracked)
        except (OSError, ValueError, ET.ParseError) as exc:
            errors.append(f"{path}: {exc}")
        count += 1
    if errors:
        sys.exit("\n".join(errors))
    print(f"{count} documentos revisados, sin errores de formato o enlaces locales.")


if __name__ == "__main__":
    main()
