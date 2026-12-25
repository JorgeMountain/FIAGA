# Ola 8 de FIAGA · investigación documental y tiempos de respuesta

[Referencia de la Ola 7D](OLA_7D.md) · [Medición numérica de la Ola 8](medicion-ola8.json)

## Resultados de las cinco PQRS

FIAGA redactó 4 párrafos con citas para 3 de los seis puntos. Ninguno quedó completamente resuelto. La media de preparación pasó de 57,94 s a 45,57 s y la mediana de 50,88 s a 45,44 s. Las cinco PQRS terminaron antes. El tiempo acumulado bajó un 21,4 %.

| Asunto | 7D | Ola 8 | Cambio | Puntos con texto | Qué queda por resolver |
| --- | ---: | ---: | ---: | ---: | --- |
| AR1 · Copia de contrato | 88,78 s | 61,12 s | -27,66 s | 1/1 | El contrato tiene coincidencias con la solicitud. La identidad del programa y la entrega del archivo siguen por confirmar. Los candidatos de SECOP II no bastan para identificarlo. |
| AR2 · Calificación y criterios | 48,72 s | 45,44 s | -3,28 s | 0/2 | Faltan la evaluación individual y los criterios efectivamente aplicados. Una regla general o un número de contrato parecido no los acreditan. |
| H11 · Nombramiento | 42,22 s | 38,59 s | -3,62 s | 1/1 | Quedaron enlazados el nombramiento y el acta de posesión. Falta comprobar quién ejercía el cargo en la fecha de corte. |
| H16 · Autorizaciones de matrícula | 59,11 s | 49,31 s | -9,80 s | 1/1 | El reglamento permite describir el trámite general. La dependencia debe confirmar qué conocía y si existieron autorizaciones. Las copias dependen de esa respuesta. |
| H20 · Correo y anexos | 50,88 s | 33,38 s | -17,50 s | 0/1 | Faltan el correo original y sus anexos. El resultado de la búsqueda no prueba que el mensaje nunca existiera. |
| **Total** | **289,70 s** | **227,84 s** | **-61,86 s** | **3/6** | |

Un punto completo requiere texto citado, requisitos cubiertos, comprobaciones superadas y ninguna tarea pendiente. Una referencia localizada, un resumen del buscador o una solicitud de información no cuentan como respuesta completa. Ningún oficio se aprobó ni se envió.

| Indicador | 7D | Ola 8 |
| --- | ---: | ---: |
| Puntos con borrador citado | 3 | 3 |
| Puntos completos | 0 | 0 |
| Párrafos redactados | 3 | 4 |
| Pendientes que bloquean la aprobación | 14 | 11 |
| De ellos, comprobaciones de procedencia | 5 | 2 |
| Puntos con consulta interna preparada | 0 | 6 |

Se repitieron los mismos cinco extractos desidentificados de 7D, en el mismo orden, con los mismos criterios, fechas y modelo. Cada caso usó una bandeja aislada. No se inyectaron soportes al expediente de prueba. La evaluación incluye ingreso y preparación, sin precarga, revisión humana ni envío. La muestra es pequeña, conocida y sensible a la variabilidad del proveedor. Los tiempos de las etapas pueden solaparse. Las pruebas focalizadas de software se ejecutaron parcialmente en paralelo con las pruebas en vivo. Las 73 consultas locales arrancaron después de finalizar los cinco expedientes.

En dos pasadas de desarrollo hubo 1 y 2 puntos con texto, en 281,22 s y 279,14 s acumulados. Se corrigieron el tratamiento de citas de varios documentos, las citas reparadas y la comprobación del ejercicio actual de un cargo. Estos dos ensayos de desarrollo no se suman a la muestra. La comparación principal usa la última serie completa, con la misma versión en los cinco casos.

## Tiempos y objetivos

| Etapa acumulada o solicitudes HTTP | 7D | Ola 8 |
| --- | ---: | ---: |
| Ingreso y clasificación | 77,00 s | 64,42 s |
| Fuentes | 157,95 s | 133,49 s |
| RAG | 65,88 s | 58,15 s |
| Cotejo visual | 37,13 s | 25,02 s |
| Evaluación de la evidencia | 66,67 s | 61,71 s |
| Etapa de redacción | 7,70 s | 4,04 s |
| Solicitudes HTTP de IA | 53 | 42 |
| Solicitudes HTTP de SECOP II | 2 | 2 |

| Meta | Medido | Cumplimiento |
| --- | ---: | --- |
| Media ≤ 40 s | 45,57 s | Pendiente |
| Evaluación acumulada ≤ 45 s | 61,71 s | Pendiente |
| 5 puntos con texto | 3 | Pendiente |
| 2 puntos completos | 0 | Pendiente |

En las cinco PQRS hubo 2 consultas HTTP de SECOP II y 31 candidatos de Excel. Ninguna pregunta requirió una agregación de la hoja completa. La recuperación de candidatos relacionados se realiza en la búsqueda inicial. En esta pasada no se activó una segunda ronda. Las pruebas automatizadas cubren ese flujo, pero la muestra en vivo no mide su efecto. La evaluación usa la duración de la etapa completa en ambas versiones. El informe anterior midió 66,19 s dentro del proveedor de IA y la traza de esa etapa registró 66,67 s. Se cotejaron automáticamente 5 pasajes seleccionados. La comprobación del origen no certifica vigencia, aplicabilidad ni identidad.

## Control de recuperación local

| Indicador | 7D | Ola 8 |
| --- | ---: | ---: |
| Referencias entre las primeras cinco | 93/95 | 93/95 |
| Referencias entre las primeras diez | 95/95 | 95/95 |
| Vínculos falsos en tres controles | 0 | 0 |
| Mediana | 1,394 s | 1,211 s |
| Percentil 95 | 2,783 s | 2,858 s |

