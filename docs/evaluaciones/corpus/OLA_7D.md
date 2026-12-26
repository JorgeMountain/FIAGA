# FIAGA · Ola 7D

[Ola 7C](OLA_7C.md) · [Medición local de 7A y 7B](OLA_7.md) · [Guía](../../../README.md)

## Resultado de las cinco PQRS

El 22 de diciembre de 2026 se repitieron las cinco PQRS reales de la primera serie de 7C. Se obtuvieron **3 borradores parciales con citas en seis puntos**, frente a cero. Los seis conservan pendientes. Ningún oficio se aprobó ni se envió.

| Caso | 7C | 7D | Cambio | RAG en 7D | Puntos con borrador |
| --- | ---: | ---: | ---: | ---: | ---: |
| AR1 · Copia de contrato | 49,23 s | 88,78 s | +39,55 s | 15,00 s | 1/1 |
| AR2 · Calificación y criterios | 55,25 s | 48,72 s | -6,53 s | 21,47 s | 0/2 |
| H11 · Nombramiento | 51,09 s | 42,22 s | -8,88 s | 7,43 s | 1/1 |
| H16 · Autorizaciones de matrícula | 90,33 s | 59,11 s | -31,22 s | 10,13 s | 1/1 |
| H20 · Correo y anexos | 51,55 s | 50,88 s | -0,67 s | 11,85 s | 0/1 |
| **Total** | **297,45 s** | **289,70 s** | **-7,75 s** | **65,88 s** | **3/6** |

**4 de 5** terminaron antes. La mediana pasó de 51,55 s a 50,88 s (-1,3 %). El cambio acumulado fue -2,6 %. La media pasó de 59,49 s a 57,94 s. Una sola repetición con proveedores en vivo no demuestra una mejora estable.

El tiempo se mide desde el inicio de la carga hasta el estado de preparación, sin incluir la precarga, la lectura posterior de pantallas ni la revisión humana. RAG suma planificación, recuperación y reordenación por petición. Las etapas pueden solaparse. Se cuenta como borrador un punto con al menos un párrafo de respuesta en la pantalla de revisión. Un resumen de la búsqueda no suma. La prueba conserva las preguntas, fechas, criterios, modelo y orden. Se usaron extractos de una página de dos escritos y tres entradas relacionadas de un inventario histórico. Cada radicado se preparó en una bandeja aislada, con la confirmación inicial simulada. No se adjuntaron soportes adicionales ni se incluyeron los dos controles diseñados de 7C.

### Revisión del contenido

- **AR1.** Se encontró un contrato relacionado. El nombre del programa difiere. Los dos candidatos de SECOP II son ambiguos. Falta identificar el documento solicitado antes de entregar una copia.
- **AR2.** FIAGA separó las dos solicitudes. Sigue faltando la calificación individual y el soporte de los criterios. Un registro con un número parecido corresponde a una referencia distinta.
- **H11.** El acto recuperado documenta la designación. Falta confirmar quién ejercía el cargo en la fecha solicitada.
- **H16.** El artículo 21 aporta la regla general. Se necesita evidencia de lo que conocía la dependencia y de las autorizaciones que pudo otorgar.
- **H20.** Faltan el mensaje original y sus adjuntos. El resultado de la búsqueda no permite afirmar que nunca existieron.

En AR1, la primera pasada de 7C omitió el contrato. En la repetición dirigida posterior de esa misma versión, que sí lo recuperó, se necesitaron dos búsquedas y 105,19 s, sin párrafo. En 7D se hizo una búsqueda y la fase de fuentes pasó de 85,87 a 51,06 s. La lectura de la evidencia ocupó 28,13 s. La carga inicial de AR1 también varió de 2,48 s en la primera serie a 11,56 s. Se conserva el tiempo observado completo.

