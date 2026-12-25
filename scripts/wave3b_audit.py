"""Cotejo local del espejo con su catálogo y el índice FIAGA. Nunca edita el archivo.

Con PYTHONPATH=src ejecutar python scripts/wave3b_audit.py en la máquina del archivo.
Las rutas originales y el detalle por subcarpeta solo deben quedar en el SQLite privado.
Los resúmenes no incluyen nombres de ficheros, rutas originales ni texto documental.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path

from pqrs_claro.wave2_archive import (
    _YEAR,
    ARCHIVE,
    PG_DIR,
    _load_localpg_module,
    _private_file,
    _snapshot,
    classify,
)

OUTPUT = Path("D:/fiaga_ola3b/audit")
CORPUS = Path("D:/fiaga_ola3_recovery/corpus")
FOLDERS = ("P1", "P2", "P3", "sin_prioridad")


@contextmanager
def building(path):
    """Una interrupción no publica un inventario parcial ni sobreescribe otro."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError("Indique un directorio nuevo para la auditoría.")
    tmp = path.with_suffix(".building")
    _private_file(tmp)
    with closing(sqlite3.connect(tmp, uri=True)) as db:
        db.executescript(
            "PRAGMA temp_store=MEMORY; PRAGMA journal_mode=MEMORY; PRAGMA cache_size=-196608;"
        )
        yield db
        db.commit()
        if db.execute("pragma main.quick_check").fetchall() != [("ok",)]:
            raise ValueError("No se pudo validar el inventario.")
    tmp.rename(path)


