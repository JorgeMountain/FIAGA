# Cinco PQRS con documentos relacionados y búsqueda dirigida

**26 de diciembre de 2026.** Se comparó la última medición de `main` en `dd23cb2` con la rama `feat/evidencia-busqueda-y-conectores`. Se conservaron los cuatro párrafos de los tres borradores parciales. Ninguno de los seis puntos quedó listo para aprobar. La media aumentó 0,30 s por PQRS y el máximo disminuyó 16,02 s.

## Resultados del recorrido completo

Las cinco entradas son los extractos desidentificados de las PQRS reales del [piloto 7C](corpus/OLA_7C.md). Se verificaron las huellas del plan y del banco de exclusión, el orden, las fechas, el modelo y la generación de 3.051.753 vectores. El modelo fue `gpt-6-luna`. Permanecieron desactivados los dos perfiles adaptativos, el esquema compacto y ambas opciones de esfuerzo bajo. Las siete evaluaciones nuevas quedaron congeladas y cotejadas contra los originales.

| Caso | Base (s) | Actual (s) | Citas de análisis | Resultado de la revisión |
| --- | ---: | ---: | ---: | --- |
| AR1 | 83,95 | 53,25 | 4 → 3 | El contrato, el otrosí, el informe y el plan llegaron al lector. Las citas nuevas incluyen el objeto y la propuesta. El otrosí dejó de citarse. SECOP II mantuvo la ambigüedad. |
| AR2 | 38,97 | 46,81 | 0 → 0 | Sin evaluación individual ni prueba de los criterios aplicados. Ambos puntos quedaron sin texto. |
| H11 | 47,83 | 67,94 | 2 → 2 | Se conservan las citas de designación y posesión. Sigue sin probarse la continuidad. |
| H16 | 51,94 | 51,11 | 1 → 2 | La mención adicional de delegaciones no acredita la autorización solicitada. |
| H20 | 29,44 | 34,53 | 0 → 0 | Siguen faltando el mensaje original y sus anexos. |
| Total | 252,13 | 253,64 | 7 → 7 | Tres puntos parciales, tres sin texto y cero completos en ambas series. |

El tiempo comparable empieza en la carga y termina con la preparación. Incluye preanálisis, identificación, clasificación, búsqueda, evaluación y redacción cuando hay respaldo. La lectura posterior de revisión llevó la media actual a 51,49 s. Se usaron bandejas aisladas, con confirmaciones iniciales simuladas, sin aprobar ni enviar las respuestas. Se excluyen intervenciones humanas y precarga del índice. Hubo pruebas de software concurrentes durante parte de la serie. Una pasada de casos conocidos permite describir las diferencias observadas, con variación de red y de modelo. No mide la generalización a PQRS inéditas.

| Indicador | Base | Actual |
| --- | ---: | ---: |
| Media por PQRS (s) | 50,43 | 50,73 |
| Mediana (s) | 47,83 | 51,11 |
| Ingreso y clasificación acumulados (s) | 59,33 | 65,78 |
| Espera del preanálisis dentro del ingreso (s) | 21,34 | 22,86 |
| Recuperación acumulada (s) | 58,87 | 70,30 |
| Cotejo visual (s) | 22,67 | 16,41 |
| Evaluación de fuentes (s) | 78,58 | 79,93 |
| Llamada al modelo en la evaluación (s) | 76,94 | 77,93 |
| Redacción y controles (s) | 13,12 | 12,93 |
| Tokens de razonamiento / visibles del lector | 9.550 / 5.757 | 9.350 / 5.823 |
| Evaluaciones / reparaciones | 6 / 1 | 7 / 0 |
| Citas de análisis válidas | 7/7 | 7/7 |
| Transcripciones en líneas citadas | 4/4 | 4/4 |
| Incisos con algún respaldo / evaluados | 3/7 | 3/7 |
| Incisos plenamente acreditados | 0 | 0 |
| Puntos bloqueados / bloqueos | 6 / 12 | 6 / 10 |

Las etapas pueden solaparse. Se completaron las 44 llamadas HTTP de IA y las dos a SECOP II. Se recuperaron 28 candidatos de Excel sin ejecutar agregaciones. La verificación de enunciados cubrió cinco por reglas locales y siete por IA, sin alertas de atribución. Cuatro de los siete rangos de citas coincidieron exactamente entre los análisis. Las metas de 40 s por PQRS y 45 s acumulados en evaluación siguen pendientes.

## Revisión de las diferencias

- En AR1 desapareció la repetición de la lectura y el cotejo visual consumió menos tiempo. Se mantiene el bloqueo de identidad de SECOP II. El cambio en los demás controles y la pérdida de una cita requieren cotejo antes de autorizar la entrega.
- AR2 conservó dos peticiones. La referencia de la primera pasó de las líneas 2–4 a 1–4. La clasificación de la primera cambió de `claim` a `individual` con la misma ruta. Los incisos pasaron de uno a dos en esa petición y de dos a uno en H16. Comparar solo el total ocultaría esta diferencia.
- En cada punto de AR2 hubo una segunda búsqueda local por referencia literal. Devolvieron 24 candidatos cada una en 2,078 s y 2,312 s. Ninguno superó los filtros para una segunda lectura. H11 usó la vía dirigida existente, recuperó diez candidatos y repitió la lectura. La ronda tardó 20,344 s sin añadir cobertura ni soportes. En AR1 el lector no activó una ronda antes del control de SECOP. H16 y H20 carecían de un identificador inequívoco. No hubo terceras rondas.
- El inventario de OnBase tenía 473 registros ya vinculados correspondientes a 464 PDF. La simulación independiente de un pedido verificó tres PDF por SHA-256 sin publicar originales. OTRS se probó con datos ficticios, ya que no había una exportación disponible. Ninguna prueba en vivo añadió respaldos. La [guía de entradas](../integraciones/ENTRADAS_POR_EXPEDIENTE.md) describe la preparación de las carpetas y su alcance.

## Control local de recuperación

Se ejecutaron los dos procesos de [wave5_eval](../../scripts/wave5_eval.py) con trazas y orden alternado, sobre la misma generación vectorial. Las 51 consultas reales y 22 controles construidos dieron 73 trazas idénticas, incluidos el orden y los indicadores de revisión de los 1.704 pasajes. En ambas versiones se ubicaron 93 de 95 referencias entre los primeros cinco candidatos y las 95 entre los diez primeros. Hubo cero enlaces falsos en los tres controles negativos. El banco local excluye la evaluación de IA, la consulta a SECOP y la preparación del borrador.

La recuperación acumulada pasó de 106,660 a 106,632 s. La mediana pasó de 1,338 a 1,197 s y el p95 de 2,761 a 2,732 s. Solo 35 consultas tardaron menos. No se aprecia una mejora acumulada relevante. Las nuevas rutas también se probaron con ejemplos sintéticos de permisos, fechas, conflictos entre identificadores, versiones y reanudación.

Los datos privados y el informe con los textos literales permanecen fuera del repositorio. Para repetir el recorrido se utiliza `python -m scripts.live_pqrs --plan <plan> --baseline <banco> --output <directorio-nuevo> --live --freeze-assessments` con los mismos insumos y una instalación autorizada. El comparador [compare_ia_latency](../../scripts/compare_ia_latency.py) marca diferencias para inspección. Se mantiene el perfil habitual.
