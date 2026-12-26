# Evidencia estable y verificación de afirmaciones

**26 de diciembre de 2026.** El orden del lector es reproducible con los mismos candidatos, incisos y objetivo documental. Los adaptadores antiguos sin incisos conservan el orden de entrada. Los cuatro párrafos de respuesta se repitieron sin cambios entre las dos ejecuciones nuevas. La selección final de evidencia, la separación de incisos y algunos controles variaron. El comparador señala diferencias que exigen revisión. El perfil rápido permanece desactivado.

## Cinco PQRS en vivo

Se repitieron los cinco extractos desidentificados del [piloto 7C](corpus/OLA_7C.md). Se usaron las mismas huellas, fechas, orden, banco de exclusión, índice y modelo `gpt-6-luna`. Se comparó `5eaf463` con dos preparaciones nuevas, iniciadas en `82cae37` y `6cad5dd`. Las dos usaron las mismas instrucciones, ordenamiento y verificación documental. Se aislaron las bandejas y se excluyeron la precarga y el tiempo humano. Hubo pruebas locales de software durante parte de la medición. Es una muestra pequeña de casos conocidos. No se aprobaron ni se enviaron respuestas.

| Indicador | Base | Repetición 1 | Repetición 2 |
| --- | ---: | ---: | ---: |
| Tiempo total (s) | 219,89 | 233,00 | 251,37 |
| Media por PQRS (s) | 43,98 | 46,60 | 50,27 |
| Mediana (s) | 45,80 | 46,91 | 45,98 |
| P95, máximo de cinco (s) | 57,28 | 59,72 | 63,66 |
| Ingreso y clasificación (s) | 68,94 | 61,95 | 68,53 |
| Espera efectiva del preanálisis (s) | 24,56 | 20,53 | 24,70 |
| Recuperación acumulada (s) | 54,36 | 57,40 | 56,05 |
| Cotejo visual (s) | 24,15 | 27,95 | 27,56 |
| Evaluación de fuentes (s) | 59,70 | 55,16 | 66,89 |
| Llamada al modelo en evaluación (s) | 57,88 | 54,28 | 65,00 |
| Redacción y sus controles (s) | 3,47 | 17,46 | 18,33 |
| Entrada de evaluación / en caché | 99688 / 29918 | 94434 / 22755 | 100990 / 45569 |
| Razonamiento / salida visible en evaluación | 6117 / 5110 | 6699 / 4139 | 7249 / 5595 |
| Llamadas HTTP de IA satisfactorias | 42/42 | 48/48 | 46/46 |
| Citas válidas por línea en el análisis | 7/7 | 5/5 | 10/10 |
| Transcripciones dentro del rango del borrador | 4/4 | 4/4 | 4/4 |
| Fragmentos distintos citados por punto, sumados | 5 | 4 | 4 |
| Incisos con algún respaldo / evaluados | 3/6 | 3/6 | 3/7 |
| Incisos plenamente respaldados | 0 | 0 | 1 |
| Puntos parciales / sin texto / completos | 3 / 3 / 0 | 3 / 3 / 0 | 3 / 3 / 0 |
| Puntos bloqueados / bloqueos abiertos | 6 / 10 | 6 / 10 | 6 / 11 |

La espera media desde la carga hasta la preparación aumentó un 6,0 % y un 14,3 % respecto de la base. Las etapas pueden solaparse. La evaluación de fuentes bajó en la primera repetición y subió en la segunda. Ninguna alcanzó los objetivos de 40 s por PQRS y 45 s de evaluación acumulada. Los seis puntos continuaron bloqueados incluso cuando el análisis marcó un inciso de AR1 como respaldado. La última lectura distinguió un inciso adicional en AR2. El cambio de denominador impide interpretar las diferencias de cobertura como una mejora.

### Cuánto añade el cotejo semántico de parciales

