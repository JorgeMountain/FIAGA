# Medición del RAG de FIAGA

El evaluador reproduce la búsqueda local de cada petición con `UnifiedSearchSession`. Conserva los pasajes locales autorizados, las colecciones seleccionadas, los títulos de búsqueda validados y la exclusión del original. No llama a OpenAI ni a SECOP II y tampoco redacta oficios. Puede sumar las observaciones de una prueba controlada del flujo completo.

## Reproducir la prueba de ingeniería

En PowerShell, desde la raíz de FIAGA y con el entorno del proyecto instalado, ejecute estos comandos. El generador requiere una carpeta nueva para evitar que se mezcle una muestra con otra.

```powershell
$env:HF_HUB_OFFLINE = '1'
$qa = Join-Path $PWD 'output/qa/rag-prueba'
.\scripts\dev-python.ps1 -PythonArgs @('scripts/make_retrieval_fixture.py', $qa)
$manifest = Join-Path $qa 'manifest.json'
$script = 'scripts/check_retrieval_benchmark.py'
$base = Join-Path $qa 'base.json'
.\scripts\dev-python.ps1 -PythonArgs @(
  $script, '--manifest', $manifest, '--variant', 'base', '--repeat', '5', '--output', $base
)
foreach ($variant in 'synonyms','caps','related','all') {
    .\scripts\dev-python.ps1 -PythonArgs @(
      $script, '--manifest', $manifest, '--variant', $variant, '--repeat', '5',
      '--baseline', $base, '--output', (Join-Path $qa "$variant.json")
    )
}
```

La muestra contiene 15 PQRS ficticias y 21 referencias de prueba. Los documentos, las normas simuladas y los nombres de proveedores son ejemplos de ingeniería. Dos peticiones sin respaldo quedan fuera del denominador de cobertura. Este conjunto pequeño sirve para reproducir regresiones y puede alcanzar muy pronto el máximo de cobertura. Las cifras no estiman la precisión en producción.

| Variante | Qué se mide |
|---|---|
| `base` | Buscador instalado con sinónimos, cupos adaptativos y expansión contractual desactivados. |
| `synonyms` | Solo sinónimos. |
| `caps` | Solo cupos adaptativos. |
| `related` | Solo selección de documentos contractuales relacionados. |
| `all` | Combinación de las tres opciones sin vectores del corpus. Es la referencia predeterminada del evaluador. |
| `hybrid` | Las mismas opciones con búsqueda vectorial local. Requiere el índice vigente. |

Para reproducir una versión histórica exacta, use sus fuentes y el evaluador actual sobre el **mismo directorio de corpus**. Esta variante de PowerShell permite medir la revisión `6c27a95` sin cambiar la rama ni editar la instalación. Ejecute el comando antes de las comparaciones y use su salida como `--baseline`. En la versión anterior solo se admite `--variant base`.

```powershell
$old = Join-Path $qa 'codigo-inicial'
git archive --format=zip --output="$old.zip" 6c27a95 src/pqrs_claro
Expand-Archive -LiteralPath "$old.zip" -DestinationPath $old
$python = (uv python find --system 3.12)
$previousPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = "$PWD\.runtime\Lib\site-packages;$old\src"
    & $python $script --manifest $manifest --variant base --repeat 5 --output "$qa\6c27a95.json"
} finally {
    $env:PYTHONPATH = $previousPath
}
```

## Comparar la búsqueda con y sin vectores

Prepare el [índice vectorial](../rag/BUSQUEDA_VECTORIAL.md) sobre el mismo corpus del manifiesto. Para una muestra ya preparada, ajuste `$qa` a su carpeta y use nombres de salida nuevos si desea conservar una medición anterior.

```powershell
$script = 'scripts/check_retrieval_benchmark.py'
$manifest = Join-Path $qa 'manifest.json'
$base = Join-Path $qa 'all.json'
.\scripts\dev-python.ps1 -PythonArgs @(
  $script, '--manifest', $manifest, '--variant', 'all', '--output', $base
)
.\scripts\dev-python.ps1 -PythonArgs @(
  $script, '--manifest', $manifest, '--variant', 'hybrid', '--baseline', $base,
  '--output', (Join-Path $qa 'hybrid.json')
)
```

En lote, `hybrid` se interrumpe si el índice no está disponible, cambia durante la prueba o se activa el respaldo de texto. La validación previa de pesos e índice se registra en `vector_preload_ms` y queda fuera de los tiempos por petición. El campo `rows[].vector` documenta el trabajo por petición. `scored` cuenta unidades autorizadas, `verified_hits` las candidatas verificadas y `added` los pasajes nuevos en la fusión interna. La cobertura se calcula exclusivamente contra las referencias independientes en los resultados finales.

