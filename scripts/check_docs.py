"""Validate local documentation without installing the FIAGA application."""

import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

INLINE_LINK = re.compile(r"\]\((?:<([^>\n]+)>|([^\s)]+))(?:\s+\"[^\"\n]*\")?\)")


def check_file(path, root):
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        raise ValueError("archivo vacío")
    if path.suffix.lower() == ".json":
        json.loads(text)
    if path.suffix.lower() == ".svg":
        ET.fromstring(text)
    if path.suffix.lower() != ".md":
        return
    for match in INLINE_LINK.finditer(text):
        url = urlsplit(match[1] or match[2])
        if url.scheme or url.netloc or not url.path:
            continue
        relative = unquote(url.path)
        folder = root if relative.startswith("/") else path.parent
        target = (folder / relative.lstrip("/")).resolve()
        if not target.is_relative_to(root) or not target.exists():
            line = text.count("\n", 0, match.start()) + 1
            raise ValueError(f"enlace local inválido en la línea {line}")


def main():
    root = Path.cwd()
    tracked = subprocess.check_output(["git", "ls-files", "-z"]).split(b"\0")
    count = 0
    errors = []
    for name in tracked:
        if not name:
            continue
        path = Path(name.decode("utf-8"))
        if path.suffix.lower() not in {".md", ".rst"} and not (
            path.parts[0] == "docs" and path.suffix.lower() in {".txt", ".json", ".html", ".svg"}
        ):
            continue
        try:
            check_file(path, root)
        except (OSError, ValueError, ET.ParseError) as exc:
            errors.append(f"{path}: {exc}")
        count += 1
    if errors:
        sys.exit("\n".join(errors))
    print(f"{count} documentos revisados, sin errores de formato o enlaces locales.")


if __name__ == "__main__":
    main()
