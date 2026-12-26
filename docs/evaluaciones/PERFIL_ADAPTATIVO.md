# Perfil adaptativo de FIAGA · fases A a E

**Decisión del 26 de diciembre de 2026. Mantener desactivado el perfil rápido.** En las cinco PQRS conocidas, la media pasó de 44,27 a 47,25 segundos. Ninguna de las seis lecturas de fuentes cumplió las condiciones para usar el esfuerzo bajo. Ambas series conservaron ocho citas literales, con pérdidas de cobertura en dos puntos. En un borrador el pasaje señalado dejó fuera el final de una transcripción. La serie adaptativa incumple las metas de tiempo y la condición de cero pérdidas.

## Comparación en vivo

Se usaron los cinco extractos reales desidentificados del [piloto 7C](corpus/OLA_7C.md), con idénticas huellas, fechas y orden. Se contrastaron con el mismo banco de exclusión, generación de índice, recuperador, nivel de servicio y modelo `gpt-6-luna`. La primera serie partió de `cff42e4` con captura privada para el laboratorio. La segunda corresponde al código de `c5f94db` con las dos opciones adaptativas en bandejas desechables. No se incorporaron soportes de contraste ni se aprobaron o enviaron oficios. Las dos series en vivo se midieron el 25 de diciembre. Se conservaron todas las mediciones, incluidas las más lentas. Son casos conocidos, con una pasada por serie y algunos controles locales de software durante la ejecución. Esta prueba no mide generalización a solicitudes nuevas.

La espera se mide desde la carga hasta el estado de preparación, excluidas la precarga y la intervención humana. Las etapas pueden solaparse, en especial cuando se procesan varios puntos. El percentil 95 por rango superior con cinco casos corresponde al máximo observado.

| Medida en segundos | Habitual | Adaptativo |
| --- | ---: | ---: |
| Total de las cinco PQRS | 221,33 | 236,25 |
| Media por PQRS, meta ≤ 40 | 44,27 | 47,25 |
| Mediana por PQRS | 39,13 | 45,94 |
| Percentil 95 por PQRS | 61,75 | 59,94 |
| Ingreso y clasificación | 71,09 | 69,78 |
| Espera efectiva del preanálisis | 29,64 | 29,00 |
| Recuperación acumulada | 56,26 | 55,57 |
| Cotejo visual de pasajes | 10,20 | 28,69 |
| Evaluación acumulada, meta ≤ 45 | 61,62 | 69,57 |
| Mediana de evaluación por PQRS | 12,63 | 14,86 |
| Percentil 95 de evaluación por PQRS | 16,11 | 21,09 |
| Redacción acumulada | 4,93 | 4,49 |

La media subió un 6,7 % y la evaluación acumulada un 12,9 %. Las seis evaluaciones adaptativas siguieron la vía ordinaria, cuatro por alcance y dos por cantidad de candidatos. No hubo escalamiento ni aciertos de caché de fuentes. El preanálisis intentó esfuerzo bajo una vez en H11 y repitió la lectura habitual. Las otras cuatro lecturas preliminares fueron directamente al perfil normal. Cambiaron los incisos y la evidencia recuperada entre ejecuciones. El cotejo visual añadió 14,20 s en AR2 y 4,09 s en H20. La diferencia global no puede atribuirse al razonamiento rápido.

| Métrica acumulada | Evaluación habitual | Evaluación adaptativa | Preanálisis habitual | Preanálisis adaptativo |
| --- | ---: | ---: | ---: | ---: |
| Llamadas al modelo | 6 | 6 | 5 | 6 |
| Preparación del contexto (s) | 0,088 | 0,162 | 0,000314 | 0,000351 |
| `responses.parse` (s) | 59,80 | 68,07 | 25,84 | 25,09 |
| Validación posterior (s) | 1,433 | 0,877 | 0,000527 | 0,000550 |
| Entrada | 92.991 | 100.285 | 6.479 | 7.696 |
| Entrada en caché | 22.368 | 44.795 | 4.416 | 6.464 |
| Salida | 11.745 | 13.384 | 2.778 | 2.656 |
| Razonamiento | 7.261 | 8.328 | 1.689 | 1.535 |
| Salida visible | 4.484 | 5.056 | 1.089 | 1.121 |

La caché se incluye en la entrada. La salida visible excluye el razonamiento. No hubo reintentos HTTP de estas dos etapas ni reparaciones de citas. La traza de todo el recorrido registró 37/37 y 43/43 solicitudes satisfactorias al proveedor de IA. SECOP II respondió 2/2 en cada serie sin verificar un contrato inequívoco. No se activaron agregaciones Excel, rondas dirigidas 2 o 3 ni turnos con carga de respaldos. El coste monetario queda sin estimar. No se aplicaron tarifas supuestas.

