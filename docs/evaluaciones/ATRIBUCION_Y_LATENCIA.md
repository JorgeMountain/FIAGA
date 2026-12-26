# Atribución de afirmaciones y latencia del lector

**26 de diciembre de 2026 · Referencia `da6736a`.** Se mantiene el lector habitual. El formato compacto ahorró 10,54 segundos entre seis evaluaciones, con una cita y un inciso cubierto menos. El cotejo del borrador sí pudo evitar una llamada por serie sin cerrar las tareas pendientes.

## Cómo se comprueba el origen de cada frase

FIAGA vuelve a calcular la atribución al generar, editar, revisar y comprobar la aprobación. La [política de cotejo](../../src/pqrs_claro/claim_grounding.py) distingue tres procedencias.

| Procedencia | Comprobación | Límite |
| --- | --- | --- |
| Hecho o transcripción documental | Pasaje autorizado del punto, fuente, página, líneas, cifras y transcripción. El modelo debe pronunciarse sobre cada afirmación que necesite interpretación. | El contenido de otra línea, otra pregunta o los metadatos de un documento no amplían el respaldo. |
| Alcance del escrito | Referencia nativa del punto cotejada contra el extracto original. Se exige correspondencia íntegra, sin rangos compartidos con otra petición. | Una condición de entrega describe lo solicitado. No acredita la existencia de la autorización, del pago o del contrato. |
| Cautela de FIAGA | Reproducción del texto controlado y de sus condiciones de aplicación. El aviso de confirmación pendiente requiere una brecha de hecho abierta. | La advertencia no resuelve la identidad de las partes, la entrega ni la ejecución. |

El [verificador de procedencia](../../src/pqrs_claro/claim_attribution.py) solo reconoce localmente una condición de copia inequívoca o la transcripción íntegra expresamente atribuida al escrito. Un resumen, una negación, una referencia incompleta o un extracto de OCR no bastan. El comparador contabiliza aparte las transcripciones del escrito. Un párrafo formado solo por la pregunta y su cautela carece de respuesta documental.

Hay un caso documental que se puede reproducir por completo. Si coinciden el encabezado literal, la referencia única de un documento contractual autorizado y las dos advertencias originales, FIAGA comprueba el párrafo íntegro sin pedir al modelo que juzgue la cautela. Una modificación del encabezado, la sustitución de la advertencia por una confirmación o un hecho añadido impiden esa vía. En los demás casos se cotejan los enunciados restantes con sus pasajes. Un dictamen ausente, duplicado o referido a otra línea no sirve. Los requisitos, contradicciones, tareas y controles de aprobación se conservan.

## Cotejo de parciales en dos series conocidas

Se reutilizaron las dos [series de cinco PQRS](EVIDENCIA_ESTABLE.md) con el texto ya redactado, las mismas fuentes y las mismas tareas. Se verificaron las capturas, las referencias del escrito contra las páginas guardadas y la igualdad del borrador con la versión de revisión. En cada serie se repitió el control de tres parciales con el servicio de borradores y el proveedor real. Los tiempos anteriores proceden de las trazas guardadas. Los tiempos nuevos miden `draft.claimreview` y excluyen el trabajo local.

| Medida por serie | Primera, antes | Primera, ahora | Segunda, antes | Segunda, ahora |
| --- | ---: | ---: | ---: | ---: |
| Llamadas al modelo | 3 | 2 | 3 | 2 |
| Tiempo de proveedor (s) | 13,38 | 6,71 | 12,67 | 5,55 |
| Tokens de razonamiento | 1.143 | 408 | 1.104 | 421 |
| Tokens visibles | 547 | 367 | 574 | 304 |
| Enunciados comprobados | 12 | 12 | 12 | 12 |
| Alertas de atribución | 2 | 0 | 3 | 0 |

- **AR1.** Se cotejaron localmente el encabezado y las dos cautelas. Queda por identificar el contrato. No se afirmó que SECOP II hubiera verificado su identidad.
- **H16.** Se cotejaron localmente la condición de copia y la confirmación pendiente. Los otros dos enunciados pasaron al modelo.
- **H11.** Se mantuvo la revisión semántica de los cinco enunciados. Sigue pendiente la continuidad del cargo.
- **AR2 y H20.** Los tres puntos sin texto quedaron fuera de esta repetición del cotejo.

