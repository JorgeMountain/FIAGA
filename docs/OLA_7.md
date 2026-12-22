# FIAGA · Olas 7A y 7B

[Abrir el tablero por pregunta](medicion-ola7.html) · [Ver la medición anterior](medicion-ola6.md)

Las dos rondas localizaron las **95 referencias esperadas** entre las diez primeras citas de cada pregunta. Se conservaron las mismas trazas de evidencia. Al promediar las dos rondas por pregunta la mediana de la serie subió de 1,271 a 1,320 s y el acumulado aumentó un 1,0 %. Los cambios de tiempo se detallan [en los resultados](#resultados-de-la-comparación).

El objetivo es mantener la recuperación al separar la ingesta, la búsqueda y la verificación de fuentes. La comparación usa la misma generación de la ola 6 en ambos procesos. Tiene 154.108 documentos de catálogo y 3.050.603 pasajes vectorizados. Un registro del catálogo puede corresponder a un localizador, un extracto parcial o un original aún pendiente de revisión.

## 7A · Historial y comprobaciones

El corte anterior al cambio se conserva en `7d17ee7`. Los 159 archivos pendientes quedaron agrupados en cinco commits de motor, interfaz, herramientas, pruebas y documentación. Git conserva los archivos de texto con LF. Los scripts para Windows conservan CRLF en el equipo. El repositorio excluye las credenciales, los expedientes, las bases locales y las muestras de evaluación.

La comprobación de solicitudes de integración cubre `main` y `master`. Ruff revisa `src`, `tests` y `scripts`. El envío a una rama por sí solo no ejecuta este flujo. La validación descrita aquí es local.

## 7B · Componentes y compatibilidad

| Responsabilidad | Módulo o comando |
| --- | --- |
| Planificar consultas y preparar búsquedas de texto completo | `retrieval_query` |
| Recuperar documentos, normas o celdas | `retrieval_documental`, `retrieval_normative`, `retrieval_tabular` |
| Resolver vínculos de expediente con cita y huella | `dossier_links` |
| Abrir índices, combinar y ordenar resultados | `unified_retriever` |
| Capturar, convertir, clasificar, leer con OCR e incorporar documentos | `pqrs_claro.ingestion` |
| Comprobar procedencia de extractos | `financial_provenance` |
| Reconstruir en una copia independiente | [`python -m scripts.rebuild_corpus`](reconstruccion-corpus.md) |

La firma de búsqueda pasa a `unified_v3.3` para distinguir los resultados en caché. Los nombres de tablas históricas se mantienen. Los siete módulos anteriores siguen disponibles como rutas de compatibilidad. Ningún módulo del recuperador importa directamente esos nombres. La huella de código de las mediciones incluye ahora los subpaquetes y sus rutas relativas.

La captura requiere `--output`. La conversión requiere `--directory`, `--master` y `--archive`. Ambos comandos admiten `--root` y toman el espejo de la variable de entorno `PQRS_CLARO_ARCHIVE_DIR` si está definida. Para preparar una copia financiera se indica `--previous`. Para convertir se indica `--program` o `--previous`. Los lotes históricos conservan sus scripts para reproducir los cortes anteriores.

### Procedencia y mantenimiento

En una nueva ingesta, FIAGA registra el original, el derivado, sus huellas, la ubicación y las ingestas verificadas de ambos. Comprueba los archivos en la copia de preparación. La recuperación y el índice auxiliar aplican la misma regla. Si el registro existe, una entrada ausente o incoherente queda fuera, aunque la etiqueta descriptiva sea antigua. Los extractos parciales requieren revisión. Un localizador permite encontrar el documento y por sí solo no demuestra un pago.

Los catálogos anteriores se leen mediante un adaptador. La consulta de una PQRS no migra la base activa. Una simulación de la primera incorporación en memoria conservó los 48.774 pares autorizados, con cero infracciones de claves foráneas. Se verificó que SQLite busque las ubicaciones por documento en lugar de recorrer la colección por cada par.

El comando de reconstrucción coordina 18 etapas de la [receta histórica](medicion-ola6.md). El alcance son los 11.748 PDF del censo de la ola 5. Se validaron las entradas locales sin escribir en el destino, una copia de bases sintéticas, la reanudación y los bloqueos de Windows. No se repitió el OCR masivo ni se borraron versiones históricas.

## Cómo repetir la comparación

Se usan dos entornos de código independientes con las mismas dependencias y el mismo directorio de modelos locales. Se inicia un proceso por versión en dos terminales. Cada uno carga sus índices antes del cronómetro y los turnos se alternan A/B y B/A por pregunta. Las variables de ruta deben apuntar a la misma muestra privada, el mismo corpus y un directorio de salida nuevo fuera del corpus. Cada terminal se sitúa en la raíz de su versión del código.

```powershell
# Terminal A, versión previa
python -m scripts.wave5_eval --sample "$salida/muestra.json" --corpus $corpus --trace --pair-dir "$salida/pair" --side a --output "$salida/a.json"

# Terminal B, versión nueva
python -m scripts.wave5_eval --sample "$salida/muestra.json" --corpus $corpus --trace --pair-dir "$salida/pair" --side b --output "$salida/b.json"

# Con ambas mediciones completas, en la versión nueva
python -m scripts.wave5_eval --compare "$salida/a.json" "$salida/b.json" --parity --output "$salida/comparacion.json"
python -m scripts.wave5_dashboard "$salida/a.json" "$salida/b.json" "$salida/Resultados.html" --wave 7
```

Para comprobar el efecto del orden, repetir toda la serie en dos procesos nuevos. En la segunda ronda los nombres de archivo siguen identificando la **versión**. La opción `--side` cambia de sentido para invertir el turno de cada consulta.

```powershell
# Terminal A, versión previa
python -m scripts.wave5_eval --sample "$salida/muestra.json" --corpus $corpus --trace --pair-dir "$salida/pair2" --side b --output "$salida/a2.json"

# Terminal B, versión nueva
python -m scripts.wave5_eval --sample "$salida/muestra.json" --corpus $corpus --trace --pair-dir "$salida/pair2" --side a --output "$salida/b2.json"

# En la versión nueva se validan ambas rondas y se genera el tablero
python -m scripts.wave5_dashboard "$salida/a.json" "$salida/b.json" "$salida/Comparacion.html" --wave 7 --reverse "$salida/a2.json" "$salida/b2.json"
```

La opción `--parity` exige que coincidan generación, consultas, permisos, referencias, documentos, orden, citas literales y marcas de revisión. Los tiempos se comparan por separado. Las huellas de código se calculan sobre los bytes de cada copia, por lo que una conversión de CRLF a LF cambia esa huella aunque la lógica sea la misma.

Se mide la recuperación local con hasta 24 resultados. Se comprueba la fuente, ubicación, edición y cita o celda esperada. La muestra tiene 51 preguntas de cinco escritos, 44 de ellas de un mismo escrito, y 22 controles construidos, incluidos tres códigos ausentes. Los objetivos son conocidos y parciales. Encontrarlos todos no acredita la suficiencia de una respuesta ni su corrección jurídica. Quedan fuera la redacción, la consulta de SECOP II en línea y el tiempo completo de preparación de una PQRS.

## Resultados de la comparación

El código del recuperador de 7B corresponde a `5e5b25f`. La comprobación entre rondas y el tablero se ampliaron en `f54b281`. En ambas rondas de 73 comparaciones coincidieron los identificadores, los textos literales y el orden de las citas, las posiciones de las referencias esperadas y las marcas de revisión. Se auditaron 1.704 resultados por versión y ronda, incluidos 406 con revisión. No hubo llamadas a modelos de redacción ni a conectores externos.

### Efectividad

Los conteos de esta tabla son iguales para A y B. Las columnas de posición indican referencias acumuladas, no preguntas. El MRR promedia el inverso de la primera posición acertada por pregunta positiva.

| Muestra | Objetivos | Primera | Top 5 | Top 10 | Top 24 | Preguntas con todas sus referencias en Top 24 | MRR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Todas | 95 | 56 | 93 | 95 | 95 | 70/70 | 0,85131 |
| Preguntas reales | 69 | 44 | 69 | 69 | 69 | 51/51 | 0,89869 |
| Controles | 26 | 12 | 24 | 26 | 26 | 19/19 | 0,72412 |

Los tres controles negativos devolvieron candidatos, pero ninguno recibió una asociación contractual exacta o vinculada al código ausente. Los puntos 33 y 34 de la PQRS contractual de referencia conservaron sus tres objetivos en primera posición. Esto comprueba la localización de las citas y deja pendiente el cotejo de cualquier desembolso con su comprobante.

### Duración de la búsqueda local

La primera ronda alterna el orden por consulta. La segunda invierte todos los turnos y vuelve a precargar los índices. Cada pregunta se midió dos veces por versión, para 292 búsquedas en total. En la fila de la media se promedian los dos tiempos de cada pregunta para cada versión y luego se calculan mediana, percentil 95 y suma. No se promedian percentiles.

Todas las duraciones se expresan en segundos. A representa el buscador anterior y B la ola 7B. La columna «Más lentas» cuenta cualquier aumento individual, por pequeño que sea.

| Medición | N | Mediana A | Mediana B | Cambio | P95 A | P95 B | Cambio | Más lentas | Total A | Total B |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Primera | 73 | 1,258 | 1,354 | +7,6% | 2,725 | 2,624 | −3,7% | 37 | 107,00 | 106,87 |
| Inversa | 73 | 1,290 | 1,280 | −0,8% | 2,637 | 2,755 | +4,5% | 46 | 107,08 | 109,38 |
| Media por pregunta | 73 | 1,271 | 1,320 | +3,8% | 2,654 | 2,689 | +1,3% | 45 | 107,04 | 108,12 |

La mediana de las diferencias individuales B menos A fue de 19,6 ms. Esta cifra mide el cambio de la misma pregunta. La diferencia entre las medianas generales compara el centro de dos distribuciones donde pueden ocupar ese lugar preguntas distintas. En las dos rondas, 24 preguntas tardaron más con B y 14 tardaron menos. En las demás varió el sentido del cambio o se produjo un empate. Para el punto 33 de R01 el tiempo medio pasó de 0,943 s a 0,948 s. Para el punto 34 pasó de 1,169 s a 1,103 s.

### Desglose por muestra y tema

Se usa la media por pregunta. Las variaciones de los grupos pequeños son especialmente sensibles a una única observación. Dos repeticiones permiten comprobar el efecto del orden, pero no bastan para atribuir causalidad ni fijar un límite garantizado para futuras PQRS.

| Muestra | N | Mediana A | Mediana B | Cambio | P95 A | P95 B | Cambio | Más lentas |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Preguntas reales | 51 | 1,287 | 1,325 | +3,0% | 2,779 | 2,794 | +0,5% | 32 |
| Controles | 22 | 1,198 | 1,279 | +6,8% | 2,586 | 2,580 | −0,2% | 13 |
| Normas | 7 | 2,107 | 2,247 | +6,6% | 3,151 | 3,196 | +1,4% | 5 |
| Planeación | 8 | 1,673 | 1,683 | +0,5% | 2,779 | 2,794 | +0,5% | 6 |
| Ejecución y supervisión | 8 | 1,179 | 1,195 | +1,4% | 1,761 | 1,904 | +8,1% | 6 |
| Convenios | 14 | 0,974 | 0,967 | −0,7% | 2,117 | 2,119 | +0,1% | 6 |
| Publicación | 2 | 1,204 | 1,231 | +2,3% | 1,257 | 1,325 | +5,4% | 1 |
| Concentración | 7 | 1,574 | 1,576 | +0,2% | 2,123 | 2,235 | +5,2% | 5 |
| Programas | 5 | 1,287 | 1,230 | −4,4% | 2,351 | 2,439 | +3,7% | 3 |
| Artículos | 4 | 2,023 | 1,995 | −1,4% | 2,586 | 2,580 | −0,2% | 1 |
| Paráfrasis | 3 | 0,793 | 0,845 | +6,6% | 1,001 | 1,133 | +13,2% | 3 |
| Actas | 4 | 1,448 | 1,442 | −0,4% | 1,975 | 2,066 | +4,6% | 2 |
| Oficios | 3 | 1,395 | 1,358 | −2,7% | 2,654 | 2,689 | +1,3% | 2 |
| Contratos | 2 | 1,352 | 1,288 | −4,7% | 1,674 | 1,625 | −2,9% | 0 |
| Pedidos SAP | 3 | 1,179 | 1,223 | +3,7% | 1,186 | 1,263 | +6,4% | 3 |
| Códigos ausentes | 3 | 1,154 | 1,190 | +3,1% | 1,469 | 1,446 | −1,5% | 2 |

### Comprobación de las demoras individuales

Se repitieron por separado las dos consultas que tardaron más de 100 ms adicionales en **ambas** rondas. Se usaron cuatro pares por pregunta con apertura de sesión en cada búsqueda, alternando el orden y comprobando la huella de las citas con el procedimiento de `scripts.wave6_latency`. Estas sesiones separadas tienen costes distintos y no se mezclan con el agregado de 73 preguntas.

| Consulta | Mediana A (s) | Mediana B (s) | Cambio | B más lenta |
| --- | ---: | ---: | ---: | ---: |
| H04 · P18 | 2,204 | 2,159 | −2,0% | 1/4 |
| SYN · C05 | 1,967 | 1,944 | −1,1% | 3/4 |

Ninguna de las ocho comparaciones aisladas reprodujo un incremento superior a 100 ms. En la serie completa el promedio por pregunta aumentó 14,9 ms y la mediana de los tiempos aumentó 48,6 ms. Se observó una pequeña demora agregada. Las repeticiones no demuestran una degradación uniforme ni permiten garantizar tiempos idénticos.

### Verificación del software

Se ejecutaron los 268 archivos de pruebas Python distribuidos en grupos. Tras corregir un bloqueo transitorio al reemplazar el registro de reconstrucción en Windows y repetir en procesos nuevos los dos grupos con fallos, pasaron 4.532 pruebas de Python y 312 de JavaScript. También pasaron Ruff y el arranque de la aplicación unificada con bandeja temporal. Starlette informó una advertencia de obsolescencia de un alias de AnyIO.
