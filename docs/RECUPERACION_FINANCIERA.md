# FIAGA · Segunda lectura del lote financiero de la Ola 3A

El filtro inicial conserva el archivo íntegro fuera del índice cuando detecta material que exige revisión. Una segunda lectura local recupera campos útiles en una copia separada. El catálogo mantiene un asiento por original aun si no se obtuvo un extracto. Los originales, los manifiestos, las conversiones, las transcripciones y los ensayos se mantienen fuera del repositorio.

## Uso en una PQRS

- El buscador consulta los extractos de `archivo-z-general` en los expedientes que ya tienen esa colección autorizada. No se modifican los permisos ni se sobrescriben borradores anteriores.
- Las filas de Excel se leen por columna y contexto. La proyección conserva posiciones, omite contenido no autorizado y excluye fórmulas y objetos. En texto se guardan fragmentos literales separados. Un localizador permite ubicar un soporte sin atribuirle una cifra.
- Se conserva la huella de cada procedencia aunque dos extractos sean idénticos. La selección comprueba el alcance del original y del derivado y excluye el escrito de entrada. Los extractos requieren revisión, no completan un total y no se ofrecen como anexos originales.
- En listados con matriz y constancia SECOP, el cotejo auxiliar busca una referencia de contrato estructurada que aparezca una sola vez en el inventario. Revalida el texto y los permisos antes de mostrar un recuento en **Cobertura por campo**. Una coincidencia pendiente no demuestra la relación contractual ni un desembolso. Es necesario comprobar entidad, fecha, identificador, importe, naturaleza de la operación y soporte original.

## Reproducción local

Partir del lote de la [Ola 3A](OLA_3A_RAG.md) verificado antes de la segunda lectura, con sus carpetas de conversión y OCR. Usar una carpeta privada nueva, mantener el acceso a los originales y dejar disponible el índice anterior. Ejecutar cada paso solo si el anterior terminó correctamente. El piloto necesita las referencias locales y las constancias congeladas del escrito R01.

```powershell
$run = './scripts/dev-python.ps1'
$prev = 'D:/fiaga_ola3'
$work = 'D:/fiaga_recuperacion_nueva'
$stage = "$work/corpus"
$frozen = 'tmp/fiaga-verificacion-real/ia507-d7381fe1'
$before = "$work/metrics/antes"
$after = "$work/metrics/despues"

& $run -m scripts.financial_eval --corpus "$prev/corpus" --previous $frozen --stage initial --output $before
& $run -m scripts.financial_eval --corpus "$prev/corpus" --previous $frozen --stage local --output $before

& $run scripts/wave2.py snapshot $stage --source "$prev/corpus"
& $run -m scripts.financial_sheets $prev "$work/sheets"
& $run -m scripts.financial_pages $prev "$work/pages"
& $run -m pqrs_claro.financial_recovery $stage
& $run -m scripts.wave3_dossiers $stage --previous $frozen
& $run scripts/wave2.py verify $stage
& $run scripts/wave2.py vectors $stage
& $run -m scripts.financial_id_check $prev $frozen "$work/ids.json"
& $run -m scripts.financial_references $stage $frozen

& $run -m scripts.financial_eval --corpus $stage --previous $frozen --stage initial --output $after
& $run -m scripts.financial_eval --corpus $stage --previous $frozen --stage local --output $after --baseline $before
```

El cotejo de identificadores trabaja sobre el texto legible, incluidas las transcripciones disponibles. Una ausencia de coincidencias no descarta números ilegibles o formatos distintos. La medición separa el piloto de recuperación inicial del recorrido con matriz y búsqueda dirigida. Se comparan las seis colecciones vinculadas y una copia del ensayo con el archivo general. Las fichas se reutilizan sin red ni generación remota.

## Controles de publicación

Revisar `recovery-stats.json`, `verify-stats.json`, la comprobación del índice normativo y `metrics/despues/comparacion.json`. Confirmar la cobertura de los manifiestos, las huellas, el estado de los índices, la estabilidad de las referencias, las citas y los anexos. Verificar los controles de acceso tanto con la colección autorizada como sin ella. Conservar la carpeta de extractos junto al catálogo. Publicar y revertir con el procedimiento de la Ola 3A. La reversión de datos requiere conservar la ruta anterior y sus archivos.
