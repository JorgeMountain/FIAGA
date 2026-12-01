"""Track the case-visible corpus separately from rebuildable search material."""

import hashlib
import sqlite3
from contextlib import closing

from .source_retrieval import TERMS_VERSION
from .source_semantic import MODEL_FILE, MODEL_KEY, MODEL_REVISION


def _mark_scope(row):
    return f"""
        INSERT INTO retrieval_scope_revision(owner, collection, token)
        SELECT coalesce(json_extract({row}.body,'$.case_id'),''),
               coalesce(json_extract({row}.body,'$.collection_id'),''), hex(randomblob(16))
        WHERE coalesce(json_extract({row}.body,'$.category'),'')!='previous_response'
        ON CONFLICT(owner,collection) DO UPDATE SET token=excluded.token;
    """


def install(conn):
    # Tokens change in the same transaction as imports, OCR corrections or removals,
    # including writes by another FIAGA process. Changing a scope invalidates both sides.
    conn.executescript(f"""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS retrieval_scope_revision(
            owner TEXT NOT NULL, collection TEXT NOT NULL, token TEXT NOT NULL,
            PRIMARY KEY(owner, collection));
        CREATE TABLE IF NOT EXISTS retrieval_material_revision(
            id INTEGER PRIMARY KEY CHECK(id=1), namespace TEXT NOT NULL, terms INTEGER NOT NULL);
        INSERT OR IGNORE INTO retrieval_material_revision VALUES(1,hex(randomblob(16)),0);
        -- Replace the original unconditional triggers, preserving saved scope tokens.
        DROP TRIGGER IF EXISTS retrieval_source_added;
        DROP TRIGGER IF EXISTS retrieval_source_removed;
        DROP TRIGGER IF EXISTS retrieval_source_changed;
        DROP TRIGGER IF EXISTS retrieval_source_replacing;
        CREATE TRIGGER IF NOT EXISTS retrieval_source_added_v2 AFTER INSERT ON sources
        BEGIN {_mark_scope('NEW')} END;
        CREATE TRIGGER IF NOT EXISTS retrieval_source_removed_v2 AFTER DELETE ON sources
        BEGIN {_mark_scope('OLD')} END;
        CREATE TRIGGER IF NOT EXISTS retrieval_source_changed_v2 AFTER UPDATE ON sources
        BEGIN {_mark_scope('OLD')} {_mark_scope('NEW')} END;
        -- SQLite REPLACE may silently delete an existing row in another visibility scope.
        CREATE TRIGGER IF NOT EXISTS retrieval_source_replacing_v2 BEFORE INSERT ON sources BEGIN
            INSERT INTO retrieval_scope_revision(owner,collection,token)
            SELECT coalesce(json_extract(body,'$.case_id'),''),
                   coalesce(json_extract(body,'$.collection_id'),''), hex(randomblob(16))
            FROM sources WHERE (id=NEW.id OR (document_id=NEW.document_id AND version=NEW.version))
              AND coalesce(json_extract(body,'$.category'),'')!='previous_response'
            ON CONFLICT(owner,collection) DO UPDATE SET token=excluded.token;
        END;
        COMMIT;

        -- Preparing terms for a new document only materializes its exact tokenizer output.
        -- Edits and removals of an already usable payload invalidate the memory copy.
        CREATE TRIGGER IF NOT EXISTS retrieval_terms_removed AFTER DELETE ON source_index_jobs
        WHEN OLD.status='ready'
        BEGIN UPDATE retrieval_material_revision SET terms=terms+1 WHERE id=1; END;
        CREATE TRIGGER IF NOT EXISTS retrieval_terms_updated AFTER UPDATE ON source_index_jobs
        WHEN OLD.status='ready' AND
            (NEW.source_id IS NOT OLD.source_id OR NEW.status IS NOT OLD.status
             OR NEW.algorithm IS NOT OLD.algorithm OR NEW.payload IS NOT OLD.payload
             OR NEW.payload_hash IS NOT OLD.payload_hash)
        BEGIN UPDATE retrieval_material_revision SET terms=terms+1 WHERE id=1; END;
        CREATE TRIGGER IF NOT EXISTS retrieval_terms_replacing BEFORE INSERT ON source_index_jobs
        WHEN EXISTS (SELECT 1 FROM source_index_jobs WHERE source_id=NEW.source_id
                     AND status='ready'
                     AND (status IS NOT NEW.status OR algorithm IS NOT NEW.algorithm
                          OR payload IS NOT NEW.payload OR payload_hash IS NOT NEW.payload_hash))
        BEGIN UPDATE retrieval_material_revision SET terms=terms+1 WHERE id=1; END;
    """)