En cada serie se conservaron tres parciales, tres abstenciones y cero respuestas completas. Se revisaron los borradores existentes sin volver a generarlos, aprobarlos ni enviarlos. Los tiempos de espera del usuario y la precisión ante casos nuevos requieren otra medición. El cotejo estructural se repitió tras endurecer los controles de negación y de cita literal, con los mismos cinco enunciados locales y siete remitidos a revisión por serie.

En cada serie se conservaron las cuatro transcripciones dentro de las líneas citadas y los seis puntos siguieron bloqueados para aprobación. Se alteró por separado cada uno de los cuatro párrafos de cada serie en memoria. Se rechazaron los ocho importes ajenos a las líneas, las ocho transcripciones inventadas y las ocho retiradas de ubicación. En las ocho adiciones de un supuesto pago sin cifra, la falta de dictamen semántico impidió darlo por respaldado. Son 32 comprobaciones negativas sobre textos conocidos. El último control mide la exigencia del dictamen y deja pendiente medir la capacidad del modelo de detectar por sí mismo el pago inventado.

## Aislamiento del formato de salida

La [herramienta de ensayo](../../scripts/assessment_lab.py) repitió los seis puntos de las cinco PQRS de la segunda serie. El modelo y el nivel de servicio se mantuvieron constantes. Se comprobó la misma entrada serializada por punto y se alternaron los órdenes AB y BA. Las 12 llamadas terminaron sin reintentos. Se varió únicamente el formato de salida con sus instrucciones asociadas. El lector no pidió esfuerzo bajo en ninguna llamada.

| Medida | A, completo | B, compacto |
| --- | ---: | ---: |
| Evaluación acumulada (s) | 71,75 | 61,20 |
| Tiempo en `responses.parse` (s) | 70,83 | 60,23 |
| Mediana por punto (s) | 10,63 | 11,89 |
| P95 por punto, máximo de seis (s) | 22,22 | 15,15 |
| Tokens de entrada / en caché | 100.990 / 22.755 | 101.416 / 22.968 |
| Tokens de razonamiento | 8.047 | 7.709 |
| Tokens visibles | 5.300 | 3.831 |
| Citas válidas / emitidas | 8/8 | 7/7 |
| Incisos con alguna cobertura | 4/7 | 3/7 |
| Incisos clasificados con respaldo completo | 0/7 | 1/7 |
| Verificaciones de hecho comparables | 0 | 0 |
| Bloqueos del lector | 8 | 9 |

El tiempo acumulado bajó un 14,7 % y el razonamiento un 4,2 %. La mediana subió. En tres puntos se perdió al menos una ubicación exacta de A. En tres se perdió al menos un bloqueo individual, aunque aumentó la suma de bloqueos. La comparación produjo `review_required` y terminó con el código de revisión previsto.

| Punto | Citas A → B | Observación |
| --- | ---: | --- |
| AR1 | 3 → 3 | Cambiaron rangos y estado del inciso. La captura anterior tenía cinco citas. |
| AR2, segundo punto | 1 → 0 | Se perdió la cita y la cobertura del inciso. |
| AR2, primer punto | 0 → 0 | Cambiaron controles y brechas. |
| H11 | 2 → 2 | Se mantuvieron los rangos, con cambios en la relación entre cobertura y citas. |
| H16 | 2 → 2 | Cambiaron rangos, incertidumbres y bloqueos. |
| H20 | 0 → 0 | Cambiaron brechas y bloqueos. |

La lectura habitual también varió frente a la captura congelada de diez citas. Una ejecución por formato no permite atribuir todas las diferencias al esquema. El ensayo tampoco acredita la conservación de verificaciones de hecho porque no hubo ninguna. Ninguno de los seis puntos fue elegible para el perfil adaptativo en las dos series. En la segunda, cuatro quedaron fuera por alcance, uno por requisitos y otro por número de candidatos.

**Decisión.** Mantener los experimentos apagados. Antes de reconsiderar el perfil rápido se necesitan al menos diez puntos reales elegibles con verificaciones observables, cero pérdida de citas por línea o controles y un ahorro neto de 8 a 10 segundos por PQRS. La reducción acumulada de esta prueba aislada no permite estimar ese ahorro.

## Cómo reproducir la comparación

