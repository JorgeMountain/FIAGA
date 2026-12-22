"""Reutilización de generaciones con corpus sintéticos, sin modelo o servicios remotos."""

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from pqrs_claro import corpus_vectors as cv


class Encoder:
    def __init__(self):
        self.seen = []

    def encode(self, texts):
        self.seen.extend(texts)
        return np.array(
            [
                np.frombuffer(hashlib.shake_256(t.encode()).digest(cv.DIM), dtype="u1")
                for t in texts
            ],
            dtype="<f4",
        )


def _sql(folder, name, script):
    with closing(sqlite3.connect(folder / f"{name}.sqlite")) as db:
        db.executescript(script)


@pytest.fixture
def corpus_pair(tmp_path, monkeypatch):
    old = tmp_path / "anterior"
    new = tmp_path / "nuevo"
    cache = tmp_path / "cache"
    model = cv._model_dir(cache)
    model.mkdir(parents=True)
    for name in cv.ARTIFACTS:
        (model / name).write_bytes(b"test")
    monkeypatch.setattr(cv, "ARTIFACTS", {n: cv._digest(model / n) for n in cv.ARTIFACTS})
    old.mkdir()
    _sql(
        old,
        "corpus_master",
        """
        CREATE TABLE documents(doc_id,sha256,title,lane,extract_status,is_latest,
                               catalog_validity,sensitivity);
        CREATE TABLE document_locations(doc_id,collection_id,is_active,sensitivity_override);
        CREATE TABLE collections(collection_id,default_sensitivity);
        INSERT INTO collections VALUES('doc','public_norm');
        INSERT INTO documents VALUES
          ('A','sha1','Archivo','documental','ready',1,'current','public_norm'),
          ('B','sha2','Norma','normative','ready',1,'current','public_norm'),
          ('C','sha3','Libro','tabular','ready',1,'current','public_norm');
        INSERT INTO document_locations SELECT doc_id,'doc',1,'public_norm' FROM documents;
    """,
    )
    _sql(
        old,
        "corpus_text",
        """
        CREATE TABLE document_blocks(doc_id,block_id,clean_text,seq);
        INSERT INTO document_blocks VALUES('A','q','Original',1),('A','s','   ',2),
                                           ('A','b','Segundo',3);
    """,
    )
    _sql(
        old,
        "normativa_estructurada",
        """
        CREATE TABLE norm_units(doc_id,unit_id,search_text,clean_text);
        INSERT INTO norm_units VALUES('B','01','Texto','Base'),('B','02','','Base 2');
    """,
    )
    _sql(
        old,
        "tabular_store",
        """
        CREATE TABLE workbook_sheets(sheet_id,doc_id,sheet_index,sheet_name);
        CREATE TABLE sheet_rows(sheet_id,excel_row_num,row_text);
        INSERT INTO workbook_sheets VALUES('hoja','C',1,'Resumen');
        INSERT INTO sheet_rows VALUES('hoja',2,'Fila 2'),('hoja',10,'Fila 10'),
                                     ('hoja',11,'Fila 11');
    """,
    )
    shutil.copytree(old, new)
    info = cv.build_index(old, cache, encoder=Encoder())
    assert info["total"] == 7 and "reused" not in info
    return old, new, cache, info


def test_identical_generation_needs_no_encoding(corpus_pair):
    old, new, cache, info = corpus_pair
    enc = Encoder()
    reused = cv.build_index(new, cache, encoder=enc, reuse_from=old)
    assert reused["files"] == info["files"]
    assert reused["reused"] == 7 and reused["encoded"] == 0
    assert not enc.seen


@pytest.mark.parametrize(
    "base,change,expected",
    [
        ("corpus_master", "UPDATE documents SET title='Nuevo' WHERE doc_id='C'", 3),
        ("corpus_master", "UPDATE documents SET sha256='otro' WHERE doc_id='A'", 2),
        ("corpus_text", "UPDATE document_blocks SET block_id='n' WHERE seq=1", 1),
        ("corpus_text", "UPDATE document_blocks SET clean_text='Nuevo OCR' WHERE seq=3", 1),
        ("normativa_estructurada", "UPDATE norm_units SET clean_text='V' WHERE unit_id='01'", 0),
        ("normativa_estructurada", "UPDATE norm_units SET search_text='X' WHERE unit_id='02'", 1),
        ("tabular_store", "UPDATE workbook_sheets SET sheet_name='Modificado'", 3),
        ("tabular_store", "INSERT INTO sheet_rows VALUES('hoja',4,'Fila 4')", 1),
        ("tabular_store", "DELETE FROM sheet_rows WHERE excel_row_num=2", 0),
    ],
)
def test_only_exact_units_reused(corpus_pair, base, change, expected):
    old, new, cache, _ = corpus_pair
    _sql(new, base, change)
    enc = Encoder()
    info = cv.build_index(new, cache, encoder=enc, reuse_from=old)
    reference = cv.build_index(new, cache, encoder=Encoder())
    assert len(enc.seen) == info["encoded"] == expected
    assert info["encoded"] + info["reused"] == info["total"]
    assert info["files"] == reference["files"]


def test_added_removed_and_restricted_documents(corpus_pair):
    old, new, cache, _ = corpus_pair
    _sql(
        new,
        "corpus_master",
        """
        UPDATE documents SET sensitivity='restricted_pii' WHERE doc_id='A';
        UPDATE document_locations SET is_active=0 WHERE doc_id='B';
        INSERT INTO documents VALUES('D','sha1','Archivo','documental','ready',1,'current',
                                     'public_norm');
        INSERT INTO document_locations VALUES('D','doc',1,'public_norm');
    """,
    )
    _sql(new, "corpus_text", "INSERT INTO document_blocks VALUES('D','q','Original',1);")
    info = cv.build_index(new, cache, encoder=Encoder(), reuse_from=old)
    assert (info["encoded"], info["reused"]) == (1, 3)
    assert info["files"] == cv.build_index(new, cache, encoder=Encoder())["files"]


@pytest.mark.parametrize("damage", ["keys", "model", "stamp", "wrong_key", "late"])
def test_invalid_or_changed_source_never_published(corpus_pair, damage):
    old, new, cache, info = corpus_pair
    pointer = old / "vector_index" / "current.json"
    keys = old / "vector_index" / info["generation"] / "keys.bin"
    if damage in ("keys", "wrong_key"):
        keys.write_bytes(b"3" + keys.read_bytes()[1:])
        if damage == "wrong_key":
            info["files"]["keys.bin"] = cv._digest(keys)
            pointer.write_text(json.dumps(info), encoding="utf-8")
    if damage == "model":
        (cv._model_dir(cache) / "tokenizer.json").write_bytes(b"otro")
    if damage == "stamp":
        _sql(old, "corpus_master", "UPDATE documents SET is_latest=0")

    def progress(_):
        if damage == "late":
            info["source"] = "cambio"
            pointer.write_text(json.dumps(info), encoding="utf-8")

    with pytest.raises(ValueError):
        cv.build_index(new, cache, encoder=Encoder(), progress=progress, reuse_from=old)
    assert not (new / "vector_index" / "current.json").exists()
