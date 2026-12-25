"""Relacionar actas de posesión nativas con un nombramiento único del archivo."""

import argparse
import hashlib
import json
import re
from contextlib import closing
from pathlib import Path

import pymupdf

from pqrs_claro.source_validity import parse_date_text
from scripts.install_institutional import install
from scripts.wave2 import ensure_stage, readonly

_DATE = r"\d{1,2} de [a-záéíóú]+ de \d{4}"
_REFERENCE = re.compile(r"resolución rectoral\s+(\d+)\s+(?:del?\s+)?(" + _DATE + r")", re.I)
_WITNESS = re.compile(
    r"En la ciudad [^;]{2,75}? el día (" + _DATE + r"); se presentó a la División de "
    r"Talento Humano de la Universidad de Antioquia ([^\d,;]{5,95}?) "
    r"quien se identifica con cédula de ciudadanía número [\d., ]+"
    r"(para tomar posesión de su cargo en virtud de lo dispuesto en la "
    r"Resolución Rectoral \d+ del " + _DATE + r"\.)",
    re.I,
)
_EFFECTS = re.compile(
    r"La presente acta surte efectos a partir del ("
    + _DATE
    + r"), fecha en la cual el empleado público iniciará su labor\.",
    re.I,
)


def project(text, appointments):
    spans, words = [], []
    offset = 0
    for i, line in enumerate(text.splitlines(), 1):
        line = " ".join(line.split())
        if line:
            spans.append((offset, offset + len(line), i))
            words.append(line)
            offset += len(line) + 1
    full = " ".join(words)
    if not re.search(r"\bACTA DE POSESIÓN\b", full[:300], re.I):
        return None
    matches, dates = list(_WITNESS.finditer(full)), list(_EFFECTS.finditer(full))
    if len(matches) != 1 or len(dates) != 1 or matches[0].end() > dates[0].start():
        return None
    m, effective = matches[0], dates[0]
    act = _REFERENCE.search(m[3])
    day, since = parse_date_text(m[1]), parse_date_text(effective[1])
    if not act or not day or not since or day != since:
        return None
    number, issued = act[1], parse_date_text(act[2])
    if not issued or issued[1] > day[0]:
        return None
    links = []
    for title, body in appointments:
        ref = _REFERENCE.search(body)
        if (
            ref
            and int(ref[1]) == int(number)
            and parse_date_text(ref[2]) == issued
            and re.search(
                r"\b(?:nombrar|designar|encargar)\s+(?:(?:al|a la|a)\s+)?(?:señor[a]?\s+)?"
                + re.escape(m[2])
                + r"(?=\s*,)",
                body,
                re.I,
            )
        ):
            links.append(title)
    if len(links) != 1 or " - " not in links[0]:
        return None
    topic = links[0].split(" - ", 1)[1]

    def location(match, part):
        lines = [i for a, b, i in spans if a < match.end() and b > match.start()]
        return dict(page=1, line_start=min(lines), line_end=max(lines), part=part)

    excerpt = "\n".join(
        (
            "[Extracto de la página 1. Posesión y efectos.]",
            full[m.start() : m.end(2)] + " […] " + m[3],
            effective[0],
        )
    )
    if re.search(r"@|\d{7}|cédula|teléfono", excerpt, re.I):
        return None
    date = str(day[0])
    return dict(
        scope="possession",
        title=f"Acta de posesión del {date} - {topic}",
        doc_date=date,
        year=int(date[:4]),
        topic=topic,
        kind="Acta de posesión",
        pages=[1],
        ranges=[location(m, "possession"), location(effective, "effects")],
    ), excerpt


def build(work, archive):
    corpus = work / "corpus"
    ensure_stage(corpus)
    root = archive.resolve(strict=True) / "P3"
    docs = []
    with (
        closing(readonly(corpus / "corpus_master.sqlite")) as master,
        closing(readonly(corpus / "corpus_text.sqlite")) as blocks,
    ):
        for did, title in master.execute("""SELECT doc_id,title FROM documents
            WHERE doc_family='institutional_act' AND case_id IS NULL AND is_latest=1
            AND sensitivity='institutional_general'"""):
            for (body,) in blocks.execute(
                "SELECT clean_text FROM document_blocks WHERE doc_id=?", (did,)
            ):
                docs.append((title, " ".join(body.split())))
        candidates = master.execute("""SELECT sha256,bytes FROM documents WHERE doc_family='act'
            AND lane='documental' AND text_origin='native' AND needs_review=0 AND is_latest=1
            AND sensitivity='institutional_general' AND lower(title) LIKE '%posesi%'
            AND case_id IS NULL AND ext='.pdf'""").fetchall()
    rows = []
    for sha, size in candidates:
        if not re.fullmatch("[a-f0-9]{64}", sha):
            continue
        source = root / sha[:2] / (sha + ".pdf")
        if not source.is_file() or source.resolve() != source or source.stat().st_size != size:
            continue
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError("Cambió un original.")
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or not len(pdf):
                continue
            item = project(pdf[0].get_text(), docs)
        if item:
            meta, text = item
            blob = text.encode("utf8")
            rows.append(
                (
                    dict(
                        **meta,
                        filename="Acta-" + sha[:20] + ".txt",
                        sha256=hashlib.sha256(blob).hexdigest(),
                        original_sha256=sha,
                        original_path=str(source),
                        original_bytes=size,
                    ),
                    blob,
                )
            )
    print("Candidatos", len(candidates), "actas enlazadas", len(rows))
    if not rows:
        return
    dest = work / "institucional"
    dest.mkdir()
    manifest = work / "institucional.jsonl"
    with manifest.open("x", encoding="utf8") as f:
        for meta, blob in rows:
            (dest / meta["filename"]).write_bytes(blob)
            print(json.dumps(meta, ensure_ascii=False), file=f)
    print(install(corpus, dest, manifest, root_id="archivo_8_posesiones"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    build(args.work.resolve(), args.archive)