| Medida | Repetición 1 | Repetición 2 |
| --- | ---: | ---: |
| Llamadas adicionales finalizadas | 3/3 | 3/3 |
| Tiempo acumulado del proveedor (s) | 13,38 | 12,67 |
| Entrada en tokens | 2.943 | 3.095 |
| Razonamiento / salida visible | 1.143 / 547 | 1.104 / 574 |
| Enunciados con respaldo / cautelas aceptadas / alertas | 5 / 5 / 2 | 5 / 4 / 3 |

El proveedor tardó alrededor de 2,6 s adicionales por PQRS al distribuir el cotejo entre los cinco casos. Hubo otras variaciones en los tiempos de lectura, evaluación y redacción. SECOP II respondió las dos solicitudes HTTP en cada serie y mantuvo la coincidencia ambigua. Ninguna serie produjo un agregado de Excel. La reproducción de totales se comprobó aparte con una matriz de prueba, incluida una huella alterada.

### Revisión de los puntos

| Alias | Tiempo por serie (s) | Citas por serie | Resultado |
| --- | ---: | ---: | --- |
| AR1 | 51,81 / 59,72 / 63,66 | 3 / 2 / 5 | Se conserva el texto. SECOP II sigue sin identificar inequívocamente el contrato. El encabezado acredita su contenido, pero por sí solo no documenta la búsqueda. En la segunda repetición también se objetó una advertencia de que la identidad de las partes seguía sin verificar. Es un posible falso positivo. |
| AR2 | 45,80 / 41,98 / 42,83 | 0 / 0 / 0 | Ambos puntos conservaron el identificador en sus pendientes. Se abstuvo de inferir el resultado o los criterios de decisión. |
| H11 | 35,80 / 46,91 / 45,98 | 2 / 2 / 2 | Se conservaron los dos rangos. La primera repetición los agrupó en un aspecto de cobertura y la segunda los separó. Ambas invirtieron los dos párrafos respecto de la base. Los cinco enunciados pasaron el cotejo en ambas. La continuidad del cargo sigue pendiente. En la última serie dejó de aparecer un control separado de aplicabilidad. |
| H16 | 57,28 / 50,23 / 60,33 | 2 / 1 / 3 | La transcripción incluye la línea 5 en las tres series. La condición de entrega aparece en la solicitud y el modelo la objetó en las dos repeticiones porque la norma citada no la acredita. La excepción adicional de la última serie no se usó para atribuir autorización. |
| H20 | 29,20 / 34,16 / 38,58 | 0 / 0 / 0 | Faltan el mensaje original y sus anexos. Las repeticiones añadieron una tarea de entrega y conservaron la abstención. |

Los cuatro párrafos fueron idénticos y en el mismo orden entre las dos repeticiones, con distintas selecciones de fuentes y controles. Los avisos requieren revisión de atribución. No son por sí solos prueba de falsedad. En particular, separar el alcance de la petición y las actuaciones del sistema de los hechos que acredita el documento ayudaría a evaluar esas alertas en una muestra futura. No se ajustaron las instrucciones ni las reglas a estos resultados.

## Estabilidad e integridad

- Con los candidatos autorizados de las 18 lecturas guardadas se repitió el ordenamiento nuevo 24 veces por lectura, barajando las entradas con semillas de 0 a 23. Las 432 repeticiones devolvieron el mismo orden para cada conjunto y conservaron todos sus candidatos. Esto no exige que dos ejecuciones recuperen los mismos documentos.
- Al comparar las repeticiones en vivo por huella del archivo, página, límites del fragmento y rango interno, coincidieron 1 de 6 rangos distintos en AR1, 2 de 2 en H11 y 1 de 3 en H16. La transcripción empleada en cada párrafo se conservó. Las tres comparaciones emitieron `review_required`.
- Como control de regresión se releyó la incidencia histórica de H16. El comparador distingue las cuatro transcripciones válidas de la antigua serie habitual de las tres válidas en el ensayo adaptativo, donde una transcripción excedía el rango en una línea.
- En copias de los doce párrafos de las tres series se añadió una transcripción ajena. El control local rechazó las doce alteraciones. Al retirar el verificador de IA, los 36 enunciados quedaron sin veredicto positivo. Estas pruebas miden rechazo de alteraciones. La precisión semántica requiere evaluación independiente.

