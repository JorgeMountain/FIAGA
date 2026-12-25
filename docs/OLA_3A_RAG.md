# Ola 3A de FIAGA

La carga se ejecuta sobre una copia del corpus de la Ola 2. Las búsquedas en la aplicación usan la generación indicada por `PQRS_CLARO_CORPUS_DIR`. El expediente conserva sus colecciones autorizadas. Agregar documentos a una colección no la habilita en expedientes que carecen de acceso.

## Qué cambia para quien prepara una respuesta

- El buscador distingue los campos solicitados. Prioriza contratos y matrices para cuantías, documentos de tesorería para pagos, actas para hitos y normas para fundamentos. Se mantienen las búsquedas textual y vectorial. La ordenación nativa de FTS5 conserva los pesos BM25 y los filtros de acceso antes de los límites.
- En los listados compatibles de convenios y contratos, la evaluación recibe primero la cobertura de la matriz y su contraste con SECOP II. Cada fila de ejemplo es localizable. Para informar subtotales se recorre la hoja completa, se valida la fuente y se descuentan los registros que no cumplen el corte. La cobertura mide presencia de datos y puede revelar contradicciones.
- Cuando faltan soportes y hay una pista admisible, se hace como máximo una ampliación dirigida. La evaluación anterior se conserva si la nueva pierde citas o requisitos respaldados. Para giros de un listado se exige el identificador único de un contrato coincidente sin conflictos del periodo. Los importes contratados, las órdenes y las facturas por sí solos no prueban un desembolso.
- **Cobertura por campo** muestra las filas con dato, discrepancias y el resultado de la segunda búsqueda. No cambia el estado de aprobación de un oficio. Los resultados históricos se mantienen para lectura con su evidencia original. Para obtener el nuevo análisis se vuelve a preparar la petición.
- Los enlaces derivados conservan la procedencia de cada bloque. Se revalida el documento frente a la huella, el texto literal, la colección, los identificadores y el corte temporal. Las relaciones indirectas requieren un puente documental inequívoco. El nombre de un contratista por sí solo es insuficiente.

## Preparar otra copia del piloto

Se necesitan el inventario de la Ola 2, el acceso a los originales y las herramientas locales de conversión y OCR. Usar una carpeta privada nueva para los derivados, fuera del repositorio. Verificar la salida de cada paso. El OCR y las conversiones se pueden retomar.

```powershell
$run = './scripts/dev-python.ps1'
$prev = 'D:/fiaga_ola2'
$work = 'D:/fiaga_3a_nueva'
$stage = "$work/corpus"
$frozen = 'tmp/fiaga-verificacion-real/ia507-d7381fe1'
& $run scripts/wave2.py snapshot $stage --source "$prev/corpus"
& $run scripts/wave3_financial.py prepare $stage --previous $prev
& $run scripts/wave3_financial.py native $stage --workers 3
& $run scripts/wave3_financial.py convert $stage --previous $prev --workers 3
& $run scripts/wave3_financial.py merge $stage
& $run scripts/wave3_financial.py ocr $stage --workers 3
& $run scripts/wave3_financial.py merge $stage
& $run scripts/wave3_financial.py review $stage
& $run scripts/wave3_dossiers.py $stage --previous $frozen
& $run scripts/wave2.py verify $stage
& $run scripts/wave2.py vectors $stage
```

La primera revisión cubre todas las filas de los libros y todas las páginas con lectura disponible. Ante indicios personales o bancarios, el original se conserva fuera del buscador. La [segunda lectura del lote financiero](RECUPERACION_FINANCIERA.md) recupera campos, filas y fragmentos en copias parciales vinculadas al original. Los archivos temporales requieren el mismo control de acceso. Los extractos quedan marcados para revisión.

El piloto financiero no modifica la normativa. Verificar la integridad de las bases y que la normativa coincida con el origen. Si hubo cambios normativos, regenerar ese índice antes de la verificación y los vectores. La construcción incremental reutiliza solo vectores compatibles. La tabla de vínculos se reconstruye antes de fijar la huella del corpus.

## Medición reproducible

Congelar el código, el índice, los enunciados, el corte, los permisos y las referencias de partida. Ejecutar la primera orden con el código y los datos anteriores. Volver a ejecutar con el nuevo código y la copia verificada. Para separar el efecto del crecimiento del archivo, repetir el código nuevo con el índice anterior.

```powershell
& $run -m scripts.wave3_eval --corpus "$prev/corpus" --burst 1 3 5 10 --output "$work/antes.json"
& $run -m scripts.wave3_eval --corpus $stage --baseline "$work/antes.json" --burst 1 3 5 10 --output "$work/despues.json"
& $run -m scripts.wave3_eval --corpus "$prev/corpus" --baseline "$work/antes.json" --output "$work/mixto.json"
& $run -m scripts.wave2_eval --previous $frozen --corpus $stage --baseline output/qa/ola-2-revision/rag-despues.json --output "$work/puntos.json"
$original = $env:PQRS_CLARO_CORPUS_DIR
try {
    $env:PQRS_CLARO_CORPUS_DIR = $stage
    & $run -m scripts.replay_contract_tables $frozen output/qa/rag-vectorial/piloto "$work/ensayo" --review-archive
} finally {
    $env:PQRS_CLARO_CORPUS_DIR = $original
}
```

El evaluador comprueba la coincidencia de las firmas y la generación. Cada referencia exige el documento admitido y su pasaje. Los ecos del escrito y las hojas de reparto quedan enmascarados. La mediana y el percentil 95 corresponden a consultas locales con el índice precargado. Medir la precarga inicial, la ampliación, la red y la generación de texto por separado. Las ráfagas son ensayos puntuales, no una prueba sostenida de capacidad.

Los escritos, las anotaciones y las fichas congeladas son insumos locales. La reproducción contrasta el inventario ya guardado, los textos respaldados y los anexos sin consultar la red ni llamar a un modelo generativo. La comparación sobre una misma PQRS y sus matrices retrospectivas no garantiza la cobertura sobre un escrito nuevo.

## Despliegue local

Comparar las referencias ganadas y perdidas, revisar las alertas, confirmar que los índices estén listos y que no haya trabajos en curso. Cambiar solo la ruta del corpus en la configuración local y reiniciar el servicio. Comprobar el estado en `/api/config`. Conservar la copia previa para volver a ella con el mismo procedimiento. Si se requiere reproducir también el comportamiento anterior del buscador, usar su versión de código correspondiente.
