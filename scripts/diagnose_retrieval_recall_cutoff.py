"""Read-only Entrega 3 & 4 diagnostic: single-list Recall@60 vs Recall@24 + E5 token audit.

Measures across all 20 benchmark/holdout/regression queries plus 6 independent
stress-test queries (26 queries / 66 obligations total) on the sealed full
library (19,097 sources / 245,251 chunks):
  1. Actual retrieve(limit=24) (Recall@24).
  2. Single fused list Recall@60: strictly <= 60 unique passages produced by
     Reciprocal Rank Fusion (RRF) across lexical (BM25), semantic (E5), and
     topic channels, plus a 2-channel BM25+E5 RRF@60 baseline.
  3. Separately, multi-channel union coverage (distinct pool combining
     BM25[:60], E5[:60], and topic[:60]) with its exact unique pool size.
  4. Literal match vs. cross-compilation equivalent match (same quote in another
     authorized source) so compilation duplicates are distinguished from real misses.
  5. Exact multilingual-e5-small token counts across all 245,251 chunks and
     whether gold answer quotes sit past E5's 512-token window.

Never writes to live SQLite databases and makes zero OpenAI API calls.
"""

from __future__ import annotations

import argparse
import statistics
import time
import unicodedata
from collections import Counter
from pathlib import Path

from check_full_library_retrieval import fixture_requests, read, save
from profile_full_library_retrieval import (
    COMMON,
    ROOT,
    load_full_library,
    prepare_runtime,
)
from tokenizers import Tokenizer

E5_TOKENIZER_PATH = (
    ROOT
    / "data/semantic/models/614241f622f53c4eeff9890bdc4f31cfecc418b3/tokenizer.json"
)
E5_MAX_TOKENS = 512

STRESS_CASES = [
    {
        "id": "STRESS",
        "title": "Consultas exigentes sobre normas extensas, excepciones y paráfrasis (2027-1)",
        "introduction": [
            "Consultas informativas ficticias para el periodo 2027-1 sobre normativa nacional e "
            "institucional disponible en la biblioteca. No se solicitan copias ni certificaciones."
        ],
        "questions": [
            {
                "id": "S1",
                "text": (
                    "Si presento una solicitud incompleta ante una entidad y no entrego los "
                    "documentos que me piden a tiempo, ¿cuánto plazo me dan para completarlos, "
                    "puedo pedir más tiempo y qué recurso cabe si archivan el trámite?"
                ),
            },
            {
                "id": "S2",
                "text": (
                    "En pregrado, ¿cómo se redondean las centésimas de una calificación, "
                    "qué tipos de trabajos o exámenes están exceptuados de la escala numérica "
                    "y se permite asignar notas mediante el sistema de curva?"
                ),
            },
            {
                "id": "S3",
                "text": (
                    "En un programa de posgrado, ¿hasta qué porcentaje evaluado puede pedirse "
                    "la cancelación de un curso ante el Comité de Posgrado, cuándo debe "
                    "tramitarse una prueba de suficiencia y si se registra cuando se reprueba?"
                ),
            },
            {
                "id": "S4",
                "text": (
                    "Para el período 2027-1, ¿quiénes firman las actas de las sesiones del "
                    "Consejo de Facultad según el Estatuto General y quién da fe de lo que "
                    "consta en las actas del Consejo Académico?"
                ),
            },
            {
                "id": "S5",
                "text": (
                    "En programas de educación a distancia y semipresenciales de pregrado, "
                    "¿a quién se solicita por escrito el examen supletorio, ante quién se puede "
                    "apelar si lo niegan y si presentar supletorio impide presentar examen de "
                    "habilitación?"
                ),
            },
            {
                "id": "S6",
                "text": (
                    "Según la Ley 1437 de 2011, ¿cuándo puede el demandante retirar la demanda "
                    "y qué sucede si ya se practicaron medidas cautelares?"
                ),
            },
        ],
    }
]