Usar una referencia habitual preparada con `--freeze-assessments` según el [protocolo del piloto](PERFIL_ADAPTATIVO.md). Las capturas y los resultados quedan bajo custodia fuera del repositorio. La primera orden comprueba la referencia y la segunda consume llamadas al proveedor. Una diferencia de calidad exige revisar el resumen privado, incluso si todos los tiempos mejoran.

```powershell
python -m scripts.assessment_lab $referencia --output $carpetaNueva --profiles A B
python -m scripts.assessment_lab $referencia --output $carpetaNueva --profiles A B --live
```

En [la preparación en vivo](../../scripts/live_pqrs.py), A usa los valores predeterminados. B añade `--compact-assessment`, C añade únicamente `--low-assessment` y D usa ambas opciones. El preanálisis tiene su propio interruptor. El manifiesto, las trazas y las claves de reutilización distinguen los perfiles. Los manifiestos previos al cambio conservan la interpretación histórica. La muestra ciega excluye los experimentos.

Para reproducir los controles de atribución y del laboratorio sin expedientes ni llamadas al proveedor, usar las siguientes pruebas desde el entorno de FIAGA.

```powershell
python -m pytest -q tests/test_claim_attribution.py tests/test_claim_grounding.py tests/test_latency_evidence.py
python -m pytest -q tests/test_assessment_lab.py tests/test_compact_assessment.py tests/test_compare_ia_latency.py
```

Para repetir la medición de parciales con capturas autorizadas, validar cada serie con `scripts.assessment_lab.inputs`. Emparejar por expediente y petición los resultados de fuentes, borradores y revisión. Exigir que las referencias del escrito coincidan con las páginas originales y que el texto y las fuentes del borrador sean los de revisión. Repetir únicamente `_GuardedEngine.check_partial` con una copia de las entradas y una traza nueva. Contar las llamadas y sumar los tiempos de `draft.claimreview` una sola vez por expediente. Un expediente sin llamada puede tener cotejos locales. Separar siempre los enunciados cuyo respaldo falta de los que no necesitaron una llamada al modelo.

## Recuperación local y almacenamiento

Se repitió el [banco emparejado de 73 consultas](EVIDENCIA_ESTABLE.md#reproducción) con 51 preguntas reales y 22 controles. Se alternó la primera versión por consulta y se invirtieron los dos procesos en la segunda pasada. Se usaron la misma generación del índice y las mismas consultas, sin llamadas al modelo ni a servicios externos. Se excluyó la precarga. Las huellas de código del banco fueron `cd5f795a0f05` para la referencia y `dc2767f868da` para la rama.

| Pasada | Total base → rama (s) | Mediana base → rama (ms) | P95 base → rama (ms) | Trazas idénticas |
| --- | ---: | ---: | ---: | ---: |
| Primera | 96,91 → 98,47 | 1.153,24 → 1.209,39 | 2.476,15 → 2.719,70 | 73/73 |
| Inversa | 96,82 → 99,62 | 1.162,73 → 1.184,49 | 2.586,32 → 2.481,15 | 73/73 |
| Ambas | 193,73 → 198,09 | 1.157,99 → 1.196,94 | 2.542,19 → 2.500,37 | 146/146 |

Las dos versiones conservaron por pasada 1.704 pasajes, 93/95 referencias entre los cinco primeros resultados, **95/95 entre los diez primeros** y cero enlaces falsos en los controles negativos. El total acumulado aumentó un 2,25 %. La mediana de las diferencias por consulta fue de +29,88 ms. El p95 subió un 9,8 % en la primera pasada y bajó un 4,1 % en la segunda. El p95 conjunto bajó un 1,6 % al calcularlo sobre las 146 observaciones de cada versión. Son dos mediciones de las mismas preguntas. El aumento del tiempo total en ambas pasadas merece seguimiento y estas cifras no garantizan una mejora en producción.

La [auditoría de enlaces](ENLACES_EXISTENTES.md) identificó 146 referencias masivas. El año permitiría acotar algún grupo en 51 de ellas y el rol en 17, conservando los datos sin clasificar. Se mantuvo la recuperación vigente. La [decisión de posponer GraphRAG](../rag/INFORME_GRAPHRAG_FIAGA.md) incluye los criterios para reabrirlo.

La [simulación de consolidación](../bases-de-datos/CONSOLIDACION_RAICES.md) identificó ocho raíces y 48.874 ubicaciones derivadas. No se preparó una copia real ni se activó una generación. La comprobación física completa sigue pendiente.