Los generadores `scripts/prepare_real_retrieval_pilot.py` y `scripts/prepare_historical_retrieval.py` reproducen las muestras de desarrollo locales en carpetas nuevas. El primero verifica tres matrices y el original del escrito de noviembre. El segundo exige el inventario privado revisado mediante su huella y comprueba pasajes normativos. Cada generador conserva los radicados agrupados. Treinta puntos del mismo escrito cuentan como un solo caso. El conjunto histórico y el tabular miden tareas diferentes y deben presentarse por separado.

## Preparar el piloto real

Trabaje en una copia fuera de los expedientes operativos, en un directorio ignorado por Git. Separe los proyectos y contratos antes de ajustar el buscador. Identifique cada expediente con un seudónimo y use el mismo identificador en los pasajes locales y en el expediente copiado. Conserve las huellas de las fuentes y el mismo orden de entradas para todas las variantes. No convierta las respuestas previas del sistema en la referencia esperada.

| Grupo | Criterio de selección | Primera medición | Desarrollo total | Reserva |
|---|---|---:|---:|---:|
| `exact` | Contrato identificado por código | 3 | 4 | 2 |
| `ambiguous` | Referencia parcial o varios contratos plausibles | 3 | 4 | 2 |
| `norms` | Norma con varios artículos | 3 | 4 | 2 |
| `paraphrase_table` | Paráfrasis o datos en hojas de cálculo | 3 | 4 | 2 |
| `insufficient_local` | Respaldo insuficiente o consulta exclusivamente local | 3 | 4 | 2 |
| **Total** | | **15** | **20** | **10** |

El manifiesto se prepara con las rutas relativas al archivo. Declare listas vacías cuando no exista proyecto o contrato. La comprobación rechaza un identificador compartido entre desarrollo y reserva. El responsable de la muestra debe unificar alias de proyecto y de contrato antes de crear las listas.

```json
{
  "dataset": "piloto-v1",
  "corpus_dir": "corpus",
  "cases": [
    {
      "id": "D01", "split": "development", "group": "exact",
      "project_ids": ["PROY-01"], "contract_ids": ["CON-01"],
      "case": "D01.json", "scope": "scope.json", "chunks": "D01-chunks.json",
      "reference": "D01-reference.json"
    }
  ]
}
```

- `case` incluye `id`, el SHA-256 del original cuando exista y `identification.requests` con las peticiones confirmadas, sus títulos, descripciones y referencias originales.
- `scope` es una lista JSON de identificadores de colecciones autorizadas. `chunks` es una lista opcional de pasajes locales. Cada pasaje debe tener los campos de `source_library.make_chunks` y su ámbito original.
- `reference` contiene la fecha de corte, evidencias independientes y etiquetas de SECOP II por petición. Incluya una comprobación por evidencia indispensable y un identificador único dentro de la petición. Varias copias equivalentes de un mismo texto van juntas en `accepted_source_ids`. Se puede exigir además `page`, `chunk_id` o `sha256` si aplica por igual a todas las copias aceptadas.
- `insufficient` contiene las peticiones con evidencia incompleta. Una petición sin pasajes esperados exige esta etiqueta. Una petición parcialmente respaldada puede declarar tanto comprobaciones como insuficiencia.
- `distractors` identifica documentos confundibles. Recuperar uno no demuestra que el borrador lo haya citado incorrectamente.

```json
{
  "cutoff": "2026-06-30",
  "secop_required": {"P1": true, "P2": false},
  "checks": [
    {"request_id": "P1", "requirement_id": "R1", "quote": "30 de junio de 2026",
     "accepted_source_ids": ["doc_ejemplo_a", "doc_ejemplo_b"]}
  ],
  "insufficient": ["P2"],
  "distractors": {"P1": ["doc_otro_contrato"]}
}
```

Durante el desarrollo solo se abren los archivos de los casos de `development`. Para la prueba final use `--split reserved --frozen ruta/al-resultado-de-desarrollo.json`. El evaluador coteja la variante, los módulos Python de FIAGA, el manifiesto y la huella del corpus antes de abrir la reserva. Deben coincidir la ruta y los metadatos del corpus. Archive por separado el modelo, los permisos y las respuestas externas simuladas. La huella rápida del corpus no sustituye la conservación de una copia inmutable.

Para medir la diferencia en reserva, ejecute la versión inicial con su propio resultado de desarrollo congelado y la candidata con el suyo. Pase como `--baseline` la salida de **reserva** de la versión inicial. El comparador rechaza cambios de muestra, entradas, corte, permisos o corpus. El código de salida 1 indica pérdidas de pasajes a 24. El código 0 solo acredita que el comparador no detectó esas pérdidas.