## Recuperación en 73 consultas

Se ejecutaron tres comparaciones emparejadas en procesos independientes sobre el mismo índice, alternando qué versión responde primero a cada consulta. El banco incluye 51 preguntas reales y 22 controles. No hubo llamadas al modelo remoto ni a servicios externos en este banco.

| Medida | Base `5eaf463` | Código final `de64de9` |
| --- | ---: | ---: |
| Consultas con la misma traza | 73/73 | 73/73 |
| Pasajes cotejados | 1.704 | 1.704 |
| Referencias en los primeros cinco resultados | 93/95 | 93/95 |
| Referencias en los primeros diez resultados | 95/95 | 95/95 |
| Vínculos falsos en los tres controles negativos | 0 | 0 |
| Tiempo acumulado (s) | 84,04 | 85,81 |
| Mediana (ms) | 970,98 | 1.047,88 |
| P95 (ms) | 2.355,65 | 2.430,21 |

La comparación final registró +1,77 s en total (+2,1 %), 29 consultas más rápidas y una mediana de diferencias emparejadas de +23,55 ms. En las dos comparaciones anteriores también coincidieron 73/73 trazas. Frente a `45cb91a` los tiempos fueron 84,72 y 84,89 s, con mediana emparejada de −2,15 ms. Frente a `5b6c1f5` fueron 84,26 y 85,04 s, con mediana emparejada de +11,09 ms. La recuperación preservó los pasajes y su orden. Este banco no mide la selección posterior del modelo ni la calidad de la redacción.

### Comprobación posterior de compatibilidad

Después de las dos series en vivo se unificó la comprobación de parciales por lotes y se ajustó la compatibilidad de lecturas antiguas. La primera CI completa detectó cinco fallos en el trato de esas lecturas y de la versión del lector. Pasaron 66 pruebas focalizadas después de la corrección. La versión 21 mantiene visibles las lecturas compatibles ya terminadas. Las búsquedas nuevas vuelven a evaluar las fuentes con la política vigente.

En `5b6c1f5` y en `de64de9` se reprodujeron localmente los dos grupos de seis puntos. Se comprobó la igualdad de las instrucciones, esquema de verificación, enunciados, pasajes y enlaces permitidos respecto de cada versión medida. Las tres llamadas de cada serie se simularon para inspeccionar sus entradas. Es una comprobación de equivalencia de las entradas. Los tiempos y veredictos en vivo corresponden a las ejecuciones iniciales y se conservaron íntegros. Para calcular el tiempo del verificador se sumaron los eventos del proveedor con operación `draft.claimreview` por expediente. Los tiempos del banco proceden de `groups.serie` en las salidas emparejadas.

La CI posterior detectó que la preparación por lotes intentaba abrir un inventario de SECOP II antes de publicarlo en la biblioteca. Se corrigió la reproducción de la consulta para comprobar el inventario temporal del mismo expediente, su categoría, resumen y huella. Las cinco PQRS no ejercitaron ese cruce. En local pasaron 22 pruebas de integración de tablas, anexos y SECOP II y cinco controles de rechazo del inventario provisional.

## Alcance de los controles