STRESS_RUBRIC = {
    "STRESS-S1": {
        "required_alternatives": [
            {
                "id": "complete_1month",
                "alternatives": [
                    {
                        "source_id": "c0866ef453624b98b9cbf9f7a56a168c",
                        "page": 11,
                        "quote": "para que la complete en el término máximo de un (1) mes.",
                    }
                ],
            },
            {
                "id": "extension",
                "alternatives": [
                    {
                        "source_id": "c0866ef453624b98b9cbf9f7a56a168c",
                        "page": 11,
                        "quote": (
                            "salvo que antes de vencer el plazo concedido solicite prórroga "
                            "hasta por un término igual."
                        ),
                    }
                ],
            },
            {
                "id": "recurso_reposicion",
                "alternatives": [
                    {
                        "source_id": "c0866ef453624b98b9cbf9f7a56a168c",
                        "page": 11,
                        "quote": "que se notificará personalmente, contra el cual únicamente",
                    }
                ],
            },
        ]
    },
    "STRESS-S2": {
        "required_alternatives": [
            {
                "id": "rounding",
                "alternatives": [
                    {
                        "source_id": "35d06c9866f24d948100886c0c27d776",
                        "page": 31,
                        "quote": (
                            "de cinco a nueve se aproximan a la décima inmediatamente superior, "
                            "con cuatro o menos se eliminan las centésimas."
                        ),
                    }
                ],
            },
            {
                "id": "exception_paragrafo",
                "alternatives": [
                    {
                        "source_id": "35d06c9866f24d948100886c0c27d776",
                        "page": 31,
                        "quote": (
                            "Se exceptúan de esta norma las calificaciones de los trabajos de "
                            "grado, recital de grado y exámenes preparatorios"
                        ),
                    }
                ],
            },
            {
                "id": "no_curve_tail",
                "alternatives": [
                    {
                        "source_id": "35d06c9866f24d948100886c0c27d776",
                        "page": 31,
                        "quote": (
                            "Ninguna nota podrá asignarse por el sistema de evaluación relativa "
                            'denominado "curva"'
                        ),
                    }
                ],
            },
        ]
    },
    "STRESS-S3": {
        "required_alternatives": [
            {
                "id": "cancel_50pct",
                "alternatives": [
                    {
                        "source_id": "905ba78a584b457cb0f5d11bf6835205",
                        "page": 10,
                        "quote": (
                            "solicitar al Comité de Posgrado la cancelación de un curso "
                            "si no ha superado el 50% de la evaluación"
                        ),
                    }
                ],
            },
            {
                "id": "suficiencia_before_tail",
                "alternatives": [
                    {
                        "source_id": "905ba78a584b457cb0f5d11bf6835205",
                        "page": 10,
                        "quote": (
                            "La solicitud deberá tramitarse antes del comienzo del respectivo "
                            "período académico"
                        ),
                    }
                ],
            },
            {
                "id": "suficiencia_only_pass_tail",
                "alternatives": [
                    {
                        "source_id": "905ba78a584b457cb0f5d11bf6835205",
                        "page": 10,
                        "quote": (
                            "El resultado de la prueba de suficiencia sólo se registrará en "
                            "caso de aprobación."
                        ),
                    }
                ],
            },
        ]
    },
    "STRESS-S4": {
        "required_alternatives": [
            {
                "id": "faculty_minutes",
                "alternatives": [
                    {
                        "source_id": "9405e33b663444e4b77c2b5677021681",
                        "page": 50,
                        "quote": (
                            "se elaboran actas numeradas y firmadas por el Decano y el Vicedecano."
                        ),
                    }
                ],
            },
            {
                "id": "academic_minutes_faith",
                "alternatives": [
                    {
                        "source_id": "9405e33b663444e4b77c2b5677021681",
                        "page": 27,
                        "quote": (
                            "Dan fe de lo que consta en las actas las copias que con su firma "
                            "expida el Secretario General."
                        ),
                    }
                ],
            },
        ]
    },
    "STRESS-S5": {
        "required_alternatives": [
            {
                "id": "distance_coordinator",
                "alternatives": [
                    {
                        "source_id": "b3ed4e20b779403eacf37b8888782c64",
                        "page": 31,
                        "quote": (
                            "la solicita el estudiante por escrito al coordinador de cada "
                            "asignatura de Centro de Educación a Distancia"
                        ),
                    }
                ],
            },
            {
                "id": "appeal_dean",
                "alternatives": [
                    {
                        "source_id": "b3ed4e20b779403eacf37b8888782c64",
                        "page": 31,
                        "quote": (
                            "En caso de que su solicitud sea negada, el estudiante podrá apelar "
                            "ante el Decano."
                        ),
                    }
                ],
            },
            {
                "id": "does_not_block_habilitacion",
                "alternatives": [
                    {
                        "source_id": "754dbfbc45e5469697aee587b64ea7fa",
                        "page": 30,
                        "quote": (
                            "La presentación de un examen supletorio no impedirá la práctica "
                            "del examen de habilitación"
                        ),
                    }
                ],
            },
        ]
    },
    "STRESS-S6": {
        "required_alternatives": [
            {
                "id": "withdraw_before_notice",
                "alternatives": [
                    {
                        "source_id": "c0866ef453624b98b9cbf9f7a56a168c",
                        "page": 72,
                        "quote": (
                            "siempre que no se hubiere notificado a ninguno de los demandados "
                            "ni al Ministerio Público."
                        ),
                    }
                ],
            },
            {
                "id": "precautionary_measures",
                "alternatives": [
                    {
                        "source_id": "c0866ef453624b98b9cbf9f7a56a168c",
                        "page": 72,
                        "quote": (
                            "Si hubiere medidas cautelares practicadas, procederá el retiro, "
                            "pero será necesario auto que lo autorice."
                        ),
                    }
                ],
            },
        ]
    },
}


