# Ola 6 de FIAGA

## Qué mide cada prueba

Se conserva el protocolo y la muestra privada de [la Ola 5](medicion-ola5.md). Las 51 preguntas reales provienen de cinco escritos. Uno de ellos aporta 44 preguntas. Los 22 controles construidos incluyen tres búsquedas de códigos ausentes. Los objetivos son parciales y se conocen durante el desarrollo. Por tanto, los resultados describen esta muestra y no estiman la probabilidad de responder correctamente una nueva PQRS.

La unidad de comparación es la referencia anotada. Se exige la fuente autorizada, la edición correcta y una cita literal en su ubicación. En las matrices se comprueba la celda. Se descartan las copias de la pregunta. Una pregunta con todas sus referencias localizadas aún puede necesitar más documentos. Una mención de un acta tampoco equivale al acta solicitada.

Se realizan tres mediciones con el mismo modelo y los mismos permisos.

1. Se ejecuta el código anterior con la generación anterior.
2. Se ejecuta el código actualizado con la generación anterior. Solo se usa para separar el efecto del cambio de búsqueda del efecto del OCR en los aciertos.
3. Se ejecuta el código actualizado con la generación nueva.

Para comparar tiempos se alternan únicamente 1 y 3 en procesos independientes. Se intercambia el orden en cada pregunta y se precargan ambos índices. Se cuenta una búsqueda por pregunta y por versión. Se reportan mediana, percentil 95, tiempo total y regresiones individuales. La lectura crítica de las citas, la clasificación remota, la redacción y la consulta en línea de SECOP II quedan fuera del cronómetro. La opción de traza recoge los indicadores de revisión después de cerrar cada medición.

## Procesamiento de los escaneos

Se trabaja sobre una copia independiente. El censo está cerrado a los 11.748 originales con estado pendiente de OCR del lote documental de la Ola 5. Se valida cada huella y se recorre la secuencia completa de páginas. Se utiliza OCR local en español, se repiten páginas insuficientes con otra resolución y orientación, y se intenta una lectura independiente con Indra Tiny cuando persiste el problema. Se guarda cada resultado por huella para reanudar la lectura.

Una lectura completa que supera los controles de contenido se indexa con método OCR y revisión obligatoria. Un documento incompleto o con señales de información personal se conserva en el archivo. Solo se exponen los campos admitidos para localizarlo, con su página, líneas y huella. Los localizadores no acreditan un hecho ni se envían como prueba al evaluador de respuestas. Si no hay texto suficiente o campos admisibles, el registro queda pendiente o sin extracto. Se conserva la distinción en el informe y en los recibos de cada fuente.

El control adicional toma los primeros seis originales de lectura directa y los primeros seis localizadores por SHA-256 cuyo OCR señala un único código de proyecto admitido. Se fijan antes de buscar. En el primer grupo se exige que el código aparezca en un pasaje literal de ese original entre los primeros 24. En el segundo se verifica que el índice auxiliar autorizado localice la huella exacta. La prueba comprueba que la transcripción sea recuperable. La precisión óptica exigiría contrastar manualmente las imágenes y las transcripciones con una muestra independiente.

## Reproducción en una copia nueva

Desde la raíz del repositorio, usar Python con las dependencias de FIAGA, Windows con OCR en español y los pesos locales de Indra Tiny. Las variables de ruta siguientes designan la edición anterior, un directorio de trabajo nuevo, el inventario físico de la auditoría y el índice de nombres. Todo archivo de trabajo debe mantenerse fuera de Git.

~~~powershell
$corpus = Join-Path $trabajo "corpus"
python scripts/wave2.py snapshot $corpus --source $anterior
python -m scripts.wave6_inventory $anterior $trabajo
python -m scripts.wave6_ocr $trabajo --workers 11
python -m scripts.wave6_review $trabajo --workers 3
python -m scripts.wave6_rescue $trabajo --part 0 --total 2
python -m scripts.wave6_rescue $trabajo --part 1 --total 2
python -m scripts.wave6_install prepare $trabajo --workers 2
python -m scripts.wave6_install apply $trabajo
python -m scripts.wave6_install install $trabajo --workers 5
python scripts/wave2.py norm $corpus
python -m scripts.wave3_dossiers $corpus
python -m pqrs_claro.sap_index $corpus
python -m scripts.wave4_hints $corpus $nombres
python -m scripts.wave5_large $corpus $excelExtensos
python scripts/wave2.py verify $corpus
python scripts/wave2.py vectors $corpus
python -m scripts.wave4_verify $corpus --output "$trabajo/derived-6.json"
python -m scripts.wave6_verify $trabajo $inventario
~~~

Los lectores pueden trabajar a la vez. Se espera a que cierren el censo y los cotejos antes de aplicar los resultados. Si una comprobación falla, detener la publicación y mantener activa la edición anterior. Una nueva importación parte de una copia limpia. No se activan índices de otra generación.

## Evaluación

Conservar fuera del repositorio una copia de la carpeta de código anterior y la muestra original. En la versión de referencia, anteponer al directorio de importación de Python la copia anterior de la carpeta src. Usar las instrucciones de ejecución emparejada de la Ola 5, añadiendo la opción de traza a cada lado. El comparador rechaza cambios de protocolo, de consulta, de modelo, de permisos o de orden. Usar un directorio nuevo por par.

~~~powershell
python -m scripts.wave6_probes select $trabajo
python -m scripts.wave5_eval --corpus $anterior --sample "$trabajo/eval/muestra.json" --output "$trabajo/eval/unchanged.json" --trace
python -m scripts.wave5_eval --compare "$trabajo/eval/a.json" "$trabajo/eval/b.json" --output "$trabajo/eval/comparacion.json"
python -m scripts.wave5_dashboard "$trabajo/eval/a.json" "$trabajo/eval/b.json" "$salida/Resultados.html" --wave 6
python -m scripts.wave6_probes probe $trabajo
~~~

La repetición de los puntos 33 y 34 con el flujo financiero usa por separado el archivo de SECOP II previamente guardado. Se comprueban los párrafos, las citas, las matrices, los identificadores y la ausencia de afirmaciones de pago sin comprobante. Los tiempos de ese flujo incluyen otras etapas y deben leerse aparte.