def install_vector_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS embeddings(
            model_key TEXT NOT NULL, text_key TEXT NOT NULL, dimensions INTEGER NOT NULL,
            vector BLOB NOT NULL, PRIMARY KEY(model_key, text_key))
    """)


def cache_revision(library):
    """Key only for reusing in-memory terms/vectors, never for saved findings."""
    with library.connect() as conn:
        terms, = conn.execute("SELECT terms FROM retrieval_material_revision WHERE id=1").fetchone()
    directory = library.db.parent / "semantic"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(directory / "embeddings.sqlite", timeout=15)) as conn:
            if not conn.execute(
                "SELECT 1 FROM sqlite_schema "
                "WHERE type='table' AND name='retrieval_vector_revision'"
            ).fetchone():
                install_vector_table(conn)
                # Insertion of a previously missing deterministic embedding is safe during
                # prepare. Rewriting an existing value (including INSERT OR REPLACE) is not.
                conn.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS retrieval_vector_revision(
                        id INTEGER PRIMARY KEY CHECK(id=1), namespace TEXT NOT NULL,
                        revision INTEGER NOT NULL);
                    INSERT OR IGNORE INTO retrieval_vector_revision
                        VALUES(1,hex(randomblob(16)),0);
                    CREATE TRIGGER IF NOT EXISTS retrieval_vector_replacing
                    BEFORE INSERT ON embeddings WHEN EXISTS (
                        SELECT 1 FROM embeddings WHERE model_key=NEW.model_key
                        AND text_key=NEW.text_key AND
                        (dimensions IS NOT NEW.dimensions OR vector IS NOT NEW.vector))
                    BEGIN UPDATE retrieval_vector_revision SET revision=revision+1 WHERE id=1; END;
                    CREATE TRIGGER IF NOT EXISTS retrieval_vector_removed AFTER DELETE ON embeddings
                    BEGIN UPDATE retrieval_vector_revision SET revision=revision+1 WHERE id=1; END;
                    CREATE TRIGGER IF NOT EXISTS retrieval_vector_changed AFTER UPDATE ON embeddings
                    WHEN OLD.model_key IS NOT NEW.model_key OR OLD.text_key IS NOT NEW.text_key
                      OR OLD.dimensions IS NOT NEW.dimensions OR OLD.vector IS NOT NEW.vector
                    BEGIN UPDATE retrieval_vector_revision SET revision=revision+1 WHERE id=1; END;
                    COMMIT;
                """)
            row = conn.execute(
                "SELECT namespace,revision FROM retrieval_vector_revision WHERE id=1"
            ).fetchone()
    except (OSError, sqlite3.Error):
        # An unavailable optional semantic cache must still allow normal lexical retrieval.
        return None
    return (terms, *row) if row is not None else None


def _artifact_state(library, directory, verify):
    files = [directory / name for name in (
        MODEL_FILE, "config.json", "tokenizer.json", "tokenizer_config.json",
        "special_tokens_map.json",
    )]
    signature = []
    for path in files:
        try:
            stat = path.stat()
            signature.append((stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
                              stat.st_ctime_ns))
        except OSError:
            signature.append(None)
    cached = library._retrieval_model_files
    if not verify and cached is not None and cached[0] == signature:
        return cached[1]
    hashes = []
    for path, stat in zip(files, signature, strict=True):
        if stat is None:
            hashes.append(None)
        else:
            try:
                with path.open("rb") as stream:
                    hashes.append(hashlib.file_digest(stream, "sha256").hexdigest())
            except OSError:
                hashes.append(None)
    library._retrieval_model_files = signature, hashes
    return hashes


def generation(library, case_id, *, verify_model=False):
    with library.lock:
        with library.connect() as conn:
            conn.execute("BEGIN")
            namespace, = conn.execute(
                "SELECT namespace FROM retrieval_material_revision WHERE id=1"
            ).fetchone()
            scope = [row[0] for row in conn.execute(
                "SELECT collection_id FROM case_source_collections WHERE case_id=? "
                "ORDER BY collection_id", (case_id,),
            )]
            allowed = ("", *scope)
            placeholders = ",".join("?" for _ in allowed)
            revisions = conn.execute(
                "SELECT owner,collection,token FROM retrieval_scope_revision "
                f"WHERE owner IN ('',?) AND collection IN ({placeholders}) "
                "ORDER BY owner,collection", (case_id, *allowed)
            ).fetchall()
        labels_digest, _ = library.sector_labels_retrieval_digest(case_id)
        directory = library.db.parent / "semantic" / "models" / MODEL_REVISION
        return {
            "case_id": case_id, "scope": scope, "namespace": namespace, "sources": revisions,
            "labels": labels_digest, "terms_version": TERMS_VERSION, "model_key": MODEL_KEY,
            "model_hashes": _artifact_state(library, directory, verify_model),
        }