## Calidad por expediente

| Alias | Tiempo habitual → adaptativo (s) | Citas por línea | Resultado del cotejo |
| --- | ---: | ---: | --- |
| AR1 | 61,75 → 59,94 | 4 → 3 | Mismo párrafo. Pasó de dos fragmentos citados a uno y perdió un control documental. El contrato sigue sin identificación suficiente. |
| AR2 | 39,13 → 45,22 | 1 → 0 | Dos puntos sin texto en ambas series. El segundo perdió la cita y un control de aplicabilidad. |
| H11 | 47,63 → 47,25 | 2 → 2 | Dos párrafos iguales. La continuidad del cargo sigue pendiente. Cambió un control adicional. |
| H16 | 38,27 → 45,94 | 1 → 3 | El párrafo omitió la condición para las copias, conservada en pendientes. Una transcripción termina en la línea 5 y su cita en la 4. |
| H20 | 34,56 → 37,91 | 0 → 0 | Se mantuvo la abstención sobre el mensaje y sus anexos. Cambió el tipo de pendiente y desapareció una tarea de entrega. |

- Se mantuvieron seis puntos, seis referencias al escrito y seis incisos comprobados por serie. El texto de los incisos varió. Los incisos con algún respaldo pasaron de cuatro a tres y los marcados como plenamente sustentados de uno a cero. El primero de esos estados en AR1 coexistía con bloqueos.
- Ambas series generaron tres respuestas parciales, tres puntos sin texto y cero respuestas completas. Los seis puntos siguieron bloqueados para aprobación. Los bloqueos abiertos pasaron de nueve a diez. Cambiaron tanto los controles como su distribución. No se registraron contradicciones explícitas.
- Los análisis conservaron 8/8 citas válidas por línea en ambas series. Los cuatro párrafos citaron cinco fragmentos en la primera pasada y cuatro en la segunda. En ambas, las cuatro transcripciones estaban en sus fragmentos. Al restringir el cotejo al pasaje de cobertura citado, la proporción bajó de 4/4 a 3/4. Las citas adicionales de H16 no compensan las pérdidas de AR1 y AR2.
- El comparador emitió `review_required` y no se alcanzaron las metas de tiempo. El ejercicio deja pendientes la validación ciega, una agregación real de Excel y las rondas y turnos no observados. No se ajustaron prompts ni reglas a estos resultados.

## Cuatro variantes sobre las mismas entradas

Se volvieron a evaluar las seis lecturas capturadas. Todos los perfiles recibieron los mismos incisos, textos numerados, permisos y orden de candidatos por lectura. Se cotejaron 51 apariciones de fragmentos contra sus originales. En H16 el puente general infería categoría institucional para un candidato. Se verificó directamente la categoría nacional en su unidad del índice normativo mediante identificador, edición vigente y SHA-256. No se cambió la categoría de entrada ni el corpus.

Se rotó el orden con las secuencias `ABDC`, `BCAD`, `CDBA` y `DACB`, repitiendo las dos primeras. Se verificó que la entrada serializada de la primera llamada de cada perfil fuera idéntica para cada punto. Las instrucciones y el esquema de salida cambian en B y D. Cada tiempo incluye la evaluación y sus posibles reparaciones, sin ingreso, recuperación ni redacción. La referencia original sigue siendo la primera lectura habitual capturada durante la preparación. A es una segunda ejecución habitual que permite observar la variación propia del modelo.

| Perfil | Evaluación acumulada (s) | Mediana por lectura (s) | P95 (s) | Citas literales | Incisos con algún respaldo | Lecturas con cambios de citas vinculadas | Lecturas que pierden algún bloqueo |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Referencia en vivo | 61,62 | — | — | 8/8 | 4/6 | — | — |
| A · habitual | 51,91 | 8,29 | 14,65 | 7/7 | 3/6 | 3/6 | 1/6 |
| B · compacto, esfuerzo habitual | 59,44 | 7,87 | 23,07 | 9/9 | 3/6 | 3/6 | 4/6 |
| C · esquema habitual, esfuerzo bajo | 33,41 | 5,17 | 8,91 | 9/9 | 3/6 | 4/6 | 3/6 |
| D · compacto, esfuerzo bajo | 32,34 | 4,73 | 10,08 | 9/9 | 4/6 | 4/6 | 2/6 |

| Perfil | Llamadas | Proveedor (s) | Entrada | Entrada en caché | Salida | Razonamiento | Visible |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 6 | 51,01 | 92.991 | 92.973 | 9.394 | 5.398 | 3.996 |
| B | 6 | 58,66 | 93.417 | 22.581 | 11.023 | 7.906 | 3.117 |
| C | 6 | 32,49 | 92.991 | 22.368 | 5.846 | 1.498 | 4.348 |
| D | 7 | 30,85 | 114.992 | 30.202 | 5.417 | 1.343 | 4.074 |