| Operación | 7C | 7D |
| --- | ---: | ---: |
| Recuperaciones | 7 | 6 |
| RAG acumulado | 70,97 s | 65,88 s |
| Fase de fuentes acumulada | 205,42 s | 157,95 s |
| Cotejo visual OCR acumulado | 78,01 s | 37,13 s |
| Evaluación de evidencia acumulada | 71,03 s | 66,19 s |
| Intentos HTTP de IA | 59 | 53 |
| Intentos HTTP de SECOP II | 2 | 2 |

El cotejo visual suma la duración de las etapas por petición, con siete etapas en 7C y seis en 7D. Las tareas pueden solaparse y los documentos recuperados cambian. La diferencia no se atribuye exclusivamente al paralelismo. Los tres borradores tuvieron una etapa de redacción de 7,70 s en total.

En 7D se completaron correctamente 53 intentos de IA y 2 de SECOP II. La búsqueda tabular registró 24 candidatos acumulados entre AR1 y AR2 y ninguna consulta de cálculo sobre Excel. La búsqueda de filas candidatas no equivale a una agregación y no permite volver a evaluar el control tabular de 7C. El auditor cotejó las citas contra los pasajes recuperados y excluyó la entrada como fuente de respuesta. La verificación de texto y ubicación no certifica que se haya satisfecho la solicitud.

## Cambios implementados

