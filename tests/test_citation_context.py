"""Límites de los artículos partidos y de los respaldos sin marcador."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from pqrs_claro.literal_ranges import materialize_with_trace, seal_ranges
from pqrs_claro.targeted_citations import repair_references


def page(text, number=3, first=1, **changes):
    last = first + len(text.splitlines()) - 1
    return {
        "source_id": "a", "document_id": "a", "collection_id": "c",
        "title": "Acuerdo 12 de 2009 (2009-11-28)", "category": "institutional_norm",
        "chunk_id": f"a:{number}:{first}:{last}", "page": number,
        "version": 1, "sha256": "a" * 64, "extraction_revision": "v1", "quote": text,
        "line_start": first, "line_end": last, "is_latest": True, "needs_review": False,
        "retrieval_metadata": {
            "window_kind": "same_page", "passage_confidence": {
                "status": "clean", "literal": True, "public_norm": True,
            },
        },
        **changes,
    }


def cite(n, start, end):
    return dict(n=n, inicio=start, fin=end)


def draft(text, *items):
    return dict(respuesta=text, estado="completa", evidencia=list(items))


PREFIX = "Artículo 8. Sólo se expide la copia en dos casos:\na) De oficio;"
LAST = "b) A petición del titular."
END = f"            Secretaría General\n\n{LAST}\nSalvo reserva."
FOOT = "Acuerdo 12 de 2009          3      BD - Registro Normativo"
LIST = draft("Sólo de oficio o a petición del titular, salvo reserva [4][2].",
             cite(4, 2, 2), cite(2, 3, 3))


def split_article():
    return {4: page(PREFIX, first=3), 2: page(END, number=4),
            9: page(f"Contenido anterior.\n\n{PREFIX}\n{FOOT}")}


def test_separate_ranges_for_explicitly_linked_contiguous_items():
    rows = split_article()
    answer, issues, trace = materialize_with_trace(LIST, seal_ranges(rows))
    assert not issues and answer["respuesta"] == LIST["respuesta"]
    assert answer["evidencia"] == [dict(n=4, cita=PREFIX), dict(n=2, cita=END)]
    assert trace[0]["continued_by"] == 2 and trace[0]["boundary_witness"] == 9
    assert [(z["page"], z["line_start"], z["line_end"]) for z in trace] == [(3, 3, 4), (4, 1, 4)]


@pytest.mark.parametrize(("n", "change"), [
    (2, dict(page=5)), (2, dict(line_start=2, line_end=5)), (2, dict(source_id="b")),
    (2, dict(version=2)), (2, dict(sha256="b" * 64)), (2, dict(collection_id="x")),
    (2, dict(extraction_revision="v2")), (2, dict(needs_review=True)),
    (2, dict(quote=END.replace("b)", "d)"))), (2, dict(quote=END.replace(LAST, "b) Si,"))),
    (2, dict(quote=END.replace("Secretaría General", "Artículo 9."))),
    (9, dict(quote=f"Contenido anterior.\n\n{PREFIX}\nSalvo si hay reserva.")),
    (9, dict(quote=f"Contenido anterior.\n\n{PREFIX.replace('Sólo', 'Nunca')}\n{FOOT}")),
    (9, dict(quote=f"Contenido anterior.\n\n{PREFIX}\n{FOOT.replace('3', '5')}")),
    (9, dict(retrieval_metadata={})), (9, dict(document_id="b")), (9, dict(needs_review=True)),
    (4, dict(case_id="expediente")),
])
def test_any_gap_or_version_change_blocks_cross_page_context(n, change):
    rows = split_article()
    rows[n].update(change)
    result, errors, _ = materialize_with_trace(LIST, seal_ranges(rows))
    assert errors and 4 not in {x["n"] for x in result["evidencia"]}


@pytest.mark.parametrize("text", ["Por oficio [4]. Otro dato [2].", "Ambos casos [2].",
                                    "Texto [4][2]. Otro [4]."])
def test_no_inferred_link_to_the_following_page(text):
    sealed = seal_ranges(split_article())
    result, errors, _ = materialize_with_trace(dict(LIST, respuesta=text), sealed)
    assert errors and 4 not in {x["n"] for x in result["evidencia"]}


@pytest.mark.parametrize("limit", [
    "Parágrafo. Sólo lo autoriza el responsable.",
    "PARÁGRAFO 2º. En ningún caso se permite circular el original.",
    "Parágrafo 1: Excepto el original.",
    "Parágrafo. Cuando excepcionalmente se requiera, firmará el titular.",
])
def test_explicit_limitation_must_be_in_the_reader_window(limit):
    rows = {1: page("Se permite entregar copia.\n" + limit)}
    proposal = draft("Se permite entregar copia [1].", cite(1, 1, 1))
    result, issues, _ = materialize_with_trace(proposal, rows)
    assert not issues and result["evidencia"][0]["cita"].endswith(limit)
    limited, issues, _ = materialize_with_trace(proposal, rows, {1: (1, 1)})
    assert not limited["evidencia"] and issues == [dict(n=1, code="incomplete_context")]


def test_missing_or_hidden_window_cannot_be_used_as_witness():
    rows = split_article()
    for witness in ({}, {9: (1, 4)}, {9: (True, 5)}):
        bounds = {4: (1, 2), 2: (1, 4), **witness}
        _, errors, _ = materialize_with_trace(LIST, seal_ranges(rows, bounds), bounds)
        assert errors == [dict(n=4, code="incomplete_context")]
    sealed = seal_ranges(rows)
    sealed[9]["title"] += " (actualizado)"
    assert materialize_with_trace(LIST, sealed)[1] == [dict(n=4, code="incomplete_context")]


WEB = ("www.portal.edu.co >> Estudios >> Formulario 2028-\n"
       "1. El aspirante tendrá en cuenta\nlas siguientes instrucciones:\n\n"
       "- Se requiere copia a color.\nExcepto en la sede virtual.")


def test_introductory_web_address_does_not_exclude_a_complete_instruction():
    rows = {2: page(WEB, first=9)}
    selected = draft("Se requiere copia a color, excepto en la sede virtual [2].", cite(2, 5, 5))
    result, errors, _ = materialize_with_trace(selected, seal_ranges(rows))
    assert not errors and result["evidencia"] == [dict(n=2, cita=WEB)]
    for limits in ({2: (2, 6)}, {2: (1, 5)}):
        assert materialize_with_trace(selected, seal_ranges(rows, limits), limits)[1]
    assert materialize_with_trace(selected, rows)[1]
    for text in (WEB.replace("www.", "excepto en "), WEB.replace("1. El", "1 el")):
        assert materialize_with_trace(selected, seal_ranges({2: page(text, first=9)}))[1]


ARTICLE = ("Artículo 9. Para participar en la convocatoria deberán adjuntar el certificado de "
           "inscripción y la constancia de pago.\nSalvo el trámite de exención.")


def duplicate(**change):
    extra = page(ARTICLE.replace(" deberán", "\n deberán"), number=5, document_id="b",
                 source_id="b", sha256="b" * 64, chunk_id="b:5:1:3",
                 title="Acuerdo 12 · 2009/11/28 · Serie institucional")
    extra.update(change)
    return {3: page(ARTICLE), 8: extra}


def resolve(rows, ambiguous=False):
    text = "Se pide certificado y constancia, salvo exención [3]."
    proposal = draft(text, cite(3, 1, 1), cite(8, 1, 2))
    if ambiguous:
        rows[7] = page(ARTICLE)
        proposal["respuesta"] += " Ver también [7]."
        proposal["evidencia"].append(cite(7, 1, 1))
    limits = {n: (1, len(r["quote"].splitlines())) for n, r in rows.items()}
    sealed = seal_ranges(rows, limits)
    ans, errors, _ = materialize_with_trace(proposal, sealed, limits)
    original = deepcopy(ans)
    call = Mock()
    result = repair_references("¿Qué se pide?", ans, sealed, limits, call, issues=errors)
    call.assert_not_called()
    assert original == ans and ans["respuesta"] == result["answer"]["respuesta"]
    return result


def test_duplicate_unlinked_article_never_becomes_a_second_source():
    result = resolve(duplicate())
    assert not result["issues"]
    assert result["answer"]["evidencia"] == [dict(n=3, cita=ARTICLE)]
    assert result["actions"] == [dict(code="unlinked_duplicate_article", n=8, retained=3)]


@pytest.mark.parametrize("change", [
    dict(title="Acuerdo 12 · 2009/11/27"), dict(title="Acuerdo 22 · 2009/11/28"),
    dict(version=2), dict(collection_id="other"), dict(category="national_norm"),
    dict(quote=ARTICLE.replace("deberán", "no deberán").replace(" el", "\n el", 1)),
    dict(quote=ARTICLE.replace(" deberán", "\n deberán").replace("Salvo", "Incluido")),
    dict(quote=ARTICLE.replace(" deberán", "\n deberán").replace("Salvo", "[correo]")),
])
def test_near_match_stays_pending(change):
    result = resolve(duplicate(**change))
    assert result["issues"] and not result["actions"]


def test_no_duplicate_decision_when_multiple_aliases_match():
    result = resolve(duplicate(), ambiguous=True)
    assert result["issues"] and not result["actions"]


def test_duplicate_text_cannot_hide_a_cut_exception_or_unsealed_view():
    rows = duplicate()
    limits = {3: (1, 2), 8: (1, 3)}
    for candidates, truncate in [(rows, False), (seal_ranges(rows, limits), True)]:
        citations = []
        for n, row in rows.items():
            quote = row["quote"].partition("Salvo")[0] if truncate else row["quote"]
            citations.append(dict(n=n, cita=quote))
        ans = draft("Aportar ambos documentos [3].", *citations)
        call = Mock()
        result = repair_references("¿Qué se exige?", ans, candidates, limits, call)
        call.assert_not_called()
        assert result["issues"] == [dict(n=8, code="missing_marker")]
        assert result["answer"] == ans