def walk(root):
    """No recorrer el sistema de gestión PostgreSQL, enlaces o puntos de reanálisis."""
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            info = current.lstat()
            if (
                stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                yield str(current), None, "enlace"
                continue
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if (
                            stat.S_ISLNK(info.st_mode)
                            or getattr(info, "st_file_attributes", 0)
                            & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        ):
                            yield entry.path, None, "enlace"
                        elif stat.S_ISDIR(info.st_mode):
                            stack.append(Path(entry.path))
                        elif stat.S_ISREG(info.st_mode):
                            yield entry.path, info.st_size, "archivo"
                        else:
                            yield entry.path, None, "especial"
                    except OSError:
                        yield entry.path, None, "error_fichero"
        except OSError:
            yield str(current), None, "error_carpeta"


def physical(path, archive=ARCHIVE):
    with building(path) as db:
        db.execute(
            "CREATE TABLE fisico(ruta_destino TEXT PRIMARY KEY COLLATE NOCASE, "
            "carpeta TEXT, bytes INTEGER, tipo TEXT) WITHOUT ROWID"
        )
        for folder in FOLDERS:
            db.executemany(
                "INSERT INTO fisico VALUES(?,?,?,?)",
                ((p, folder, n, t) for p, n, t in walk(archive / folder)),
            )
            db.commit()
            print("Inventario físico", folder, db.total_changes, flush=True)
        for f in archive.iterdir():
            if f.name not in (*FOLDERS, "gestion"):
                db.execute(
                    "INSERT INTO fisico VALUES(?,?,?,?)", (str(f), "otra", None, "raiz_no_prevista")
                )


SCHEMA = """
CREATE TABLE binarios(
    sha256 TEXT PRIMARY KEY CHECK(length(sha256)=64), prioridad INTEGER, bytes INTEGER,
    ruta_destino TEXT NOT NULL UNIQUE COLLATE NOCASE, verificado TEXT, origen_inicial INTEGER,
    extension TEXT, presente INTEGER DEFAULT 0, coincide_tamano INTEGER DEFAULT 0,
        coincide_nombre INTEGER,
    sha_releida INTEGER, sensible INTEGER, es_contrato INTEGER, es_financiero INTEGER,
        es_tesoreria INTEGER,
    es_sap INTEGER, doc_id TEXT, extract_status TEXT, text_origin TEXT, doc_derivado TEXT,
    pasajes INTEGER, motivo TEXT);
CREATE TABLE procedencias(
    id INTEGER PRIMARY KEY, sha256 TEXT, ruta_original TEXT, prioridad INTEGER, extension TEXT,
        bytes INTEGER,
    dependencia_en_ruta TEXT, coleccion_en_ruta TEXT, anios_en_ruta TEXT, estado TEXT,
        ruta_destino TEXT,
    categoria TEXT, sensible INTEGER, candidato INTEGER, motivos TEXT, directorio INTEGER,
    aprobado INTEGER, marcas INTEGER, motivo_omision TEXT, contrato INTEGER, financiero INTEGER,
    tesoreria INTEGER, sap INTEGER);
CREATE TABLE control(nombre TEXT PRIMARY KEY, valor TEXT);
"""

# 2 = término en el archivo. 1 = solo en la carpeta. No prueban contenido o pagos.
TREASURY = re.compile(
    r"(?<![a-z0-9])(?:tesorer[ií]a|comprobantes?|egresos?|giros?|transferencias? "
    r"(?:bancarias?|realizadas?)|desembolsos?|pagos? (?:efectivos?|realizados?|girados?)|"
    r"soportes? de pago)(?![a-z0-9])",
    re.I,
)
SAP = re.compile(r"(?<![a-z0-9])(?:sap|(?:45|80)\d{8})(?![a-z0-9])", re.I)


def signals(path, priority, folders):
    if not path:
        return ("sin_ruta", 0, 0, "[]", 0, 0, 0, 0)
    category, private, candidate, reasons = classify(path, priority, folders)
    flat = path.replace("\\", "/").replace("_", " ").replace("-", " ")
    filename = flat.rsplit("/", 1)[-1]

    def term(tag):
        return 2 if "nombre:" + tag in reasons else int("carpeta:" + tag in reasons)

    def strength(regex):
        return 2 if regex.search(filename) else int(bool(regex.search(flat)))

    return (
        category,
        private,
        candidate,
        reasons,
        term("contractual"),
        term("financiero"),
        strength(TREASURY),
        strength(SAP),
    )


def routes(rows):
    folders = {}
    for i, (
        rid,
        sha,
        path,
        priority,
        ext,
        size,
        state,
        target,
        directory,
        ok,
        flags,
        reason,
    ) in enumerate(rows, 1):
        category, private, candidate, reasons, *terms = signals(path, priority, folders)
        parent = path.rpartition("\\")[0] if path else None
        dependency = path.split("\\", 2)[1] if parent else None
        years = json.dumps(sorted(set(_YEAR.findall(path or ""))))
        yield (
            rid,
            sha,
            path,
            priority,
            ext,
            size,
            dependency,
            parent,
            years,
            state,
            target,
            category,
            int(bool(private or (flags & 1))),
            int(candidate and ok and bool(sha)),
            reasons,
            directory,
            ok,
            flags,
            reason,
            *terms,
        )
        if i % 100000 == 0:
            print("Rutas leídas", i, flush=True)


def binaries(rows, archive):
    for sha, priority, size, path, stamp, rid in rows:
        p = Path(path)
        valid = (
            p.is_relative_to(archive / FOLDERS[priority - 1])
            and ".." not in p.parts
            and p.stem.lower() == sha
            and re.fullmatch("[0-9a-f]{64}", sha) is not None
        )
        yield sha, priority, size, path, stamp.isoformat(), rid, p.suffix[1:].lower(), int(valid)


def capture(db, pg_dir=PG_DIR, archive=ARCHIVE):
    db.executescript(SCHEMA)
    pg = _load_localpg_module(pg_dir)
    if pg.DB != "archivo_universitario":
        raise ValueError("Base de archivo inesperada.")
    with _snapshot(pg) as source:
        for table in (
            "rutas_origen",
            "binarios",
            "procedencias",
            "incidencias_copia",
            "incidencias_cotejo",
            "reservas",
        ):
            count = source.execute(f"select count(*) from {table}").fetchone()[0]
            db.execute("insert into control values (?,?)", ("pg_" + table, count))
        db.execute(
            "insert into control values ('instante_pg',?)",
            (source.execute("select transaction_timestamp()").fetchone()[0].isoformat(),),
        )
        with source.cursor(name="fiaga_binarios", binary=True) as cursor:
            cursor.itersize = 5000
            cursor.execute(
                "select sha256,prioridad,bytes,ruta_destino,verificado,origen_inicial "
                "from binarios order by sha256"
            )
            db.executemany(
                "INSERT INTO binarios(sha256,prioridad,bytes,ruta_destino,verificado,"
                "origen_inicial,extension,coincide_nombre) VALUES(?,?,?,?,?,?,?,?)",
                binaries(cursor, archive),
            )
            db.commit()
            print(
                "Binarios registrados",
                db.execute("select count(*) from binarios").fetchone()[0],
                flush=True,
            )
        with source.cursor(name="fiaga_rutas", binary=True) as cursor:
            cursor.itersize = 5000
            cursor.execute("""select r.id,r.sha256,r.ruta_original,r.prioridad,r.extension,
                r.bytes,r.estado,
                    b.ruta_destino,r.directorio,r.aprobado,r.marcas,r.motivo
                    from rutas_origen r left join binarios b using(sha256) order by r.id""")
            db.executemany(
                "insert into procedencias values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                routes(cursor),
            )
            db.commit()
    counts = dict(db.execute("select nombre,valor from control"))
    for table, key, where in (
        ("binarios", "binarios", "1"),
        ("procedencias", "rutas_origen", "1"),
        ("procedencias", "procedencias", "aprobado=1 and ruta_original is not null"),
    ):
        if db.execute(f"select count(*) from {table} where {where}").fetchone()[0] != int(
            counts["pg_" + key]
        ):
            raise ValueError("El inventario no reconcilia con PostgreSQL.")
    db.executescript("""
        create index idx_procedencias_sha on procedencias(sha256) where sha256 is not null;
        create index idx_procedencias_directorio on procedencias(directorio);
        create index idx_procedencias_prioridad on procedencias(prioridad,estado);
        update procedencias set sensible=1, candidato=0, categoria='sensible',
             motivos=json_insert(motivos,'$[#]','duplicado:sensible')
        where sensible=0 and sha256 in (select sha256 from procedencias where sensible=1 and
            sha256 is not null);
    """)
    print("Inventario de procedencias completado.", flush=True)


def attach(db, key, path):
    db.execute("ATTACH DATABASE ? AS " + key, (path.resolve().as_uri() + "?mode=ro",))


def vector_groups(folder):
    from pqrs_claro.corpus_vectors import _current, _read_maps

    status, info, sig = _current(folder, None)
    if status != "ready" or not sig:
        raise ValueError("El índice vectorial del corpus no está listo. Estado " + status)
    _, _, groups, _ = _read_maps(*sig[:4])
    return info["generation"], groups


def catalog(db, folder, group_loader=vector_groups):
    """Validar el índice publicado y separar metadatos, extracción y recuperación."""
    from pqrs_claro.corpus_vectors import _stamp

    stamp = _stamp(folder)
    generation, groups = group_loader(folder)
    for key, source in [
        ("m", "corpus_master"),
        ("tx", "corpus_text"),
        ("tb", "tabular_store"),
        ("nr", "normativa_estructurada"),
    ]:
        attach(db, key, folder / (source + ".sqlite"))
    db.executescript("""
        create table vectores(doc_id text, lane text, sha256 text, pasajes integer);
        create table version(corpus text,generacion text);
    """)
    db.execute("insert into version values (?,?)", (stamp, generation))
    db.executemany(
        "insert into vectores values(?,?,?,?)",
        ((did, lane, sha, n) for did, lane, sha, offset, n in groups),
    )
    db.executescript("""
        create index idx_v on vectores(doc_id);
        create table catalogo as
        with loc as (
            select l.doc_id,max(l.is_active) activa,
                   max(r.connector_type='espejo_z_pg' and l.is_active) raiz_espejo,
                   max(l.is_active and c.enabled_by_default and
                       c.default_sensitivity!='restricted_pii'
                       and c.collection_id!='restringido-pii' and
                           l.sensitivity_override!='restricted_pii') habilitada
              from m.document_locations l join m.collections c using(collection_id)
              join m.storage_roots r using(root_id) group by l.doc_id
        ), pages as (
            select doc_id,count(*) paginas,sum(method='ocr') paginas_ocr,
                   sum(needs_review) paginas_revision,sum(char_count>0) paginas_texto
              from tx.document_pages group by doc_id
        ), blocks as (
            select doc_id,count(*) bloques from tx.document_blocks group by doc_id
        ), units as (
            select doc_id,count(*) unidades from nr.norm_units group by doc_id
        ), vect as (
            select doc_id,sha256,sum(pasajes) pasajes from vectores group by doc_id,sha256
        )
        select d.doc_id,d.sha256,d.ext,d.bytes,d.extract_status,d.text_origin,d.needs_review,
               d.sensitivity,d.ocr_quality_tier,d.lane,d.is_latest,d.catalog_validity,d.page_count,
               l.activa,l.raiz_espejo,l.habilitada,p.paginas,p.paginas_ocr,p.paginas_revision,
                   p.paginas_texto,
               b.bloques,w.total_rows filas,u.unidades,t.char_count caracteres,
               coalesce(v.pasajes,0) pasajes,wd.kind derivacion,
               f.source_id is not null piloto_financiero,f.doc_id doc_derivado,
               f.extract_sha sha_derivada,
               case when d.doc_family='financial_extract' then
                    case when d.title like 'Localizador financiero %'
                         or d.title like 'Localizador OCR %' then 'referencia'
                         else 'contenido' end end clase_extracto
          from m.documents d left join loc l using(doc_id)
          left join tx.document_text_meta t on t.doc_id=d.doc_id and t.sha256=d.sha256
          left join pages p on p.doc_id=t.doc_id left join blocks b on b.doc_id=t.doc_id
          left join tb.workbooks w on w.doc_id=d.doc_id and w.sha256=d.sha256
          left join units u on u.doc_id=d.doc_id
          left join m.wave2_derivatives wd on wd.doc_id=d.doc_id and wd.source_sha=d.sha256
          left join m.financial_extracts f on f.source_id=d.doc_id and f.source_sha=d.sha256
          left join vect v on v.doc_id=d.doc_id and v.sha256=d.sha256;
        create unique index idx_cat on catalogo(sha256);
        create unique index idx_cat_id on catalogo(doc_id);
    """)
    if db.execute("""select count(*) from vectores v left join catalogo d using(doc_id,sha256)
             where d.doc_id is null""").fetchone()[0]:
        raise ValueError("Pasajes de otra versión del catálogo.")
    if db.execute("""select count(*) from catalogo c left join catalogo e
           on c.doc_derivado=e.doc_id and c.sha_derivada=e.sha256
           where c.doc_derivado is not null and e.doc_id is null""").fetchone()[0]:
        raise ValueError("Derivados sin trazabilidad.")
    if _stamp(folder) != stamp:
        raise ValueError("El corpus cambió durante el cotejo.")
    print(
        "Catálogo y pasajes verificados",
        db.execute("select count(*),sum(pasajes) from catalogo").fetchone(),
        flush=True,
    )


def sample(db, k, archive):
    """Selección determinista por los primeros k SHA de cada prioridad."""
    counts = {}
    for sha, p, path in db.execute("""select sha256,prioridad,ruta_destino from binarios
              where presente=1 and coincide_tamano=1 and coincide_nombre=1 order by sha256"""):
        if counts.get(p, 0) >= k:
            if sum(counts.values()) == 4 * k:
                break
            continue
        counts[p] = counts.get(p, 0) + 1
        try:
            file = Path(path)
            if file.resolve(strict=True) != file.absolute() or not file.is_relative_to(archive):
                result = -1
            else:
                with file.open("rb") as stream:
                    result = int(hashlib.file_digest(stream, "sha256").hexdigest() == sha)
        except OSError:
            result = -1
        db.execute("update binarios set sha_releida=? where sha256=?", (result, sha))
    db.commit()


def integrate(db, path, archive=ARCHIVE, k=25, reuse=None):
    """El denominador de cobertura es cada SHA. Las procedencias se conservan aparte."""
    inventory = reuse or path
    with closing(
        sqlite3.connect((inventory / "origen.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    ) as source:
        source.backup(db)
    attach(db, "fs", inventory / "fisico.sqlite")
    attach(db, "cat", path / "catalogo.sqlite")
    db.executescript("""
       pragma fs.cache_size=-100000;
       create table version as select * from cat.version;
       create table catalogo as select * from cat.catalogo;
       create unique index idx_cat on catalogo(sha256);
       create unique index idx_cat_id on catalogo(doc_id);
       create table fisico_adicional as select f.* from fs.fisico f
              left join binarios b using(ruta_destino)
              where b.sha256 is null or f.tipo!='archivo';
       create temp table aliases as
       select sha256,max(sensible) sensible,max(contrato) contrato,max(financiero) financiero,
              max(tesoreria) tesoreria,max(sap) sap,sum(estado='copiado') copias,
              min(bytes) min_b,max(bytes) max_b,min(prioridad) mejor, max(marcas) marcas,
              min(aprobado) aprobado,max(case when estado='copiado' then id end) id
       from procedencias not indexed where sha256 is not null group by sha256;
       create unique index idx_alias on aliases(sha256);
       create table alias_sin_binario as select a.sha256 from aliases a left join binarios b
              using(sha256) where b.sha256 is null;
       create temp table cruce as
       select b.rowid as rid,a.sensible,a.contrato,a.financiero,a.tesoreria,a.sap,
              coalesce(f.tipo='archivo',0) presente,coalesce(f.bytes=b.bytes,0) tamano,
              c.doc_id,c.extract_status,c.text_origin,c.doc_derivado,
              coalesce(c.pasajes,0)+coalesce(x.pasajes,0) pasajes,
              case when a.sha256 is null or a.copias!=1 or a.min_b!=b.bytes or a.max_b!=b.bytes
                      or a.mejor<b.prioridad or a.id!=b.origen_inicial or a.marcas!=0 or
                          a.aprobado!=1 then 'alias_incoherente'
                   when f.tipo is null then 'ausente'
                   when f.tipo!='archivo' or f.bytes!=b.bytes or not b.coincide_nombre then
                       'metadatos_incoherentes'
                   when c.sha256 is null then 'sin_catalogar'
                   when c.bytes!=b.bytes then 'tamano_catalogo_distinto'
                   when x.pasajes>0 and x.habilitada=1 then 'extracto_indexado'
                   when c.pasajes>0 and c.habilitada=1 then 'original_indexado'
                   when c.extract_status='excluded_pii' then 'excluded_pii'
                   when not coalesce(c.activa,0) then 'sin_ubicacion_activa'
                   when not coalesce(c.habilitada,0) then 'sin_coleccion_habilitada'
                   when c.extract_status not in ('ready','partial') then c.extract_status
                   when not c.is_latest or c.catalog_validity='superseded' then 'no_vigente'
                   else 'extraido_sin_vectores' end motivo
         from binarios b left join aliases a on b.sha256=a.sha256
         left join fs.fisico f on f.ruta_destino=b.ruta_destino
         left join catalogo c on c.sha256=b.sha256 left join catalogo x on x.doc_id=c.doc_derivado;
       update binarios set sensible=g.sensible,es_contrato=g.contrato,es_financiero=g.financiero,
              es_tesoreria=g.tesoreria,es_sap=g.sap,presente=g.presente,coincide_tamano=g.tamano,
              doc_id=g.doc_id,extract_status=g.extract_status,text_origin=g.text_origin,
              doc_derivado=g.doc_derivado,pasajes=g.pasajes,motivo=g.motivo from cruce g where
                  binarios.rowid=g.rid;
       drop table cruce;
       drop table aliases;
    """)
    print("Cruce de huellas completado.", flush=True)
    if reuse:
        attach(db, "prev", reuse / "archivo.sqlite")
        if (
            db.execute("select valor from control where nombre='instante_pg'").fetchone()
            != db.execute("select valor from prev.control where nombre='instante_pg'").fetchone()
        ):
            raise ValueError("Inventarios de cortes distintos.")
        db.execute("""update binarios set sha_releida=old.sha_releida from prev.binarios old
                    where old.sha_releida is not null and binarios.sha256=old.sha256""")
    else:
        sample(db, k, archive)
    db.executescript("""
       update binarios set motivo='huella_no_valida' where sha_releida in (0,-1);
       create index idx_b_motivo on binarios(motivo);
       create index idx_b_doc on binarios(doc_id) where doc_id is not null;
       create view faltantes as select * from binarios where motivo not in ('original_indexado',
           'extracto_indexado');
       create view oportunidades as select * from binarios
         where motivo='sin_catalogar' and sensible=0 and extension in ('pdf','docx','doc','xls',
             'xlsx','txt')
           and max(es_contrato,es_tesoreria,es_sap,es_financiero)=2;
       create view carpetas as select p.directorio,max(coleccion_en_ruta) carpeta,p.extension,
          coalesce(b.motivo,p.motivo_omision,p.estado) motivo,count(*) rutas,count(distinct
              p.sha256) huellas,
          sum(p.bytes) bytes_rutas from procedencias p left join binarios b using(sha256)
          group by p.directorio,p.extension,coalesce(b.motivo,p.motivo_omision,p.estado);
    """)


TREASURY_QUERY = "SELECT sha256 FROM oportunidades WHERE es_tesoreria=2 ORDER BY sha256"


def records(db, sql):
    rows = db.execute(sql)
    columns = [item[0] for item in rows.description]
    return [dict(zip(columns, row)) for row in rows]


def report(db):
    """Totales sin texto, rutas, etiquetas de carpeta, referencias ni identificadores."""
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA cache_size=-196608")
    db.execute("""create temp view cobertura as select prioridad,extension,motivo,bytes,
          presente,coincide_tamano,coincide_nombre,sha_releida,verificado,doc_id,extract_status,
          text_origin,sensible,es_contrato,es_tesoreria,es_financiero,es_sap from binarios not
              indexed""")

    def by(field):
        return records(
            db,
            f"""select {field},count(*) huellas,sum(bytes) bytes,
        count(doc_id) catalogadas,sum(motivo='original_indexado') originales_indexados,
        sum(motivo='extracto_indexado') por_extracto,
        sum(motivo='needs_ocr') pendientes_ocr,sum(motivo='excluded_pii') restringidas_sin_extracto,
        sum(motivo='sin_catalogar') sin_catalogar from cobertura group by {field} order by
            {field}""",
        )

    omissions = records(
        db,
        """select case when motivo_omision in ('alerta_f1','formato_excluido','vacio',
        'modificacion_posterior_f1','archivo_ausente') then motivo_omision else 'otro' end motivo,
        count(*) rutas,sum(bytes) bytes,sum((marcas&1)>0) posible_reserva,sum((marcas&2)>0)
            multimedia,
        sum((marcas&4)>0) respaldo,sum((marcas&8)>0) temporal
        from procedencias not indexed where estado='omitido' group by 1 order by 1""",
    )
    status = records(
        db,
        """select prioridad,estado,count(*) rutas,count(distinct directorio) carpetas,
       sum(bytes) bytes_rutas from procedencias not indexed group by 1,2 order by 1,2""",
    )
    pg = dict(db.execute("select nombre,valor from control"))
    crawl = records(
        db,
        """select count(*) huellas, sum(bytes) bytes,count(verificado) verificacion_pg,
       sum(presente) presentes,sum(coincide_tamano) coincide_tamano,sum(coincide_nombre)
           coincide_nombre,
       count(sha_releida) sha_releidas,sum(sha_releida=1) sha_correctas,
       sum(sha_releida=0) sha_distintas,sum(sha_releida=-1) errores_lectura,
       (select count(*) from fisico_adicional) extras_o_incidencias,
       (select count(*) from alias_sin_binario) alias_sin_binario from cobertura""",
    )[0]
    catalog_counts = records(
        db,
        """select count(*) documentos,sum(pasajes>0) vectorizados,
       sum(pasajes) pasajes,sum(coalesce(paginas,0)) paginas,sum(coalesce(paginas_ocr,0))
           paginas_ocr,
       sum(raiz_espejo) con_raiz_espejo,
       (select count(*) from catalogo c left join binarios b on c.sha256=b.sha256
          where c.raiz_espejo and b.sha256 is null) catalogados_sin_binario,
       sum(piloto_financiero) originales_piloto,sum(doc_derivado is not null) con_extracto,
       count(distinct doc_derivado) extractos_unicos,
       sum(extract_status in ('ready','partial') and pasajes=0) extraidos_sin_vector
       from catalogo""",
    )[0]
    extraction = records(
        db,
        """select c.extract_status,c.text_origin,count(*) huellas,
       sum(c.pasajes>0) originales_indexados,sum(coalesce(c.paginas,0)) paginas,
       sum(coalesce(c.paginas_ocr,0)) paginas_ocr,sum(coalesce(c.paginas_revision,0))
           paginas_revision,
       sum(coalesce(c.bloques,0)) bloques,sum(coalesce(c.filas,0)) filas,
       sum(coalesce(c.unidades,0)) unidades,sum(c.needs_review) requieren_revision
       from catalogo c join binarios b on b.sha256=c.sha256 group by 1,2 order by 1,2""",
    )
    signals_by_type = records(
        db,
        """select extension,count(*) total,sum(es_contrato=2) contrato,
        sum(es_contrato=2 and es_sap<2) contrato_sin_sap,sum(es_tesoreria=2) tesoreria,
        sum(es_sap=2) sap,sum(es_financiero=2) financiero from oportunidades group by 1 order by
            1""",
    )
    findings = records(
        db,
        """select motivo,count(*) huellas,sum(sensible) alertas_nominales,
        sum(es_contrato=2) contrato,sum(es_tesoreria=2) tesoreria,sum(es_sap=2) sap
        from cobertura group by 1 order by 1""",
    )
    derivatives = []
    if "clase_extracto" in {r[1] for r in db.execute("pragma table_info(catalogo)")}:
        derivatives = records(
            db,
            """select c.clase_extracto clase,count(*) originales,
                      count(distinct c.doc_id) extractos_unicos
               from binarios b join catalogo c on c.doc_id=b.doc_derivado
               where b.motivo='extracto_indexado' group by 1 order by 1""",
        )
    return {
        "postgres": pg,
        "por_estado": status,
        "omisiones": omissions,
        "fisico": crawl,
        "corpus_global": catalog_counts,
        "version": records(db, "select * from version")[0],
        "por_prioridad": by("prioridad"),
        "por_tipo": by("extension"),
        "por_motivo": findings,
        "extractos_espejo": derivatives,
        "extraccion_espejo": extraction,
        "indicios_sin_catalogar": signals_by_type,
        "metodo": [
            "Una huella por binario. Las rutas incluyen duplicados y omisiones sin huella.",
            "P1, P2, P3 y sin_prioridad (4). Se excluye la infraestructura de gestión "
            "de PostgreSQL.",
            "Cotejo exhaustivo de nombre, ruta y tamaño. SHA de contenido releído "
            "solo en la muestra indicada.",
            "Un original indexado requiere documento y SHA en los vectores publicados "
            "y colección habilitada.",
            "Un extracto puede representar varios originales. No se suma más de una "
            "vez cada huella fuente.",
            "sin_catalogar indica ausencia del catálogo y no presupone una causa "
            "histórica de descarte.",
            "Indicios nominales solapados. No verifican el contenido, la pertinencia "
            "ni la existencia de giros.",
            "Las alertas de fase 1 pueden solaparse. No se clasifican sus rutas de "
            "origen omitidas.",
        ],
    }


def private_json(path, obj):
    if path.is_file() and json.loads(path.read_text(encoding="utf-8")) == obj:
        return
    _private_file(path)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def publish_report(path, reused=False):
    with closing(
        sqlite3.connect((path / "archivo.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        summary = report(db)
        summary["reutiliza_inventario"] = reused
        selected = [r[0] for r in db.execute(TREASURY_QUERY)]
    private_json(path / "summary.json", summary)
    private_json(path / "treasury_candidates.json", selected)
    private_json(
        path / "treasury_criteria.json",
        {
            "criterio": "Nombre (valor 2) de alguna procedencia, sin alerta "
            "sensible en ninguna, sin catalogar y con metadatos físicos compatibles.",
            "expresion": TREASURY.pattern,
            "sql": TREASURY_QUERY,
            "huellas": len(selected),
            "formatos": ["pdf", "docx", "doc", "xls", "xlsx", "txt"],
            "advertencia": "Una mención a un posible soporte no demuestra un pago. "
            "Validar cada original.",
        },
    )
    print(
        "Auditoría lista",
        summary["fisico"]["huellas"],
        "huellas,",
        len(selected),
        "indicios de tesorería.",
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=OUTPUT)
    p.add_argument("--corpus", type=Path, default=CORPUS)
    p.add_argument(
        "--sample", type=int, default=25, help="Número de SHA a releer en cada prioridad"
    )
    p.add_argument(
        "--reuse",
        type=Path,
        help="Reutilizar una auditoría cerrada sin abrir PostgreSQL ni binarios",
    )
    args = p.parse_args()
    path = args.output.resolve()
    folder = args.corpus.resolve(strict=True)
    reuse = args.reuse.resolve(strict=True) if args.reuse else None
    if args.sample < 0 or path.is_relative_to(ARCHIVE.resolve()) or path.is_relative_to(folder):
        p.error("Destino o tamaño de muestra no permitido.")
    if path.exists() and any(path.iterdir()):
        p.error("La salida debe ser un directorio nuevo o vacío.")
    if not reuse:
        physical(path / "fisico.sqlite")
        with building(path / "origen.sqlite") as db:
            capture(db)
    with building(path / "catalogo.sqlite") as db:
        catalog(db, folder)
    with building(path / "archivo.sqlite") as db:
        integrate(db, path, k=args.sample, reuse=reuse)
    publish_report(path, bool(reuse))


if __name__ == "__main__":
    main()