1. **Selección de fuentes.** El lector intercala el candidato que mejor identifica cada inciso y conserva los demás para contrastar versiones, excepciones y desacuerdos. Usa encabezados, referencias compuestas, vigencia, calidad de lectura y desempates estables. Elimina del contexto del modelo los puntajes y rangos volátiles de recuperación. Si dos copias con el mismo encabezado tienen huellas distintas, mantiene pendiente la identificación del ejemplar.
2. **Escritura.** Para los expedientes con lectura por líneas, el redactor recibe los pasajes permitidos. El generador de parciales documentales exige que el texto y las condiciones necesarias estén en el rango respaldado. Si faltan, puede abstenerse. El comparador independiente comprueba por separado pertenencia al fragmento y a sus líneas de cobertura.
3. **Verificación.** Cada enunciado recibe un identificador dentro de su párrafo. La validación local comprueba documento, fragmento, página, rango, texto literal, orden de las partes con omisiones y cifras. Se pide al modelo contrastar todas las afirmaciones del enunciado, incluida su atribución, negaciones, vigencia y condiciones. Un veredicto favorable requiere pasajes citados en ese párrafo. Se distinguen cautelas sin hechos nuevos, aportes escritos y fragmentos seleccionados manualmente. En un enunciado compuesto, una sola afirmación sin respaldo basta para pedir revisión.
4. **Revisión y aprobación.** Se vuelven a comprobar las referencias después de una edición. Cambiar los rangos altera la huella de revisión. Si faltan veredictos, se duplican, citan otro párrafo o contradicen lo escrito, la comprobación queda pendiente. El cotejo del borrador ordinario se integra en la llamada de comprobación existente. Los parciales con pasajes válidos requieren una llamada adicional por punto. Un fallo del cotejo nunca equivale a aprobación.
5. **SECOP II y Excel.** Los parciales externos usan el mismo control en la bandeja y en la preparación por lotes. Para una matriz se reproduce la consulta y se cotejan el informe y el resumen con sus huellas antes de presentar el parcial. Un agregado no se acredita con la fila de ejemplo. Si falta una ubicación pertinente para la prosa, queda para revisión.

El control literal admite normalización de espacios y omisiones señaladas en el mismo pasaje. La comprobación semántica depende del modelo y puede objetar datos procedimentales o de la propia petición que la fuente externa no menciona. Una cautela reconocida no cuenta como un hecho probado. Los lectores heredados sin diagnóstico, comprobaciones de incisos ni localizaciones conservan compatibilidad. Para obtener el cotejo por línea en expedientes antiguos se requiere una preparación vigente. No se han reescrito oficios aprobados.

## Pruebas del código final

La [verificación del código de este PR en GitHub](https://github.com/JorgeMountain/FIAGA/actions/runs/51904901124) completó 5.053 pruebas de Python en cuatro grupos (1.037, 1.168, 1.466 y 1.382), 332 de JavaScript y 17 recorridos de Chrome. También pasaron el arranque y Ruff. La evaluación de calidad por PQRS se presenta por separado porque estas pruebas de software no miden la precisión del modelo.

## Reproducción

Se necesitan el corpus autorizado, el plan privado de las cinco PQRS, el banco de exclusión y carpetas de salida nuevas por serie. El piloto en vivo consume servicios externos. Las entradas y respuestas completas quedan en custodia local. En las instalaciones de las revisiones que se comparan, con el mismo entorno habitual y sin opciones rápidas, ejecutar una vez por serie y comparar desde la revisión nueva.

```powershell
python -m scripts.live_pqrs --plan $plan --baseline $banco --output $serie --live --freeze-assessments
python -m scripts.compare_ia_latency $base $serie --output $informe
```

El código de salida 1 acompañado del informe con `review_required` indica diferencias que requieren lectura. Para el banco, iniciar las dos primeras órdenes en terminales distintas con la misma carpeta de sincronización vacía. Ejecutar la tercera cuando ambas terminen.

```powershell
python -m scripts.wave5_eval --sample $banco --corpus $corpus --trace --side a --pair-dir $sync --output $antes
python -m scripts.wave5_eval --sample $banco --corpus $corpus --trace --side b --pair-dir $sync --output $despues
python -m scripts.wave5_eval --compare $antes $despues --parity --output $paridad
```

Las pruebas reproducibles sin expedientes incluyen `test_evidence_selection.py`, `test_evidence_partial_passages.py`, `test_claim_grounding.py`, `test_latency_evidence.py`, `test_secop_partial_workflows.py` y `test_tabular_answers.py`. El [perfil adaptativo](PERFIL_ADAPTATIVO.md) sigue desactivado. Sigue pendiente la [evaluación ciega](MUESTRA_CIEGA.md) con radicados inéditos.