Se usó el banco congelado de 51 consultas reales y 22 controles, sin llamadas al modelo remoto ni a SECOP. Se mantuvo la misma lista literal en 70 consultas. Entre las primeras cinco posiciones se perdieron 0 referencias y se ganaron 0. No cambió la posición de ninguna de las 95 referencias esperadas. La mediana mejoró, pero el percentil 95 subió en 75 ms. Los tiempos acumulados fueron 115,95 s en 7D y 104,63 s en la Ola 8. El índice y la versión de recuperación cambiaron. Es una comparación de pasadas separadas y no una estimación del rendimiento en producción.

## Contraste adicional

Como contraste adicional se usó una petición de reenvío de correos y anexos de otro radicado del mismo inventario histórico. El texto estaba citado en el mensaje del 11 de febrero de 2026, fecha usada como corte. El fragmento se refería a diciembre de 2025. La prueba tardó 38,06 s. No encontró soportes para confirmar el cumplimiento ni redactó una respuesta. Dejó una solicitud interna para comprobar el hecho, sin afirmar que se hubiera realizado el envío. Se mantuvo fuera de los cinco casos y del banco de 73. El radicado es distinto y la procedencia está relacionada.

## Cambios y límites

### 8A · Documentos relacionados y solicitudes de evidencia

- Se incorporó un extracto de posesión a partir de un PDF nativo ya existente en el archivo. Solo se enlaza con una designación única cuando coinciden el titular, el número y la fecha de la resolución. La fecha de efectos del acta se cita separadamente. Este caso produjo dos párrafos en vez de uno. El sistema solicita confirmación si solo tiene pruebas del inicio del cargo.
- El índice auxiliar contiene 38.255 referencias a códigos, actos, programas y documentos contractuales. Cada candidato debe pasar los controles de colección, expediente, fecha, versión y texto antes de usarse. Las coincidencias no acreditan identidad por sí solas. En el material elegible no se encontraron encabezados de correo para reconstruir hilos.
- El sistema permite hasta tres rondas en total. Solo se amplía una búsqueda con pistas concretas. Una ronda adicional que pierda un soporte, cambie una cita o reduzca la cobertura no sustituye el resultado previo.
- Una constancia mecánica puede resolver la comprobación de procedencia para originales y extractos cotejables. No suplanta la decisión humana. La aplicación revalida permisos y huellas al usarla.
- En Revisión, cada solicitud interna indica la pregunta por resolver y el soporte necesario. Las copias que dependen de una contestación afirmativa conservan esa condición. Incorporar un archivo vinculado vuelve a preparar el punto afectado. Se conservan los textos editados. FIAGA no envía la solicitud por sí sola.

### 8B · Preparación y caché

Se priorizan 6, 9, 12 o 18 fragmentos iniciales según complejidad, con reservas para identificadores exactos, conflictos, soportes del propio expediente y artículos explícitos hasta el límite de 24. Los cálculos tabulares se autorizan por consulta. La búsqueda semántica y la tabular cuentan con conexiones independientes. Se preservan el orden de fusión y la autorización final. La caché de metadatos se invalida al cambiar los índices. La de cálculos tabulares exige autorización de la hoja, clave de consulta y generación estables. La lectura visual sigue usando la huella de cada pasaje. SECOP II se consulta al identificar una necesidad. Cuando el servidor ofrece una etiqueta de versión, el conector puede revalidarla durante cinco minutos y reutilizar la respuesta solo ante un HTTP 304.

### 8C · Verificación y reproducción

Se ejecutaron 49 pruebas Python específicas de Ola 8 y 10 pruebas JavaScript de solicitudes y carga de evidencia. Las pruebas de control automatizado no equivalen a respuestas completas ni sustituyen la evaluación humana.

Crear una copia aislada de las bases antes de regenerar el índice. Conservar los originales y sus manifiestos. Regenerar los índices auxiliares y vectoriales, incluidos los enlaces SAP, y verificar las huellas antes de ejecutar la serie. La activación requiere verificar que no cambió la generación y que los servicios estén libres. Para reproducir las mediciones usar los planes privados y el [protocolo del piloto](OLA_7C.md#cómo-repetir-la-medición), con credenciales configuradas fuera de Git. La medición en vivo incurre en consumo de servicios.

```powershell
python -m scripts.wave8_acts $lote --archive $archivo
python -m scripts.wave8_links $corpus
python -m scripts.live_pqrs --plan $plan --baseline $muestra --output $nueva/serie --live
python -m scripts.audit_live_pqrs $nueva/serie --output $nueva/metrics.json
python -m scripts.wave5_eval --sample $muestra --corpus $corpus --output $local --trace
python -m scripts.wave5_eval --compare $anterior/local73.json $local --output $regresion
python -m scripts.wave8_score $anterior $nueva $regresion $salida
```

### OnBase

Los 473 registros de la exportación local de OnBase correspondían a 464 PDF distintos. Se comprobaron los 464 archivos por SHA-256 y todos los vínculos por pedido y código. Nueve referencias correspondían a siete originales ya archivados en otra colección. No se duplicaron archivos ni se consultó el portal con la cuenta del usuario.

El adaptador local lee el archivo local `documentos.jsonl` y busca los PDF por su huella. Si el proyecto de origen descarga nuevos archivos, el comando prepara las diferencias en un directorio privado nuevo. Los PDF nuevos quedan separados para verificar permisos y contenido antes de indexarlos. Las discrepancias de vínculo se revisan sin duplicar originales. No importa sesiones del navegador, no guarda contraseñas y no se conecta a OnBase.

```powershell
python -m scripts.onbase_delta --export $exportacion --corpus $corpus --output $directorioNuevo
```