C redujo el tiempo un 35,6 % frente a A y D un 37,7 %. Compactar por sí solo aumentó el tiempo un 14,5 %. La entrada en caché varió mucho y D requirió una reparación. Se completaron las 24 evaluaciones en 25 llamadas sin reintentos HTTP. Las cuatro variantes generaron alertas al compararlas por punto con la referencia. En C y D tres lecturas perdieron al menos un vínculo de cobertura previo. Un cambio puede ser otra cita pertinente o una pérdida real y requiere cotejo. No se puede elegir un ganador por literalidad o tiempo total. Las cifras de bloqueos del laboratorio se toman antes de las etapas posteriores de preparación y revisión.

### Control sintético independiente

Para comprobar la vía rápida con una sola fuente se ejecutó además un control en vivo con el calendario ficticio de [las pruebas del verificador](../../tests/test_assessment_guard.py). Se midieron exclusivamente preanálisis y evaluación de una fecha explícita, con una llamada por etapa en la referencia. El preanálisis adaptativo pasó de 5,00 a 1,83 s, conservando los tres estados. La evaluación pasó de 2,20 a 4,08 s porque el verificador rechazó la afirmación rápida y repitió la lectura habitual. En ambos resultados finales el inciso quedó sustentado con una cita válida. Este control demuestra el coste de la repetición y se excluye de las cinco PQRS y las 73 consultas. La aceptación rápida sin repetición se probó con respuestas sintéticas controladas.

## Regresión de búsqueda local

Se repitieron las 51 consultas reales y los 22 controles en dos procesos separados, alternando el orden de las versiones por pareja. `check_parity` aceptó 73/73 trazas idénticas, incluidas la evidencia literal, las posiciones, las marcas de revisión y los vínculos. Se cotejaron 1.704 pasajes por versión. No hubo llamadas a un modelo remoto ni consultas externas durante este banco.

| Medida | Base `cff42e4` | Candidato `c5f94db` |
| --- | ---: | ---: |
| Referencias en los primeros cinco resultados | 93/95 | 93/95 |
| Referencias en los primeros diez resultados | 95/95 | 95/95 |
| Vínculos falsos en los tres controles negativos | 0 | 0 |
| Tiempo total (s) | 84,46 | 85,56 |
| Mediana (ms) | 1.025,42 | 1.018,10 |
| Percentil 95 (ms) | 2.340,25 | 2.410,45 |

El total aumentó 1,11 s (1,3 %). El candidato fue más rápido en 34 consultas. La mediana de las diferencias emparejadas fue de +8,03 ms. Se conserva la recuperación de las referencias en este banco. La prueba no evalúa el texto generado ni garantiza tiempos iguales en producción.

## Qué quedó implementado

- **A. Opciones independientes.** En el [piloto de esquema aislado](ATRIBUCION_Y_LATENCIA.md), `--compact-assessment` cambia solo el formato y `--low-assessment` reduce el esfuerzo de razonamiento. Para reproducir el piloto combinado anterior se usan las dos opciones juntas. El preanálisis se elige aparte. El servicio normal mantiene desactivados los experimentos.
- **B. Repetición en sombra.** La copia de referencia conserva la entrada exacta de cada evaluación y su resultado en una carpeta privada. El laboratorio comprueba las huellas, el expediente, las colecciones, el índice y los originales antes de enviar las mismas entradas al lector. La primera entrada serializada de cada combinación debe ser idéntica. Las reparaciones, si hacen falta, pertenecen al perfil que falló. Cada perfil vuelve a leer la evidencia sin reemplazar el resultado de la bandeja ni generar oficios.
- **C. Decisión por punto.** El piloto exige un inciso y un único pasaje nativo, revisado, vigente y sin dudas de alcance. Admite una copia identificada, un dato o fecha, la transcripción de un artículo y una celda explícita de Excel con hoja, fila y columna. Los cruces de fuentes, cálculos, OCR, vigencia de cargos, aplicación jurídica, pagos, modificaciones, contradicciones o datos insuficientes siguen por la vía habitual.
- **D. Comprobación y repetición.** Python comprueba la identidad y la versión de la fuente, su huella, página y líneas, el fragmento literal, los usos admitidos, los importes y fechas, las obligaciones y sus enlaces y las tareas abiertas. Si la lectura rápida introduce dudas o falla la validación, se descarta entera y el lector convencional recibe el mismo punto y los mismos candidatos. El grafo conserva el cotejo independiente y las rondas 2 y 3 dirigidas por suficiencia. No se relajan los requisitos de aprobación.
- **E. Control de regresiones.** El comparador contrasta la separación y el alcance de las peticiones, las referencias al escrito, los incisos, las citas vinculadas, verificaciones, contradicciones, resultados tabulares, estados de SECOP y bloqueos por punto. Una reformulación también puede exigir revisión. El informe mantiene separadas la calidad, la integridad de la ejecución y las metas de tiempo.

