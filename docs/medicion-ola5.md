# Medición de recuperación de la Ola 5

Este ensayo pregunta si FIAGA encuentra antes o después los pasajes conocidos y cuánto tarda en presentarlos. La unidad de análisis es la pregunta de una PQRS. Las referencias son parciales. Por ejemplo, ubicar una celda del valor pagado ayuda a localizar una matriz, pero el total de todos los pagos requiere revisar las filas aplicables y los soportes.

## Muestra congelada

| Conjunto | Preguntas | Referencias | Procedencia |
|---|---:|---:|---|
| Histórico | 7 | 7 | Cuatro escritos relacionados, con artículos contrastados |
| Contractual original | 30 | 38 | Un escrito con tres matrices institucionales |
| Contractual adicional | 14 | 24 | Otros numerales del mismo escrito, con campos presentes en hoja y versión determinadas |
| Controles positivos | 19 | 26 | Preguntas construidas sobre artículos, actas, oficios, expedientes y pedidos con pasajes literales |
| Controles negativos | 3 | 0 | Dos pedidos y un ID SECOP ausentes del catálogo base y de los índices locales examinados |

Las 51 preguntas reales corresponden a cinco escritos. De ellas, 44 proceden de un solo escrito y sus matrices son retrospectivas. Las nuevas preguntas amplían la variedad temática, sin aportar radicados independientes. El conjunto se usó durante el desarrollo y carece de una reserva ciega. Los 22 controles técnicos se publican por separado de las PQRS. Se eligieron por reglas deterministas sobre originales conocidos antes de consultar el buscador. En varios casos puede haber otras respuestas pertinentes, por lo que la métrica evalúa la recuperación de referencias fijadas y no estima la precisión general del sistema.

## Cómo se verifica cada resultado

- La búsqueda usa el planificador local, el índice híbrido, el mismo ámbito de 14 colecciones, un máximo de 24 citas y el corte de la petición. El identificador del original excluye la propia petición. Las referencias de evaluación permanecen fuera de la consulta. No se contacta a SECOP II ni a modelos remotos.
- Se comprueban el permiso, la actividad del alias, el estado, la ausencia de expedientes privados y la versión del documento. Cada cita se coteja con la página y las líneas exactas, o con el libro, la hoja, la fila y las celdas almacenadas. Una inconsistencia detiene el ensayo.
- Los repartos de responsabilidades y los pasajes que repiten los primeros 90 caracteres alfanuméricos de un enunciado se descartan sin adelantar el resto de las posiciones. El ensayo conserva también la puntuación de la rúbrica previa para detectar diferencias de criterio.
- En documentos se exige la fuente aprobada y un fragmento literal. Al admitir varias ediciones se verifica la combinación de documento, huella y página. En matrices también se exige que la celda de la columna exacta esté poblada. Una marca pedida como «SI» debe ser el valor de la celda. Un prefijo de «SIN DATOS» no sirve.
- Los negativos se revisan en ambos cortes. Se cuentan las listas vacías y las atribuciones exactas o enlazadas a códigos ausentes. La mera aparición de pasajes cercanos no acredita el pedido. Esto no evalúa la abstención del redactor.
- Se cuenta cada requisito una sola vez en los primeros 1, 5, 10 y 24 resultados. «Completa» significa que se localizaron todas las referencias anotadas para esa pregunta. La posición recíproca media (MRR) asigna a cada pregunta positiva el inverso de la primera posición correcta, o cero si no hay acierto. También se registra la media por requisito.
- La comparación registra las entradas y salidas por referencia en cada umbral, aun cuando se compensen en el total. Se guardan los cambios de rango y las huellas de los listados y las citas. Un cambio de huella sin pérdida de un objetivo puede reflejar otro pasaje válido.

## Ejecución

Usar Python con las dependencias del proyecto y el modelo local ya instalado. En Windows, fijar las mismas variables de entorno y la misma prioridad en los dos procesos. Los archivos de la muestra contienen textos y referencias privadas y se conservan fuera de Git y de ambos corpus. Cada ejecución usa una ruta nueva.

```powershell
$env:HF_HUB_OFFLINE = "1"
$env:PQRS_CLARO_DATA_DIR = (Resolve-Path .\data).Path
$env:OMP_NUM_THREADS = "1"
$env:MKL_NUM_THREADS = "1"
$env:OPENBLAS_NUM_THREADS = "1"

python -m scripts.wave5_eval_sample --corpus $anterior --pilot $piloto --output "$trabajo/muestra.json"
python -m scripts.wave5_eval --corpus $anterior --sample "$trabajo/muestra.json" --output "$trabajo/exploracion.json"
```

La medición emparejada necesita dos procesos independientes. Iniciar los dos en la misma ventana de medición y esperar a ambos antes de comparar. Ajustar las rutas e indicar el intérprete de cada versión si se han congelado árboles de código diferentes.

```powershell
$comun = @("-u", "-m", "scripts.wave5_eval", "--sample", "$trabajo/muestra.json",
           "--pair-dir", "$trabajo/sincronizacion")
$a = Start-Process -WindowStyle Hidden -PassThru -FilePath $python -ArgumentList (
    $comun + @("--side", "a", "--corpus", $anterior, "--output", "$trabajo/a.json"))
$b = Start-Process -WindowStyle Hidden -PassThru -FilePath $python -ArgumentList (
    $comun + @("--side", "b", "--corpus", $nuevo, "--output", "$trabajo/b.json"))
Wait-Process -Id $a.Id, $b.Id
python -m scripts.wave5_eval --compare "$trabajo/a.json" "$trabajo/b.json" --output "$trabajo/comparacion.json"
python -m scripts.wave5_dashboard "$trabajo/a.json" "$trabajo/b.json" "$trabajo/Resultados.html"
```

El orden de cada pareja alterna entre A-B y B-A. Solo se mide una búsqueda a la vez. El cronómetro incluye la recuperación de la sesión y excluye la apertura inicial, la precarga, las esperas de sincronización y la verificación externa. El tiempo de precarga se registra aparte. La mediana y el p95 se calculan sobre las preguntas en serie. El p95 usa el rango superior, por lo que con menos de 20 preguntas es el máximo observado. No equivale al tiempo total de preparación de una respuesta en producción.

Si se ajusta el rendimiento después del ensayo emparejado, repetir la búsqueda con el mismo índice, la misma muestra y el código definitivo. Para incluir esa repetición en la vista, usar una ruta nueva y añadir `--verify "$trabajo/final.json"` al comando de `scripts.wave5_dashboard`. La opción exige que coincidan el orden, las ubicaciones, las huellas de las citas y los requisitos recuperados. La columna adicional conserva el tiempo individual separado del cambio emparejado. Si la verificación falla, revisar las diferencias y realizar una nueva comparación.

Los controles se actualizan solo al abrir un protocolo distinto. Repetir con las referencias originales permite detectar regresiones por cambios de versión o pérdida de documentos. Cuando un ID negativo deja de estar ausente, la comparación se interrumpe para revisar ese caso.
