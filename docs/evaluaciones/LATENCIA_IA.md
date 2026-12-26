# Latencia del evaluador y del preanálisis en FIAGA

**Decisión del 25 de diciembre de 2026.** Mantener el perfil habitual. El ensayo compacto cumplió ambas metas de tiempo, pero perdió dos citas y una verificación de hecho en el punto contractual. La suma de bloqueos oculta cambios entre asuntos. Se conserva el ensayo para diagnóstico en bandejas aisladas y se excluye de la [muestra ciega](MUESTRA_CIEGA.md).

## Qué se comparó

Se repitieron los cinco extractos desidentificados de [7C y la Ola 8](corpus/OLA_8.md) en el mismo orden, con las mismas huellas, fechas, banco de exclusión, modelo `gpt-6-luna`, recuperador y generación vectorial custodiada. La rama parte de `f1774cc` e incluye la documentación y CI de `6902a2a`. La serie A incorporó las trazas y conservó las instrucciones, el esquema y el esfuerzo del cierre. La serie B activó dos opciones de piloto.

- En este piloto histórico, `--compact-assessment` también pedía esfuerzo bajo en la evaluación. Tras el [desacople de las opciones](ATRIBUCION_Y_LATENCIA.md), se requieren `--compact-assessment --low-assessment` para reproducir esa combinación. El modelo conserva por inciso estado, índices de cobertura, brechas e incertidumbres. Justifica las decisiones en las entradas enlazadas. FIAGA vuelve a construir el campo de explicación a partir de ellas y valida el contrato completo. Conserva los rangos literales por línea, controles de aplicabilidad, hipótesis, contradicciones y la oportunidad de reparar una cita. El tope sigue en 11.000 tokens.
- `--low-preanalysis` pide esfuerzo bajo solo al lector inicial. Conserva las páginas, las líneas, el esquema, los tres controles y el límite de 4.000 tokens. Las instrucciones de identificación y clasificación no cambiaron.

Las dos pasadas fueron consecutivas, cada una en un proceso nuevo, con una bandeja nueva por caso, sin añadir soportes, aprobar ni enviar. Los ajustes no se cargan desde el entorno. Los resultados experimentales tienen una política de lectura distinta para impedir la reutilización de evaluaciones entre perfiles. No hubo cambios en el corpus ni en las reglas de recuperación. Las pruebas focalizadas coincidieron en parte con ambas series. Los tiempos de cinco casos conocidos no permiten estimar el rendimiento de otras PQRS.

## Medición antes y después

Los tiempos están en segundos. El tiempo por PQRS abarca desde el inicio de la carga hasta el estado de preparación, sin precarga, revisión posterior ni trabajo humano. La evaluación acumula las llamadas completas al evaluador y puede incluir puntos en paralelo. No se deben sumar etapas anidadas ni interpretar su reducción como segundos ahorrados directamente al usuario.

| Magnitud | [Cierre anterior](CIERRE_ESTABILIZACION.md) | A habitual | B experimental |
| --- | ---: | ---: | ---: |
| Total de cinco PQRS | 227,84 | 257,83 | 185,58 |
| Media por PQRS, meta ≤ 40 | 45,57 | 51,57 | **37,12** |
| Ingreso y clasificación | 64,42 | 67,02 | 56,27 |
| Espera efectiva del preanálisis | ≈27,34¹ | 25,47 | 14,92 |
| Espera sobre el ingreso | ≈42,4 % | 38,0 % | 26,5 % |
| RAG acumulado | 58,15 | 80,94 | 57,91 |
| Cotejo visual de pasajes | 25,02 | 15,74 | 29,20 |
| Evaluación acumulada, meta ≤ 45 | 61,71 | 75,56 | **23,02** |
| Llamadas al evaluador | 6 | 7 | 6 |
| Media por evaluación | 10,29 | 10,79 | 3,84 |
| Redacción | 4,04 | 4,40 | 3,73 |

¹ En el cierre solo se puede aproximar por la diferencia de hitos. Ahora `latency.json` mide directamente desde antes de `POST /preanalysis/check` hasta recibir el resultado de `GET /preanalysis`, incluidos la cola, el sondeo y el transporte local. En este recorrido secuencial la identificación espera ese resultado. No mide tiempo de reacción de una persona ni de un navegador.

