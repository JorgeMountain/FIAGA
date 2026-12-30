"""La guía solo anota ubicaciones de pasajes conciliados. No amplía el respaldo."""

from copy import deepcopy

import pytest

from pqrs_claro.claim_grounding import grounding
from pqrs_claro.numeric_guide import with_numeric_guide


def _context():
    source = dict(
        chunk_id="c",
        source_id="s",
        title="Expediente 980",
        page=4,
        line_start=30,
        line_end=34,
        role="antecedent",
        quote="Texto externo 910.\r\nEl 4 de marzo\r\nde 2024 se indicó COP 2.500.\r\n"
        "Revisión del 8 %.\r\nFuera del pasaje 920.",
    )
    record = dict(
        supports=[source],
        citation_locations=[
            dict(
                kind="coverage",
                aspect_index=0,
                citation_index=0,
                source_id="s",
                chunk_id="c",
                page=4,
                chunk_line_start=30,
                chunk_line_end=34,
                passage_line_start=2,
                passage_line_end=4,
            )
        ],
        sufficiency=dict(
            coverage=[
                dict(
                    use="attributed_content",
                    citations=[
                        dict(chunk_id="c", quote="".join(source["quote"].splitlines(True)[1:4]))
                    ],
                )
            ]
        ),
    )
    text = "Se indicó $2.500,00 el 2024-03-04 con revisión de 8%."
    paragraph = dict(text=text, cited_chunk_ids=["c"])
    audit = grounding(record, [paragraph])
    return dict(
        draft=dict(paragraphs=[dict(text=text, cited_chunk_ids=["S1"])]),
        statement_review=audit.prompt,
    )


def test_dates_crossing_lines_currency_and_percent_with_the_native_line_contract():
    context = _context()
    original = deepcopy(context)
    enriched = with_numeric_guide(context)
    assert enriched["numeric_review"]["items"] == [
        dict(
            statement_id="T1",
            values=[
                dict(literal="$2.500,00", locations=[["L1", "S1", 3, 3]]),
                dict(literal="2024-03-04", locations=[["L1", "S1", 2, 3]]),
                dict(literal="8%", locations=[["L1", "S1", 4, 4]]),
            ],
        )
    ]
    assert context == original
    assert with_numeric_guide(enriched) is enriched


def test_no_numbers_from_labels_outside_lines_or_other_statements():
    context = _context()
    review = context["statement_review"]
    passage = review["passages"]["L1"]
    review["passages"]["L2"] = dict(passage, text="910, 920, 2024 y 8.", start=5, end=5)
    statement = review["statements"][0]
    statement["text"] = passage["locator"] + " 910, 920, 2024, 8 y USD 2500."
    values = with_numeric_guide(context)["numeric_review"]["items"][0]["values"]
    assert [v["literal"] for v in values] == ["910", "920", "2024", "8", "USD 2500"]
    assert all(not v["locations"] for v in values)


@pytest.mark.parametrize(
    "damage",
    [
        {"end": 5},
        {"start": True},
        {"page": None},
        {"chunk_start": 0},
        {"source": "S2"},
        {"source": "F1"},
        {"text": ""},
        {"text": None},
    ],
)
def test_skip_inconsistent_passage(damage):
    context = _context()
    context["statement_review"]["passages"]["L1"].update(damage)
    assert with_numeric_guide(context) is context


def test_skip_contract_sum_missing_permissions_and_mixed_written_facts():
    context = _context()
    statement = context["statement_review"]["statements"][0]
    statement["contract_sum"] = {"passage_ids": ["L1"]}
    assert with_numeric_guide(context) is context
    del statement["contract_sum"]
    statement["allowed_passage_ids"].append("L9")
    assert with_numeric_guide(context) is context
    statement["allowed_passage_ids"].pop()
    context["draft"]["paragraphs"][0]["cited_fact_ids"] = ["F1"]
    assert with_numeric_guide(context) is context


def test_repair_only_uses_targets_and_their_citations_without_selecting_one_match():
    context = _context()
    passages = context.pop("statement_review")["passages"]
    passages["L2"] = dict(passages["L1"], start=7, end=7, text="8% y 8%.")
    passages["L3"] = dict(passages["L1"], source="S2")
    context["authorized_passages"] = passages
    context["draft"]["paragraphs"].append(dict(text="8% y 8 %", cited_chunk_ids=["S1"]))
    assert with_numeric_guide(context) is context
    context["repair_targets"] = [1]
    assert with_numeric_guide(context)["numeric_review"]["items"] == [
        dict(
            paragraph_index=1,
            values=[dict(literal="8%", locations=[["L1", "S1", 4, 4], ["L2", "S1", 7, 7]])],
        )
    ]


def test_no_guide_on_plain_text_or_when_guide_would_overflow():
    context = _context()
    statement = context["statement_review"]["statements"][0]
    statement["text"] = "La autorización queda pendiente."
    assert with_numeric_guide(context) is context
    statement["text"] = " ".join(str(i) for i in range(500))
    assert with_numeric_guide(context) is context
