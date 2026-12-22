"""Genera una vista local por pregunta sin incluir consultas, rutas ni textos de fuentes."""

import argparse
import json
from pathlib import Path

from scripts.wave5_eval import check_parity, check_traces, compare


def caution(row):
    """Mostrar por separado las limitaciones de los pasajes anotados."""
    if "support" not in row:
        return ""
    evidence = [row["support"][r - 1]["flags"] for r in row["ranks"] if r]
    if any(item.get("identity_conflict") for item in evidence):
        return "Código en conflicto"
    if any(item.get("mention_only") for item in evidence):
        return "Solo una mención"
    if any(item.get("review_only") for item in evidence):
        return "Solo para cotejo"
    if any(item.get("object_scope") == "modificacion" for item in evidence):
        return "Objeto de una modificación"
    return ""


def project(before, after, repeat=None):
    compare(before, after)
    points = []
    for a, b in zip(before["rows"], after["rows"], strict=True):
        points.append(
            dict(
                key=f"{b['id']} · {b['request']}",
                group=b["group"],
                topic=b["topic"],
                old=a["ranks"],
                new=b["ranks"],
                a=a["elapsed"],
                b=b["elapsed"],
                false_link=b["false_link"],
                count=b["count"],
                caution=caution(b),
            )
        )
    if repeat is not None:
        if any(after[k] != repeat[k] for k in ("protocol", "seal", "vector", "query_seal")):
            raise ValueError("La verificación usa otra generación, muestra o consulta.")
        fixed = (
            "id",
            "request",
            "topic",
            "group",
            "requirements",
            "ranks",
            "signature",
            "literal_hash",
            "result_hash",
            "count",
            "false_link",
            "echoes",
            "review",
        )
        for point, tested, checked in zip(points, after["rows"], repeat["rows"], strict=True):
            if any(tested[key] != checked[key] for key in fixed):
                raise ValueError("Cambió el resultado de " + point["key"])
            point["repeat"] = checked["elapsed"]
    return points


def render(before, after, repeat=None, *, wave=5, reverse=None):
    points = project(before, after, repeat)
    if reverse is not None:
        if repeat is not None:
            raise ValueError("Elija una repetición única o un segundo par invertido.")
        previous, current = reverse
        check_parity(before, after)
        check_parity(current, previous)
        if before["pair"] == previous["pair"]:
            raise ValueError("El segundo par requiere otra sesión.")
        for first, second in ((before, previous), (after, current)):
            keys = ("code", "vector", "protocol", "query_seal", "seal")
            if any(first[k] != second[k] for k in keys):
                raise ValueError("Cambió el código, la generación o las consultas entre pares.")
            check_traces(first, second)
        for point, a, b in zip(points, previous["rows"], current["rows"], strict=True):
            point.update(a2=a["elapsed"], b2=b["elapsed"])
    data = json.dumps(points, ensure_ascii=True, allow_nan=False)
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    if wave >= 6:
        template = template.replace("OLA 4 → OLA 5", f"OLA {wave - 1} → OLA {wave}")
        template = template.replace("Ola 4 y en la Ola 5", f"Ola {wave - 1} y en la Ola {wave}")
        template = template.replace(
            "</footer>",
            "<p>Las referencias con advertencia cuentan en la comparación literal. "
            "Una mención dentro de otra acta o un código contradictorio requieren cotejo. "
            "El objeto de una adición puede diferir del contrato original. Las filas de Excel "
            "son ejemplos y por sí solas no demuestran un total.</p></footer>",
        )
    return template.replace("__MEASUREMENTS__", data.replace("<", r"\u003c"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--verify", type=Path, help="Repetición posterior con la versión final")
    cli.add_argument(
        "--reverse", type=Path, nargs=2, metavar=("ANTERIOR", "NUEVA"),
        help="Segunda medición, con el orden de ejecución invertido",
    )
    cli.add_argument("--wave", type=int, choices=(5, 6, 7), default=5)
    args = cli.parse_args()
    html = render(
        *(json.loads(path.read_text(encoding="utf8")) for path in (args.before, args.after)),
        repeat=json.loads(args.verify.read_text(encoding="utf8")) if args.verify else None,
        reverse=[json.loads(p.read_text(encoding="utf8")) for p in args.reverse]
        if args.reverse else None,
        wave=args.wave,
    )
    with args.output.open("x", encoding="utf8") as f:
        f.write(html)