| Desglose acumulado | Evaluación A | Evaluación B | Preanálisis A | Preanálisis B |
| --- | ---: | ---: | ---: | ---: |
| Preparación de contexto y serialización (s) | 0,141 | 0,143 | 0,000265 | 0,000286 |
| `responses.parse` (s) | 73,609 | 21,813 | 22,473 | 11,455 |
| Validación local posterior (s) | 1,530 | 0,794 | 0,000442 | 0,000403 |
| Lectura y control del archivo (s) | — | — | 0,240 | 0,209 |
| Cotejo del preanálisis contra el original (s) | — | — | 0,039 | 0,035 |
| Tokens de entrada | 123.613 | 104.080 | 6.479 | 6.479 |
| Entrada en caché | 22.263 | 7.562 | 4.416 | 4.416 |
| Salida total | 14.841 | 3.334 | 2.338 | 1.054 |
| De ellos, razonamiento | 8.994 | 808 | 1.420 | 180 |
| Salida visible | 5.847 | 2.526 | 918 | 874 |

La caché forma parte de la entrada. La salida visible es el total de salida menos el razonamiento declarado para estas llamadas estructuradas sin herramientas. Si falta el desglose, la métrica queda indeterminada. La duración de `responses.parse` incluye red, espera y procesamiento del SDK. Los tiempos locales no incluyen todo el coste de crear el cliente, persistir métricas, iniciar el trabajador y recuperar el resultado. No se registraron reintentos HTTP del evaluador o el preanálisis.

**Límites de atribución.** La evaluación acumulada bajó el 69,5 % y la media por PQRS el 28,0 %. En A hubo una ronda 2 en H11 con ocho candidatos nuevos, sin soportes añadidos. B no repitió esa ronda. En A hubo una solicitud HTTP de IA sin respuesta tras 25,18 s dentro del recorrido de H20. Se conservaron los cinco casos en el cálculo. Sin H20, como comprobación de sensibilidad, las medias serían 49,00 y 38,35 s. Las respuestas HTTP satisfactorias de IA fueron 41/42 y 42/42. SECOP II respondió 2/2 en ambas. No hubo agregaciones de Excel ni turnos de prueba. Esta comparación conjunta no aísla el efecto de cada opción.

## Citas, cobertura y bloqueos

| Caso | PQRS A → B (s) | Evaluación A → B (s) | Citas por línea A → B | Observación |
| --- | ---: | ---: | ---: | --- |
| AR1 | 56,75 → 41,05 | 23,70 → 5,45 | 4 → 2 | Dejó de figurar una confirmación de hecho. Persistió la búsqueda incompleta. |
| AR2 | 37,23 → 43,78 | 14,28 → 5,39 | 0 → 0 | Se separaron dos puntos en ambos recorridos, con tres incisos en A y dos en B. Cambió la clasificación del primero. El cotejo visual pasó de 7,34 a 15,96 s. |
| H11 | 57,77 → 36,41 | 20,17 → 4,28 | 2 → 3 | Cambió la clasificación. Se mantuvo la verificación del cargo. En B falló el vínculo del inciso con su brecha. |
| H16 | 44,25 → 32,17 | 12,39 → 5,12 | 1 → 1 | El remitente pasó de atención a sin verificar y la integridad de atención a conforme. Se añadió un bloqueo de identidad de fuente y cambió la revisión inicial. |
| H20 | 61,83 → 32,17 | 5,03 → 2,79 | 0 → 0 | Persistió la abstención. La causa del bloqueo pasó de búsqueda incompleta a búsqueda documental. |

- En ambas series se mantuvieron seis puntos y sus referencias al escrito. Tres puntos tuvieron texto parcial, tres quedaron sin texto y ninguno cumplió todos los requisitos. Cuatro párrafos citaron cuatro fragmentos en cada pasada. Todos los puntos permanecieron bloqueados para aprobación, con siete bloqueos abiertos en cada serie. En el cierre hubo once.
- El cotejo verificó **7/7 y 6/6 citas literales** contra las líneas de los soportes y su origen. En cada serie, tres incisos tenían respaldo parcial y cero figuraban como totalmente sustentados. Los registros contenían 7/7 y 6/6 comprobaciones de inciso. En B una comprobación tenía un enlace inválido. Estos conteos describen lo que FIAGA identificó. No acreditan que leyera todos los incisos exigibles.
- El control por punto impide compensar la pérdida de AR1 con otra cita en H11 o con un bloqueo distinto en H16. La referencia habitual también difirió del cierre previo. El proveedor y la selección de candidatos varían y los datos no permiten atribuir cada diferencia al esfuerzo de razonamiento. No se habilita ninguna de las dos opciones en el servicio.

