"""Límites compartidos de apartados explícitos, independientes del índice y la IA."""

import re

_MARK = re.compile(r"(?<!\S)(?:\((\d{1,2})\)|(\d{1,2})[.)])\s+")
_QUESTION = re.compile(r"¿[^¿?]{12,1500}\?")
_MAX_PARTS = 4


def _numbering(text):
    marks = list(_MARK.finditer(text))
    if 2 <= len(marks) <= _MAX_PARTS and [
        int(m[1] or m[2]) for m in marks
    ] == list(range(1, len(marks) + 1)):
        return marks
    return []


def explicit_components(text):
    """Apartados para la búsqueda, sin el preámbulo ni las marcas numéricas."""
    marks = _numbering(text)
    if marks:
        parts = [text[m.end():marks[i+1].start() if i+1 < len(marks) else None].strip()
                 for i, m in enumerate(marks)]
    else:
        parts = _QUESTION.findall(text)
        if _QUESTION.sub("", text).strip(" \n\t;,."):
            return ()
    if (2 <= len(parts) <= _MAX_PARTS and all(parts) and len(set(parts)) == len(parts)):
        return tuple(parts)
    return ()


def numbered_blocks(text):
    """Conservar todo el texto literal, incluidos encabezado y numeración."""
    marks = _numbering(text)
    if not marks:
        return (text,)
    # «Artículo 1. ... artículo 2. ...» no es necesariamente una enumeración.
    for m in marks:
        prefix = text[:m.start()].rstrip(" \t")
        if m[0].rstrip().endswith(".") and prefix and prefix[-1] not in "\n\r:?!;.":
            return (text,)
    bounds = [0, *(m.start() for m in marks[1:]), len(text)]
    blocks = tuple(text[a:b].strip() for a, b in zip(bounds, bounds[1:]))
    if any(not text[m.end():end].strip() for m, end in zip(marks, bounds[1:], strict=True)):
        return (text,)
    return blocks
