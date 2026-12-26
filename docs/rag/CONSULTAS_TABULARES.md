# Consultas de Excel en FIAGA

FIAGA lee los datos indexados de Excel y CSV. El libro fuente se conserva intacto. El [gestor de anexos](../flujos/GESTOR_ANEXOS.md) puede generar un libro nuevo con los resultados y la ubicación de cada fila en el original.

## Uso automático en una PQRS

Al preparar un punto en Fuentes o en la bolsa, FIAGA busca una matriz cuando identifica un inventario contractual con periodo, valor y contraparte. La colección que contiene la hoja debe estar vinculada al expediente. La preparación de un punto respeta el alcance de ese punto. Una consulta no amplía permisos ni modifica las colecciones.

La identificación automática está especializada en listados y consolidados contractuales. La hoja necesita columnas inequívocas de número, contraparte, cuantía y fecha de firma. Se descartan extracciones incompletas. Si hay varias hojas compatibles, filtros específicos que el plan no reconoce o fechas insuficientes, FIAGA conserva la búsqueda habitual sin escoger un consolidado por aproximación.

- La fecha de radicación confirmada fija el corte cuando así se solicita. A falta de confirmación se puede usar la fecha del escrito, marcada como provisional.
- La matriz separa firmas del periodo, firmas anteriores, posteriores, fechas desconocidas y posibles duplicados. La ejecución de un contrato suscrito antes del periodo se comprueba en el expediente.
- Cada subtotal identifica cuántas filas tienen un valor utilizable. Los vacíos, los textos ilegibles y los importes ambiguos quedan fuera del cálculo. El cero se conserva. Un aporte pactado o un valor ejecutado no acreditan un giro.
- El cruce con SECOP II requiere un identificador de contrato inequívoco. Una hoja auxiliar del mismo libro puede acreditar el identificador mediante una relación explícita de fila, referencia y contraparte. Varios contratos pueden compartir proceso. Los recuentos y valores de las dos fuentes se mantienen separados.
- La respuesta conserva los pendientes y requiere revisión. La cita enlaza una fila de referencia con el resumen de la consulta. El anexo detalla las filas, subtotales anuales y por contraparte, diferencias y alcance. Al descargar, FIAGA comprueba otra vez el acceso, la versión del libro y el resultado. Dos puntos con el mismo desglose pueden compartir un anexo.

## API de consulta general

`POST /api/corpus/tabular-query` consulta una hoja indexada mediante su identificador. En el flujo de un expediente se incluye su `case_id`. Los nombres de campos deben ser los encabezados de la hoja. El cliente declara las operaciones y el servidor las ejecuta sobre los datos del corpus.

```json
{
  "case_id": "expediente-de-prueba",
  "sheet_id": "identificador-de-la-hoja",
  "start_column": "Fecha de suscripción",
  "date_from": "2024-01-01",
  "date_to": "2024-12-31",
  "group_by": ["Entidad contraparte"],
  "distinct_by": ["Número de contrato", "Entidad contraparte"],
  "sum_columns": ["Valor total", "Valor girado"],
  "limit": 10
}
```

`equals_filters` y `contains_filters` admiten pares de columna y texto. Con `end_column` se filtran intervalos que se solapan, incluyendo los extremos. Sin esa columna se evalúa una fecha puntual. El límite de 0 a 500 solo afecta el detalle visible. Los cálculos usan todas las filas coincidentes de la hoja indexada.

`matched_count` cuenta filas y `distinct_count` cuenta claves distintas completas. Pedir claves distintas no elimina filas de las sumas. Cada entrada de `sums` ofrece un total decimal como texto o `null` si no hay cantidades válidas, junto con sus conteos de cobertura. Revise `complete`, `truncated`, `date_missing_count` y `date_invalid_count` antes de interpretar un subtotal. Cada grupo incluye `excel_rows` para cotejar el original.

## Repetición local de la prueba

`scripts/replay_contract_tables.py` recibe la carpeta de la prueba de clasificación anterior, la carpeta del piloto con la identificación original y un directorio nuevo de salida. Verifica las preguntas y constancias, copia la biblioteca temporalmente, vincula la colección de matrices solo en la copia y regenera los borradores y los anexos con el corpus configurado. No llama a SECOP II ni al modelo. Los resultados son de revisión interna.

Las pruebas `tests/test_tabular_*.py` cubren importes y fechas, alcance, agregaciones, pérdida de acceso, comprobación de versiones, preparación con y sin respuesta del conector, revisión y regeneración del libro.
