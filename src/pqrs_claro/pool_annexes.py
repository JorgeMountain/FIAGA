"""Selección, vigencia y entrega de los anexos en la bolsa administrativa."""

from functools import partial

from .annexes import plan_annexes
from .office_renderer import annex_metadata
from .pool_text import reply_text
from .storage import Conflict


def remember_citations(row):
    if "paragraphs" in row:
        row["annex_citations"] = sorted(
            {key for p in row["paragraphs"] for key in p.get("cited_chunk_ids", [])}
        )


def _read_contribution(service, case_id, file_id, filename):
    name, data = service.attachment(case_id, file_id)
    if name != filename:
        raise Conflict("El nombre del soporte cambió.")
    return data


def _contributions(service, case_id, rows, tasks):
    labels = {r["id"]: str(r.get("label") or r["id"]) for r in rows}
    for task in tasks:
        if task["request_id"] not in labels:
            continue
        for item in task.get("contributions", []):
            for file in item["files"]:
                yield dict(
                    id=file["id"],
                    request_id=task["request_id"],
                    filename=file["filename"],
                    label=labels[task["request_id"]],
                    read=partial(
                        _read_contribution, service, case_id, file["id"], file["filename"]
                    ),
                )


def make_plan(service, case_id, snapshot, tasks):
    scope = snapshot.get("allowed_collection_ids") or []
    if (
        snapshot.get("scope_revoked")
        or snapshot.get("stale")
        or scope
        and (not service.library or service.library.scope_revoked(case_id, scope))
    ):
        raise Conflict("El acceso a las fuentes cambió. Actualiza la revisión de los anexos.")
    rows = snapshot["requests"]
    return plan_annexes(
        service.library,
        case_id,
        rows,
        flow="pool",
        contributions=_contributions(service, case_id, rows, tasks),
    )


def saved_selection(snapshot, plan):
    expected = snapshot.get("annexes", [])
    available = {item["source_id"]: annex_metadata(item) for item in plan.options}
    ids = [item["source_id"] for item in expected if available.get(item["source_id"]) == item]
    changed = len(ids) != len(expected) or snapshot.get("annex_confirmation", False)
    return ids, changed


def set_selection(snapshot, plan, ids):
    """Guardar solo el manifiesto. Nunca se admiten binarios, títulos ni rutas del cliente."""
    selected = [annex_metadata(item) for item in plan.select(ids)]
    letter = snapshot.get("letter") or {}
    rewrite = bool(selected or snapshot.get("annexes") or letter.get("managed_annexes"))
    snapshot["annexes"] = selected
    snapshot.pop("annex_confirmation", None)
    if rewrite:
        letter = dict(letter, managed_annexes=selected, attachment_source_ids=list(ids))
        snapshot["letter"] = letter
        snapshot["text"] = reply_text(snapshot["requests"], letter)


def refresh_selection(service, case_id, snapshot, tasks, *, importing=False):
    """Al recalcular nunca reemplazar un archivo elegido por otro de distinto contenido."""
    plan = make_plan(service, case_id, snapshot, tasks)
    letter = snapshot.get("letter") or {}
    changed = False
    if importing and "attachment_source_ids" in letter:
        ids = letter["attachment_source_ids"]
    elif "annexes" in snapshot:
        ids, changed = saved_selection(snapshot, plan)
    else:
        ids = plan.defaults
    set_selection(snapshot, plan, ids)
    if changed:
        snapshot["annex_confirmation"] = True


def check_selection(snapshot, plan):
    ids, changed = saved_selection(snapshot, plan)
    if changed:
        raise Conflict("Cambió un anexo. Revisa y guarda la selección antes de aprobar.")
    selected = plan.select(ids)
    if selected:
        letter = snapshot.get("letter") or {}
        if (
            letter.get("managed_annexes") != snapshot["annexes"]
            or reply_text(snapshot["requests"], letter) != snapshot["text"]
        ):
            raise Conflict("Los anexos y el texto del oficio ya no coinciden.")
    return selected