El preanálisis adaptativo solo intenta una lectura de esfuerzo bajo en documentos nativos breves de una página y estructura simple. Conserva el texto y los números de línea, contrasta el remitente con el escrito y exige la lectura habitual si quedan dudas. No modifica la identificación ni la clasificación. El cliente se reutiliza dentro del servicio. La lectura guardada depende del expediente, original, instrucciones, modelo, lector, extractor y comprobaciones. El piloto abre una bandeja nueva por caso, así que no mide el beneficio de reutilizar el cliente entre casos.

La caché de evaluación vive dentro del lector de una preparación. Guarda hasta 32 selecciones rápidas validadas y vuelve a comprobar permisos y a materializar los controles incluso ante un acierto. El modelo, esquema, instrucciones, entrada completa, punto y candidatos forman parte de la clave. El perfil también se distingue en la política de reutilización de lecturas. Las ejecuciones experimentales no se admiten como validación ciega.

## Cómo repetir el ensayo

Se requieren la instalación autorizada, el plan privado de las cinco PQRS, el banco de exclusión, el mismo índice y tres carpetas nuevas fuera del repositorio y los datos. Las ejecuciones en vivo consumen servicios externos. Las capturas privadas contienen texto de los expedientes. Mantenerlas en custodia local y publicar solo las métricas agregadas.

```powershell
$a = Join-Path $privado 'habitual'
$b = Join-Path $privado 'adaptativo'
$lab = Join-Path $privado 'laboratorio'
python -m scripts.live_pqrs --plan $plan --baseline $banco --output $a --live --freeze-assessments
python -m scripts.live_pqrs --plan $plan --baseline $banco --output $b --live --adaptive-assessment --adaptive-preanalysis
python -m scripts.assessment_lab $a --output $lab
python -m scripts.assessment_lab $a --output $lab --live
python -m scripts.compare_ia_latency $a $b --output (Join-Path $privado 'comparacion.json')
```

El laboratorio sin `--live` solo valida las capturas. El laboratorio en vivo y el comparador producen informes separados. Si hay diferencias devuelven un código distinto de cero y conservan el informe para revisión. El banco de 73 consultas se reproduce siguiendo el [protocolo alternado](LATENCIA_IA.md#contraste-alternado).

### Comprobación adicional de los borradores

Se hizo tras detectar una diferencia en H16, sin cambiar prompts, rutas o decisiones del lector. El siguiente control de solo lectura reproduce el contraste en las dos bandejas auditadas. Examina las transcripciones entre comillas angulares de esta muestra, conserva el orden de las partes separadas por `[…]` y normaliza espacios. Comprueba primero el fragmento citado por el párrafo y después exige que una cita de cobertura de ese mismo párrafo contenga todas las partes. Si se reparten entre varias citas, exige revisión. Las tres columnas son transcripciones, coincidencias en fragmento y coincidencias dentro de un pasaje de cobertura. No puntúa las paráfrasis ni sustituye el cotejo de pertinencia.

```powershell
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
@'
import json
import re
import sys
from pathlib import Path


def contains(text, parts):
    rest = " ".join(text.split())
    for part in parts:
        _, found, rest = rest.partition(part)
        if not found:
            return False
    return True


def audit_quotes(root):
    total = fragments = lines = 0
    for path in sorted(root.glob("*/review.json")):
        findings = json.loads((path.parent / "sources.json").read_bytes())["results"]
        sources = {f["request_id"]: f["supports"] for f in findings}
        for point in json.loads(path.read_bytes())["requests"]:
            chunks = {s["chunk_id"]: s["quote"] for s in sources[point["request_id"]]}
            citations = [c for row in point["sufficiency"]["coverage"] for c in row["citations"]]
            for par in point["paragraphs"]:
                ids = set(par["cited_chunk_ids"])
                for literal in re.findall("«([^»]+)»", par["text"]):
                    parts = [" ".join(p.split()) for p in literal.split("[…]") if p.strip()]
                    if not parts:
                        raise ValueError("Transcripción vacía.")
                    total += 1
                    fragments += any(contains(chunks[k], parts) for k in ids)
                    covered = any(c["chunk_id"] in ids and contains(c["quote"], parts)
                                  for c in citations)
                    lines += covered
                    if not covered:
                        print("Revisar el rango de", path.parent.name)
    return total, fragments, lines


for folder in sys.argv[1:]:
    print(Path(folder).name, audit_quotes(Path(folder)))
'@ | python - $a $b
```