### Corrección posterior al ensayo

El control de continuidad del cargo ya existía. Al pasar un inciso de sustentado a pendiente, tomaba la posición de la lista de tareas y la usaba en `evaluated_gaps`, donde faltaba el registro. La corrección conserva los índices originales, añade el fundamento local una sola vez en esa lista y enlaza los incisos afectados. La política de lectura 20 permite consultar resultados anteriores y exige reevaluarlos para un trabajo nuevo. La primera búsqueda tras el cambio puede tardar más al descartar lecturas previas.

Se reprodujo en memoria la transición del inciso con los soportes guardados de H11. El cotejo posterior aceptó el vínculo y las tres citas manteniendo el bloqueo. No se editó ninguna serie ni se volvió a llamar al proveedor para esa comprobación. Las tablas anteriores reflejan los resultados originales, incluido el fallo. La reparación de la referencia no resuelve las demás diferencias.

## Control local de recuperación

Tras la corrección se repitió el banco de 51 consultas reales y 22 controles contra el mismo índice del cierre. Las 73 trazas coincidieron en texto, orden, revisión, vínculos y posiciones de las referencias. Se comprobaron 1.704 pasajes. Las primeras cinco posiciones incluyeron 93 de 95 referencias y las diez primeras, 95 de 95. Los tres controles negativos no tuvieron vínculos falsos. Hubo cero llamadas al modelo remoto y cero consultas externas.

| Tiempo local | Último registro previo | Antes de corregir el vínculo | Con la corrección |
| --- | ---: | ---: | ---: |
| Total de 73 consultas | 86,63 s | 100,20 s | 95,76 s |
| Mediana | 984 ms | 1.179 ms | 1.105 ms |
| Percentil 95 | 2.405 ms | 2.564 ms | 2.501 ms |

La última serie tardó un 10,5 % más que el registro previo. Son pasadas separadas sobre la misma generación, sin alternar versiones. Esta prueba ejercita la búsqueda local y no valida el razonamiento del lector.

### Contraste alternado

Se ejecutó también el banco desde dos procesos independientes sobre la misma generación, alternando qué versión consultaba primero en cada pareja. Se usó `scripts.wave5_eval` con `--trace`, el mismo `--pair-dir` nuevo y lados `--side a` y `--side b`. La comprobación `check_parity` confirmó 73 trazas idénticas, sin llamadas externas.

| Medida | Cierre `f1774cc` | Código del PR `b8cfa74` |
| --- | ---: | ---: |
| Total de 73 consultas | 91,51 s | 90,50 s |
| Mediana | 1.169 ms | 1.181 ms |
| Percentil 95 | 2.446 ms | 2.526 ms |

El total bajó un 1,1 % y 42 de 73 consultas fueron más rápidas. La mediana de las diferencias por pareja fue de −19,71 ms. La mediana de cada serie y el percentil 95 subieron 13 y 81 ms, respectivamente, antes de redondear. El aumento del 10,5 % en el total no se reprodujo en este contraste. Una sola pareja de recorridos no basta para asegurar que los tiempos se mantendrán en producción.

## Reproducción con las cinco PQRS conocidas

Desde el entorno de FIAGA, con el mismo corpus autorizado, credenciales configuradas y las variables de PowerShell apuntando al plan de 7C, al banco de exclusión de 73 consultas y a un directorio privado fuera del repositorio. Las dos ejecuciones en vivo consumen servicios externos. Usar rutas de salida nuevas y detenerse ante errores de ejecución.

```powershell
$a = Join-Path $privado 'habitual'
$b = Join-Path $privado 'compacto'
python -m scripts.live_pqrs --plan $plan --baseline $banco --output $a --live
python -m scripts.live_pqrs --plan $plan --baseline $banco --output $b --live --compact-assessment --low-assessment --low-preanalysis
python -m scripts.compare_ia_latency $a $b --output (Join-Path $privado 'comparacion.json')
```

El comparador vuelve a auditar las dos bandejas contra el catálogo y lee las mediciones locales por expediente. Genera un informe por posiciones y totales. Ante discrepancias de calidad o de transporte deja el informe, indica `review_required` y sale con error. `timing_targets_met` evalúa solo los tiempos. Incluso una ejecución sin alertas requiere cotejo sustantivo independiente. Conservar trazas y documentos en custodia privada.