def plain(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(text)).split())


def matches_alt(row: dict, alt: dict, *, require_source: bool = True) -> bool:
    if require_source and (
        row.get("source_id") != alt["source_id"] or row.get("page") != alt["page"]
    ):
        return False
    return plain(alt["quote"]) in plain(row.get("quote", ""))


def first_rank(rows: list[dict], alts: list[dict], *, require_source: bool = True) -> int | None:
    for idx, row in enumerate(rows, 1):
        if any(matches_alt(row, alt, require_source=require_source) for alt in alts):
            return idx
    return None


def audit_e5_tokens(chunks: list[dict], tokenizer: Tokenizer) -> dict:
    started = time.perf_counter()
    lengths: list[int] = []
    gt_512 = 0
    gt_450 = 0
    gt_384 = 0
    by_category: dict[str, list[int]] = {}
    batch_size = 2048
    for offset in range(0, len(chunks), batch_size):
        batch = chunks[offset : offset + batch_size]
        texts = [
            f"passage: {c.get('title', '')}\n{c.get('quote', '')}".strip()
            for c in batch
        ]
        encodings = tokenizer.encode_batch(texts)
        for chunk, enc in zip(batch, encodings, strict=True):
            n = len(enc.ids)
            lengths.append(n)
            if n > E5_MAX_TOKENS:
                gt_512 += 1
            if n > 450:
                gt_450 += 1
            if n > 384:
                gt_384 += 1
            by_category.setdefault(chunk.get("category") or "unknown", []).append(n)
    ordered = sorted(lengths)
    total = len(ordered)
    return {
        "elapsed_seconds": round(time.perf_counter() - started, 2),
        "total_chunks": total,
        "gt_384_tokens": gt_384,
        "gt_384_pct": round(gt_384 / total * 100, 2),
        "gt_450_tokens": gt_450,
        "gt_450_pct": round(gt_450 / total * 100, 2),
        "gt_512_tokens": gt_512,
        "gt_512_pct": round(gt_512 / total * 100, 2),
        "median_tokens": ordered[total // 2],
        "p90_tokens": ordered[int(total * 0.90)],
        "p95_tokens": ordered[int(total * 0.95)],
        "p99_tokens": ordered[int(total * 0.99)],
        "max_tokens": ordered[-1],
        "by_category": {
            cat: {
                "count": len(vals),
                "gt_512": sum(1 for v in vals if v > E5_MAX_TOKENS),
                "gt_512_pct": round(
                    sum(1 for v in vals if v > E5_MAX_TOKENS) / len(vals) * 100, 2
                ),
                "p90": sorted(vals)[int(len(vals) * 0.90)],
                "max": max(vals),
            }
            for cat, vals in sorted(by_category.items())
        },
    }


def gold_quote_token_position(chunk: dict, quote: str, tokenizer: Tokenizer) -> dict:
    full_text = f"passage: {chunk.get('title', '')}\n{chunk.get('quote', '')}".strip()
    total_tokens = len(tokenizer.encode(full_text).ids)
    # Locate quote inside normalized chunk text to estimate end token position.
    norm_quote = plain(quote)
    # Match first 32 chars of normalized quote inside space-collapsed prefix
    body = unicodedata.normalize("NFKC", str(chunk.get("quote") or ""))
    words = norm_quote.split()
    anchor_start = " ".join(words[:5])
    anchor_end = " ".join(words[-5:])
    pos_start = body.find(anchor_start)
    pos_end = body.find(anchor_end, max(0, pos_start)) if pos_start >= 0 else -1
    if pos_start < 0:
        # fallback: case-insensitive / whitespace-tolerant char ratio
        pbody = plain(body)
        idx = pbody.find(norm_quote)
        if idx >= 0:
            ratio_start = idx / max(1, len(pbody))
            ratio_end = (idx + len(norm_quote)) / max(1, len(pbody))
            est_start = int(total_tokens * ratio_start)
            est_end = int(total_tokens * ratio_end)
            return {
                "chunk_tokens": total_tokens,
                "quote_start_token": est_start,
                "quote_end_token": est_end,
                "truncated_by_e5": est_end > E5_MAX_TOKENS,
                "method": "ratio_estimate",
            }
        return {
            "chunk_tokens": total_tokens,
            "quote_start_token": None,
            "quote_end_token": None,
            "truncated_by_e5": total_tokens > E5_MAX_TOKENS,
            "method": "chunk_total_only",
        }
    prefix = f"passage: {chunk.get('title', '')}\n"
    start_tokens = len(tokenizer.encode(prefix + body[:pos_start]).ids)
    end_char = (pos_end + len(anchor_end)) if pos_end >= 0 else (pos_start + len(norm_quote))
    end_tokens = len(tokenizer.encode(prefix + body[:end_char]).ids)
    return {
        "chunk_tokens": total_tokens,
        "quote_start_token": start_tokens,
        "quote_end_token": end_tokens,
        "truncated_by_e5": end_tokens > E5_MAX_TOKENS,
        "method": "exact_prefix",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "output/qa/rag-entrega3-20261128",
    )
    parser.add_argument("--skip-corpus-tokens", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    from pqrs_claro import source_retrieval as sr
    from pqrs_claro import source_semantic

    chunks, terms, scope, manifest, saved = load_full_library(COMMON / "profile")
    tokenizer = Tokenizer.from_file(str(E5_TOKENIZER_PATH))
    tokenizer.no_truncation()

    corpus_token_audit = (
        None if args.skip_corpus_tokens else audit_e5_tokens(chunks, tokenizer)
    )
    if corpus_token_audit:
        print(
            f"E5 TOKEN AUDIT ({corpus_token_audit['total_chunks']} chunks): "
            f">384={corpus_token_audit['gt_384_tokens']} ({corpus_token_audit['gt_384_pct']}%), "
            f">450={corpus_token_audit['gt_450_tokens']} ({corpus_token_audit['gt_450_pct']}%), "
            f">512={corpus_token_audit['gt_512_tokens']} ({corpus_token_audit['gt_512_pct']}%), "
            f"p90={corpus_token_audit['p90_tokens']}, p99={corpus_token_audit['p99_tokens']}, "
            f"max={corpus_token_audit['max_tokens']}",
            flush=True,
        )

    fixtures = ROOT / "tests/fixtures"
    content = read(fixtures / "full_library_retrieval_content.json")
    holdout = read(fixtures / "full_library_retrieval_holdout_content.json")
    rubric_main = read(fixtures / "full_library_retrieval_rubric.json")["cases"]
    rubric_hold = read(fixtures / "full_library_retrieval_holdout_rubric.json")["cases"]
    rubric_reg = read(fixtures / "full_library_retrieval_regressions.json")["cases"]

    all_content = {"cases": [*content["cases"], *holdout["cases"], *STRESS_CASES]}
    requests = fixture_requests(all_content, scope, saved)

    rubrics: dict[str, dict] = {}
    for group in (rubric_main, rubric_hold, rubric_reg):
        for case_id, qs in group.items():
            for qid, rule in qs.items():
                rubrics[f"{case_id}-{qid}"] = rule
    rubrics.update(STRESS_RUBRIC)

    index, semantic, _ = prepare_runtime(
        chunks,
        terms,
        COMMON / "profile",
        retrieval_module=sr,
        semantic_module=source_semantic,
    )
    eligible = sr._eligible_chunks(next(iter(requests.values())), chunks)
    statistics_full = index.statistics(eligible)
    passages_full = sr._PassageGroups(eligible)

    rows_report = []
    totals = Counter()

    for key, req in requests.items():
        rule = rubrics.get(key)
        if not rule or not rule.get("required_alternatives"):
            continue
        t0 = time.perf_counter()
        top24 = sr.retrieve(req, chunks, limit=24, index=index, semantic=semantic)
        elapsed = time.perf_counter() - t0

        query = " ".join(str(req.get(k) or "") for k in ("title", "description"))
        bm25_all = sr._rank(req, eligible, index=index, statistics=statistics_full)
        sem_200 = semantic.rank(query, eligible, limit=200)
        topic_rows = sr._topic_passages(
            req, eligible, index=index, postings=statistics_full[2], originals=passages_full.by_id
        )
        named_ids = sr._named_scope_sources(
            req, [grp[0] for grp in passages_full.by_source.values()]
        )
        # 1) Single fused list of at most 60 unique passages (3-channel RRF: BM25 + E5 + Topic)
        rrf_3ch = Counter()
        reps_3ch = {}
        for channel_rows in (bm25_all[:200], sem_200, topic_rows[:200]):
            seen_in_channel = set()
            for rank_pos, row in enumerate(channel_rows):
                cid = row["chunk_id"]
                if cid in seen_in_channel:
                    continue
                seen_in_channel.add(cid)
                rrf_3ch[cid] += 1 / (60 + rank_pos + 1)
                reps_3ch.setdefault(cid, row)
        fused_200 = [
            reps_3ch[cid]
            for cid, _ in sorted(rrf_3ch.items(), key=lambda kv: (-kv[1], kv[0]))[:200]
        ]
        fused_60 = fused_200[:60]
        assert len(fused_60) <= 60
        assert len({r["chunk_id"] for r in fused_60}) == len(fused_60)

        # 2) Single fused list of at most 60 unique passages (2-channel RRF: BM25 + E5 only)
        rrf_2ch = Counter()
        reps_2ch = {}
        for channel_rows in (bm25_all[:200], sem_200):
            seen_in_channel = set()
            for rank_pos, row in enumerate(channel_rows):
                cid = row["chunk_id"]
                if cid in seen_in_channel:
                    continue
                seen_in_channel.add(cid)
                rrf_2ch[cid] += 1 / (60 + rank_pos + 1)
                reps_2ch.setdefault(cid, row)
        rrf_2ch_60 = [
            reps_2ch[cid]
            for cid, _ in sorted(rrf_2ch.items(), key=lambda kv: (-kv[1], kv[0]))[:60]
        ]
        assert len(rrf_2ch_60) <= 60

        # 3) Multi-channel union pool (reported strictly separately from single-list Recall@60)
        union60_map = {}
        for channel_rows in (bm25_all[:60], sem_200[:60], topic_rows[:60]):
            for row in channel_rows:
                union60_map.setdefault(row["chunk_id"], row)
        multichannel_union60 = list(union60_map.values())

        union200_map = {}
        for channel_rows in (bm25_all[:200], sem_200[:200], topic_rows[:200]):
            for row in channel_rows:
                union200_map.setdefault(row["chunk_id"], row)
        multichannel_union200 = list(union200_map.values())

        ob_rows = []
        for group in rule["required_alternatives"]:
            ob_id = group["id"]
            alts = group["alternatives"]
            r24_lit = first_rank(top24, alts, require_source=True)
            r24_eq = first_rank(top24, alts, require_source=False)
            r_bm25_lit = first_rank(bm25_all[:200], alts, require_source=True)
            r_bm25_eq = first_rank(bm25_all[:200], alts, require_source=False)
            r_sem_lit = first_rank(sem_200, alts, require_source=True)
            r_sem_eq = first_rank(sem_200, alts, require_source=False)
            r_topic_lit = first_rank(topic_rows[:200], alts, require_source=True)
            r_topic_eq = first_rank(topic_rows[:200], alts, require_source=False)
            r_fused60_lit = first_rank(fused_60, alts, require_source=True)
            r_fused60_eq = first_rank(fused_60, alts, require_source=False)
            r_rrf2ch60_lit = first_rank(rrf_2ch_60, alts, require_source=True)
            r_rrf2ch60_eq = first_rank(rrf_2ch_60, alts, require_source=False)
            r_union60_lit = first_rank(multichannel_union60, alts, require_source=True)
            r_union60_eq = first_rank(multichannel_union60, alts, require_source=False)
            r_union200_lit = first_rank(multichannel_union200, alts, require_source=True)
            r_union200_eq = first_rank(multichannel_union200, alts, require_source=False)

            # Check gold chunk inside its own source (is it in corpus? E5 tokens?)
            gold_chunk = None
            gold_alt = None
            for alt in alts:
                for row in passages_full.by_source.get(alt["source_id"], ()):
                    if matches_alt(row, alt, require_source=True):
                        gold_chunk = row
                        gold_alt = alt
                        break
                if gold_chunk is not None:
                    break
            token_info = (
                gold_quote_token_position(gold_chunk, gold_alt["quote"], tokenizer)
                if gold_chunk is not None and gold_alt is not None
                else None
            )
            source_named = any(alt["source_id"] in named_ids for alt in alts)

            in_fused60_lit = r_fused60_lit is not None
            in_fused60_eq = r_fused60_eq is not None
            in_rrf2ch60_lit = r_rrf2ch60_lit is not None
            in_rrf2ch60_eq = r_rrf2ch60_eq is not None
            in_union60_lit = r_union60_lit is not None
            in_union60_eq = r_union60_eq is not None
            in_union200_lit = r_union200_lit is not None
            in_union200_eq = r_union200_eq is not None

            bucket = "stress" if key.startswith("STRESS-") else "benchmark"
            totals[f"{bucket}_total"] += 1
            totals[f"{bucket}_top24_lit"] += int(r24_lit is not None)
            totals[f"{bucket}_top24_eq"] += int(r24_eq is not None)
            # Pure single-list Recall@60 (strictly <= 60 unique fused passages)
            totals[f"{bucket}_fused60_lit"] += int(in_fused60_lit)
            totals[f"{bucket}_fused60_eq"] += int(in_fused60_eq)
            totals[f"{bucket}_rrf2ch60_lit"] += int(in_rrf2ch60_lit)
            totals[f"{bucket}_rrf2ch60_eq"] += int(in_rrf2ch60_eq)
            # Separately: combined multi-channel union coverage (BM25@60 U E5@60 U Topic@60)
            totals[f"{bucket}_multichannel_union60_lit"] += int(in_union60_lit)
            totals[f"{bucket}_multichannel_union60_eq"] += int(in_union60_eq)
            totals[f"{bucket}_multichannel_union200_lit"] += int(in_union200_lit)
            totals[f"{bucket}_multichannel_union200_eq"] += int(in_union200_eq)
            # Channel-only @60 coverage
            totals[f"{bucket}_bm25_60_lit"] += int(r_bm25_lit is not None and r_bm25_lit <= 60)
            totals[f"{bucket}_sem_60_lit"] += int(r_sem_lit is not None and r_sem_lit <= 60)
            totals[f"{bucket}_topic_60_lit"] += int(r_topic_lit is not None and r_topic_lit <= 60)
            # Cutoff loss vs specialized rescue gain relative to single fused list @60
            if r24_lit is None and in_fused60_lit:
                totals[f"{bucket}_lost_fused60_to_24_lit"] += 1
            if r24_eq is None and in_fused60_eq:
                totals[f"{bucket}_lost_fused60_to_24_eq"] += 1
            if r24_lit is not None and not in_fused60_lit:
                totals[f"{bucket}_rescued_beyond_fused60_lit"] += 1
            if r24_lit is None and in_union60_lit:
                totals[f"{bucket}_lost_union60_to_24_lit"] += 1
            if r24_eq is None and in_union60_eq:
                totals[f"{bucket}_lost_union60_to_24_eq"] += 1
            if token_info and token_info.get("truncated_by_e5"):
                totals[f"{bucket}_gold_truncated_e5"] += 1

            ob_rows.append(
                {
                    "obligation": ob_id,
                    "top24_lit": r24_lit,
                    "top24_eq": r24_eq,
                    "top24_channel": (
                        top24[r24_eq - 1].get("retrieval_channel") if r24_eq else None
                    ),
                    "fused60_lit": r_fused60_lit,
                    "fused60_eq": r_fused60_eq,
                    "rrf2ch60_lit": r_rrf2ch60_lit,
                    "rrf2ch60_eq": r_rrf2ch60_eq,
                    "bm25_lit": r_bm25_lit,
                    "bm25_eq": r_bm25_eq,
                    "sem_lit": r_sem_lit,
                    "sem_eq": r_sem_eq,
                    "topic_lit": r_topic_lit,
                    "topic_eq": r_topic_eq,
                    "source_named": source_named,
                    "in_fused60_lit": in_fused60_lit,
                    "in_fused60_eq": in_fused60_eq,
                    "in_multichannel_union60_lit": in_union60_lit,
                    "in_multichannel_union60_eq": in_union60_eq,
                    "in_multichannel_union200_lit": in_union200_lit,
                    "in_multichannel_union200_eq": in_union200_eq,
                    "gold_tokens": token_info,
                }
            )
            status = (
                "OK-LIT"
                if r24_lit is not None
                else ("OK-EQ" if r24_eq is not None else "MISS")
            )
            if status != "OK-LIT" or (token_info and token_info.get("truncated_by_e5")):
                print(
                    f"  [{status:6s}] {key:10s}.{ob_id:24s} "
                    f"top24(L/E)={r24_lit}/{r24_eq} fused60={r_fused60_lit}/{r_fused60_eq} "
                    f"union60={in_union60_lit}/{in_union60_eq} bm25={r_bm25_lit}/{r_bm25_eq} "
                    f"sem={r_sem_lit}/{r_sem_eq} topic={r_topic_lit}/{r_topic_eq} "
                    f"named={source_named} tok={token_info}",
                    flush=True,
                )

        channels_count = dict(Counter(row.get("retrieval_channel") for row in top24))
        rows_report.append(
            {
                "key": key,
                "retrieval_seconds": round(elapsed, 3),
                "candidate_count": len(top24),
                "fused60_unique_count": len(fused_60),
                "multichannel_union60_unique_count": len(multichannel_union60),
                "multichannel_union200_unique_count": len(multichannel_union200),
                "channels": channels_count,
                "obligations": ob_rows,
            }
        )

    report = {
        "corpus_sha256": manifest.get("corpus_sha256"),
        "sources": len(passages_full.by_source),
        "chunks": len(eligible),
        "corpus_e5_tokens": corpus_token_audit,
        "pool_sizes": {
            "fused60_max_unique": max(r["fused60_unique_count"] for r in rows_report),
            "multichannel_union60_median_unique": round(
                statistics.median(r["multichannel_union60_unique_count"] for r in rows_report), 1
            ),
            "multichannel_union60_max_unique": max(
                r["multichannel_union60_unique_count"] for r in rows_report
            ),
        },
        "totals": dict(totals),
        "median_retrieval_seconds": round(
            statistics.median(r["retrieval_seconds"] for r in rows_report), 3
        ),
        "queries": rows_report,
    }
    out_path = args.output / "recall_cutoff_and_tokens.json"
    save(out_path, report)
    print("\n=== SUMMARY TOTALS ===")
    for k, v in sorted(totals.items()):
        print(f"  {k:32s}: {v}")
    print("SAVED:", out_path, flush=True)


if __name__ == "__main__":
    main()