## Leer el resultado

- El informe por lotes exporta identificadores, rangos y métricas por grupo. Evite incluir datos personales en los identificadores. Los rangos empiezan en 1 y el valor 0 identifica una ausencia. El cotejo exige el ID aceptado y el pasaje literal tras normalizar Unicode, espacios y mayúsculas.
- `recall_at_5` y `recall_at_24` dividen evidencias encontradas entre evidencias esperadas. `fully_retrieved` requiere todos los pasajes esperados de una petición. Una tasa sin denominador se informa como `null`. Los casos sin evidencia anotada no reciben un acierto automático.
- `retrieval` mide solo la llamada local a `retrieve`. El p95 es la observación en la posición superior de 0,95 × N. `retrieval_by_need` segmenta según la necesidad anotada de SECOP II. El parámetro `--repeat` aumenta las muestras temporales y detecta cambios de orden entre repeticiones, sin multiplicar el número de evidencias.
- `comparison` identifica mejoras y retrocesos por petición y requisito a 5 y 24. Exija que se conserven los aciertos por código exacto. Compare varias corridas alternadas en el mismo equipo antes de atribuir diferencias de tiempo al código.

## Observaciones del flujo completo

Añada `--observations archivo.json` con las trazas controladas y la revisión humana. Use la clave `secop_lookups` del hallazgo y deje una lista vacía si se midió el flujo y no se detectó la necesidad. Omitir la clave indica que falta la medición. Comparta `operation_id` solo para registros de la misma operación. Las peticiones se cuentan por separado y los intentos de red se cuentan una vez por operación. Los campos `network_calls` y `llm_calls` del nivel superior corresponden exclusivamente al evaluador local.

```json
{
  "D01": {
    "P1": {
      "first_local_ms": 203, "draft_ms": 4300,
      "secop_lookups": [
        {"operation_id": "op-01", "attempted": true, "attempts": 1,
         "status": "verified", "duration_ms": 820}
      ],
      "secop_useful": true,
      "second_search": {"status": "completed", "added_candidates": 3, "added_supports": 1},
      "round_review": {"gained_requirements": 1, "lost_evidence": 0, "extra_model_calls": 1},
      "review": {
        "requirements": 2, "resolved": 1, "citations": 2, "verified_citations": 2,
        "wrong_contracts": 0, "invented_citations": 0,
        "unsupported_contradictions": 0, "avoidable_pending": 0
      }
    },
    "P2": {"first_local_ms": 188, "secop_lookups": []}
  }
}
```

La revisión independiente contrasta cada afirmación con el contrato, la fecha de corte y la página o fila del original. Una coincidencia de ID en SECOP II permite identificar el contrato. Solo marque `secop_useful` si la constancia aporta evidencia sobre algún requisito. La métrica `unnecessary` cuenta las activaciones innecesarias y `unnecessary_attempted` las que llegaron a intentar la consulta. Registre los tiempos desde la misma preparación hasta el primer resultado local y el primer borrador. Omita tiempos que no pudieron medirse.

Antes de ampliar el piloto, compruebe la cobertura de observaciones y la distribución por grupo. Exija detección e intento para todas las necesidades obligatorias, cero llamadas innecesarias, cero contratos mal atribuidos, citas inventadas, contradicciones materiales sin respaldo y pérdidas de evidencia en segunda ronda. El p95 al primer resultado local sin SECOP II debe crecer como máximo un 5 %. El campo `no_secop_local_p95_change` expresa la variación como fracción y solo se calcula cuando hay tiempos completos en ambas versiones. Sin anotaciones reales y trazas completas estos criterios quedan pendientes.

## Interfaz anterior

El modo individual conserva la salida detallada con textos y candidatos. Mantenga esos archivos fuera de Git. Sin `--corpus-dir`, usa `SearchSession` con los pasajes locales y admite la caché semántica explícita mediante `--semantic-cache`. Con `--corpus-dir`, usa `UnifiedSearchSession` y combina el corpus con los pasajes autorizados. Las referencias antiguas con `passage_hits`, `relation` y `citation_index` conservan el control de pérdidas.

Este ejemplo reproduce una sola petición del conjunto ficticio. Para evaluar únicamente los pasajes locales sustituya `--corpus-dir` y su ruta por `--chunks` y la ruta de su lista de pasajes.

```powershell
.\scripts\dev-python.ps1 -PythonArgs @(
    'scripts/check_retrieval_benchmark.py', '--case', "$qa\S01.json",
    '--corpus-dir', "$qa\corpus", '--scope', "$qa\scope.json",
    '--reference', "$qa\S01-reference.json", '--output', "$qa\S01-result.json"
)
```