1. **Cobertura documental.** FIAGA prioriza el artículo de la norma indicada y los actos que coinciden con cargo, unidad y fecha. Se incorporó el [Reglamento Estudiantil de Pregrado de la Universidad de Antioquia, página 8](https://www.udea.edu.co/wps/wcm/connect/udea/082c914c-8158-4115-8423-0d4350722588/reglamento%2Bestudiantil.pdf?CVID=pnTjCB0&MOD=AJPERES&attachment=true&id=1712607491342#page=8), edición del 13 de diciembre de 2024 con 275 artículos indexados. Se cotejaron 98 originales institucionales para obtener 96 extractos distintos. De ellos, 95 solo permiten localizar un original y uno conserva la cláusula de designación. Se preservan las ubicaciones duplicadas y las huellas. La clasificación normativa recuperó ediciones que antes compartían una clave incorrecta.
2. **Redacción parcial.** Si el análisis validado acredita un hecho limitado, FIAGA puede generar texto atribuido sin una llamada adicional al modelo. Comprueba fuente, pasaje, alcance, fecha cuando corresponde y relación con el requisito. Conserva bloqueos, citas y ediciones humanas. Las contradicciones, referencias de localización y pruebas ajenas al expediente quedan fuera. No se prepara una entrega automática.
3. **Tiempo de preparación.** Una referencia normativa incidental deja de activar una segunda búsqueda sin relación con el faltante. Se conservan ampliaciones por vínculos útiles. El cotejo visual de pasajes OCR comparte un límite de tres tareas concurrentes, aprovecha la caché y mantiene la verificación individual. La traza distingue cotejo, análisis y redacción.

El catálogo verificado contiene 154.205 documentos, 85.210 elegibles para el índice vectorial y 3.051.752 pasajes vectorizados procedentes de 85.203 documentos. Los siete libros sin pasajes vectorizados son los mismos de 7C. Se verificaron los 382.099 bloques de texto. Hay 214 documentos normativos estructurados y 5.309 unidades. Una edición adicional puede sumar un documento de una norma ya conocida.

## Regresión de recuperación local

| Métrica | 7C | 7D |
| --- | ---: | ---: |
| Referencias en las cinco primeras posiciones | 93/95 | 93/95 |
| Referencias en las diez primeras posiciones | 95/95 | 95/95 |
| Vínculos falsos en los tres controles negativos | 0 | 0 |
| Mediana | 1,238 s | 1,394 s |
| Percentil 95 | 2,600 s | 2,783 s |

El banco local reúne 51 preguntas reales y 22 controles. Las 69 referencias esperadas para las preguntas reales quedaron entre las cinco primeras posiciones. En los controles se recuperaron 24 de 26 en las cinco primeras y las 26 en las diez primeras. Estas cifras describen la localización de fuentes, sin evaluar la calidad de los oficios.

Se mantuvo la lista literal en 50 de las 73 consultas. Se compararon las mismas consultas y permisos, sin IA ni servicios externos. Solo una referencia esperada cambió de posición, del tercer lugar al segundo. No hubo pérdidas a los cortes de 1, 5, 10 o 24.

Para separar el efecto de la versión del cambio de horario, se repitieron las 73 consultas con el código y el índice originales de cada versión, en dos procesos del mismo equipo. Se alternó cuál respondía primero en cada par y se esperó al cierre de cada búsqueda antes de iniciar la siguiente. La mediana pasó de 1,848 s a 1,324 s y el percentil 95 de 4,673 s a 2,691 s. El tiempo acumulado pasó de 165,68 s a 109,58 s (-33,9 %). La versión 7D fue más rápida en 73 de 73 consultas. La mediana de las diferencias por consulta fue de -379,2 ms. En las pasadas separadas se habían observado 103,72 s para 7C y 115,95 s para 7D. La diferencia entre pasadas, en especial para 7C, limita la interpretación. Alternar el orden no iguala la caché del sistema de archivos ni la carga del equipo. No hay evidencia suficiente para prometer una aceleración estable del buscador local.

La regresión mide recuperación local. Los cinco radicados en vivo ya se conocían y se utilizaron para orientar mejoras de cobertura. Se requiere una muestra nueva para estimar la generalización.

## Pruebas de software

La selección final de 26 módulos de pruebas registró 469 pruebas aprobadas y una advertencia de obsolescencia de Starlette en el cliente de pruebas. La selección incluyó el comparador, el auditor, el cotejo de originales, la recuperación unificada, los extractos institucionales, las restricciones de redacción parcial y los controles de Excel y SECOP II. Este conteo excluye las mediciones en vivo.

Los [datos numéricos de la medición](medicion-ola7d.json) incluyen tiempos en milisegundos. Las listas de cotejo y evaluación siguen el orden de los cinco casos. Las dos listas de 73 tiempos alternados se corresponden por posición y omiten textos, identificadores de origen y rutas.

## Reproducción

Usar una copia aislada del corpus. Preparar el PDF revisado y sus metadatos para `scripts.wave7d_norm`. Proyectar extractos del inventario con `scripts.wave7_institutional` e instalarlos con `scripts.install_institutional`. Revisar procedencia, deduplicación y permisos. Reconstruir los índices auxiliares y vectoriales, cotejar la integridad y conservar los orígenes de los extractos. Configurar el corpus verificado en el proceso de prueba. Mantener todos los planes, documentos, métricas detalladas y credenciales fuera del repositorio.

Seguir el [protocolo de 7C](OLA_7C.md#cómo-repetir-la-medición) para los cinco casos reales. El comparador acepta controles en la serie histórica y los separa. Rechaza ensayos con adjuntos adicionales, errores de análisis, cambios de preguntas o modelo y diferencias en el número de puntos.

```powershell
python -m scripts.live_pqrs --plan $plan --baseline $muestra --output $serie --live
python -m scripts.audit_live_pqrs $serie --output $metricas
python -m scripts.compare_live_pqrs $anterior $serie --before-metrics $previas --after-metrics $metricas --output $comparacion
python -m scripts.wave5_eval --sample $muestra --corpus $corpus --output $local --trace
python -m scripts.wave5_eval --compare $localAnterior $local --output $regresion
```

Para la comparación alternada, ejecutar la medición local desde cada versión en dos procesos. Usar el mismo directorio nuevo en `--pair-dir`, lados `--side a` y `--side b`, sus índices respectivos y salidas distintas. Comparar con `--compare`. El control estricto de paridad está reservado para una misma generación de datos.
