# Guía numérica y reparación selectiva con Luna

**Recomendación. Mantener el piloto desactivado.** En esta ronda, la cobertura por criterio bajó del 44,71 % al 43,27 % y ambas versiones superaron el control con texto en 7 de 27 solicitudes. El tiempo total subió un 5,4 % y los tokens aumentaron un 5,0 %. La mediana por escrito bajó un 9,0 %. La muestra no permite atribuir una mejora estable a estos cambios.

## Alcance del piloto

FIAGA dispone de una opción experimental para revisar las cifras y ajustar borradores en la etapa de redacción. Se activa con `PQRS_CLARO_NUMERIC_REVIEW=1` en el entorno o en `.env.local`. El valor predeterminado es `0`. Para volver al comportamiento anterior, use `0` y reinicie el servicio. No se requiere reconstruir el índice. El cambio separa las huellas de borradores y puntos de reanudación. Al cambiar la opción, revise el estado de los borradores antes de regenerarlos.

- **Plan.** Cuando el lector aporta localizaciones, cada cita de unidad y de detalle debe caber en un único intervalo autorizado de su propia fuente. Se comprueban las posiciones antes de copiar el texto. Si falla, se permite el único reintento del contrato existente.
- **Comprobación.** La guía localiza importes, fechas, porcentajes y otros valores completos en los pasajes que puede usar ese enunciado. Conserva las coincidencias múltiples y distingue un valor ausente. No concede validez por coincidencia, no añade documentos y mantiene los controles de atribución.
- **Reparación.** La ayuda localiza las incidencias por enunciado y señala detalles obligatorios que ya aparecen en el párrafo y en sus propios pasajes. Se mantienen las restricciones sobre párrafos, referencias y pendientes. El modelo sigue teniendo un único intento de ajuste. Si cambia el borrador, se vuelve a comprobar.
- **Pérdida de cobertura.** Si un requisito, unidad o detalle antes contestado desaparece de los controles, queda omitido o pasa a fuera de alcance, se recuperan juntos el texto y el dictamen anteriores. La traza conserva `coverage_regression` y los identificadores afectados. Un pendiente explícito sigue sujeto a su propia validación.

## Qué se comparó

Se tomó como referencia una extracción independiente de `eb9c1a5`. En ambas condiciones se ejecutó el grafo de borradores de FIAGA en memoria con `gpt-6-luna`, servicio estándar y hasta tres solicitudes simultáneas por escrito. Se generaron de nuevo el plan, el texto y los controles, incluidos los reintentos y los ajustes que decidió el grafo. Se mantuvieron el orden de los casos y la misma entrada por solicitud. Cada condición se ejecutó una vez, primero la referencia y luego el piloto.

La muestra local contiene cuatro históricos desidentificados y tres simulaciones con anexos. Son los siete escritos del laboratorio, con 27 solicitudes y 52 criterios utilizados previamente. El plan privado de las cinco PQRS del [piloto institucional](PQRS_VINCULOS_Y_RONDAS.md) y los cuatro PDF mencionados para el PR 34 no estaban disponibles. Esta prueba mide la redacción sobre evidencia fija. No incluye el tiempo ni el consumo de ingreso, búsqueda o lectura de fuentes, ni una evaluación del flujo de producción.

Se reutilizaron 26 lecturas anteriores de FIAGA. En S03-P2, Luna repitió un fragmento y el lector rechazó la nueva selección tras su reintento. Se usó para ambas condiciones la lectura de Luna conservada en el laboratorio de Folio. Se verificó que la solicitud y los 14 candidatos eran idénticos y que coincidían el documento, su versión, el texto y la ubicación de los dos soportes de caso. La lectura fallida consumió 49.844 tokens en dos llamadas, registrados aparte. Los controles de ámbito y las huellas de las entradas se comprobaron para las 27 solicitudes. Ninguna respuesta se aprobó ni se envió.

## Resultado conjunto

| Indicador | Anterior | Piloto |
| --- | ---: | ---: |
| Cobertura del escrito | 23,25/52 | 22,5/52 |
| Solicitudes con texto | 16/27 | 16/27 |
| Con texto y control superado antes de reparar | 4/27 | 2/27 |
| Con texto y control superado al finalizar | 7/27 | 7/27 |
| Párrafos con alguna cita | 29/29 | 25/25 |
| Intentos de reparación | 12 | 14 |
| Retornos al borrador por pérdida de cobertura | 0 | 1 |
| Incidencias de cifras fuera de líneas | 4 | 2 |
| Errores de procesamiento | 0 | 0 |
| Pendientes registrados | 111 | 111 |
| Tiempo total, siete escritos | 532,8 s | 561,5 s |
| Mediana por escrito | 92,2 s | 83,9 s |
| Llamadas al proveedor | 73 | 76 |
| Tokens de entrada | 2.040.936 | 2.139.246 |
| Entrada en caché, incluida arriba | 536.754 | 908.900 |
| Tokens de salida | 128.823 | 138.600 |
| Tokens totales | 2.169.759 | 2.277.846 |
| Media de tokens por escrito | 309.966 | 325.407 |

Las 11 solicitudes sin soportes quedaron sin texto en ambas versiones y no consumieron tokens de redacción. El control pasó de fallido a superado en cinco solicitudes y cambió en sentido inverso en otras cinco. El total de controles superados se mantuvo, aunque cambiaron los puntos que los superaron. Tampoco hubo una reducción general de tiempos. Solo uno de los seis escritos con llamadas al modelo terminó antes en el piloto.

## Cómo se evaluó la calidad

Dos revisores de IA que no conocían qué versión era cada respuesta calificaron por separado los textos. Se les mostraron la misma petición, referencias y rúbrica. Por escrito se asignó al azar el orden A/B y se ocultaron el modelo, los controles y la duración. La revisión es una estimación sobre una muestra pequeña y conocida, sin validación humana independiente.

Cada criterio recibió 1 punto por respuesta completa, 0,5 por cobertura parcial sin un error central y 0 por omisión, contradicción o inseguridad en lo esencial. Se promediaron las notas de los dos revisores. No se dio crédito al contenido que figuraba solo en las fuentes o en las preguntas. Los criterios se evalúan sobre el conjunto de la respuesta, mientras que el control interno revisa cada solicitud de manera individual.

La referencia obtuvo 23 y 23,5 puntos de los dos revisores, con acuerdo exacto en 51 de 52 criterios. El piloto obtuvo 22,5 puntos de ambos, con acuerdo en 52. Frente a la referencia, mejoraron 4 criterios, empeoraron 5 y no cambiaron 43. Si cada escrito pesa lo mismo, la media de cobertura fue 48,41 % en ambas versiones. No hubo comprobación externa de la vigencia de las normas citadas.

## Resultados por escrito

Cada celda muestra la referencia seguida del piloto. Los históricos aparecen en el mismo orden del banco local.

| Escrito | Criterios cubiertos | Puntos con texto y control superado | Tiempo | Tokens |
| --- | ---: | ---: | ---: | ---: |
| Histórico 1 | 0 → 0 de 4 | 0 → 0 de 2 | 0,04 → 0,04 s | 0 → 0 |
| Histórico 2 | 2,5 → 3 de 9 | 2 → 3 de 9 | 113,84 → 126,44 s | 683.427 → 646.817 |
| Histórico 3 | 3,25 → 3,5 de 9 | 1 → 0 de 2 | 119,32 → 119,52 s | 315.197 → 390.293 |
| Histórico 4 | 2 → 0 de 12 | 0 → 1 de 5 | 92,18 → 68,45 s | 186.557 → 178.030 |
| Matrícula | 4,5 → 5 de 6 | 1 → 1 de 3 | 59,28 → 60,76 s | 332.473 → 340.054 |
| Subsanación | 6 → 6 de 6 | 1 → 2 de 3 | 96,58 → 102,34 s | 330.364 → 333.141 |
| Copias y entrega | 5 → 5 de 6 | 2 → 0 de 3 | 51,61 → 83,91 s | 321.741 → 389.511 |

## Qué ocurrió con las cifras

En una comprobación local adicional se generaron los contextos de revisión de los 16 borradores anteriores con ambos ajustes, sin llamadas a Luna. Los campos previos se conservaron íntegros. La guía anotó 38 valores en 26 enunciados de 14 borradores. Cinco valores no tenían coincidencia en los pasajes autorizados.

En dos de los cuatro puntos con una incidencia numérica inicial, la nueva respuesta dejó de incluir los valores cuestionados. En los otros dos persistió la incidencia. En uno de estos últimos había una coincidencia en el conjunto disponible, pero el cotejo seguía sin respaldar el valor con las líneas seleccionadas. Una ubicación numérica por sí sola no acredita el hecho.

El cuarto histórico ilustra el riesgo de interpretar un control superado como una respuesta completa. El nuevo borrador expuso una regla general de acceso a documentos, pero no se pronunció sobre el estudio solicitado ni sobre la alternativa de certificar su inexistencia. La petición recibió 0 de 12 puntos frente a 2 de 12 en la referencia. La omisión ya existía en el nuevo texto antes del ajuste de citas. La protección contra pérdidas en la reparación solo puede conservar contenido incluido en el borrador y cotejado previamente.

En el piloto se registró al menos una guía numérica en 15 de las 16 solicitudes con texto. Se anexó la ayuda selectiva a las 14 llamadas de reparación. En una simulación, el cotejo posterior detectó la pérdida de un requisito y una unidad. Se mantuvo el borrador previo pendiente de revisión. No se alcanzó el reintento por rango inválido del plan en esta ronda del piloto. Esa protección se verificó con pruebas controladas.

## Tiempos y tokens por etapa

| Etapa | Llamadas | Segundos acumulados de API | Tokens |
| --- | ---: | ---: | ---: |
| Plan | 17 → 16 | 277,5 → 289,7 | 482.884 → 454.136 |
| Texto | 16 → 16 | 162,4 → 133,0 | 435.986 → 432.459 |
| Comprobación y nueva comprobación | 28 → 30 | 467,5 → 571,4 | 914.766 → 991.637 |
| Reparación | 12 → 14 | 61,8 → 83,3 | 336.123 → 399.614 |

Los segundos por etapa suman la duración de las llamadas HTTP, que pueden coincidir en el tiempo. La duración por escrito se tomó con reloj de pared. Los tokens totales suman entrada y salida, con la caché ya incluida en la entrada y el razonamiento en la salida. El uso de ambas ejecuciones más el intento compartido de lectura fue de 4.497.449 tokens.

Las huellas de las 16 primeras peticiones de planificación a Luna fueron idénticas entre versiones. Ninguno de los 16 planes generados fue idéntico. También cambió el volumen de entrada en caché. Con una sola ejecución por versión, la variación del modelo, el orden y la caché pueden influir en las diferencias. Para aislar la reparación, el siguiente ensayo debería entregar a ambas variantes el mismo plan, borrador inicial y dictamen, y revisar la conservación de cada inciso.

## Validación local

Pasaron 1.009 pruebas de 33 módulos, con un aviso de obsolescencia de Starlette. Las pruebas específicas se pueden ejecutar sin llamadas externas en el entorno de desarrollo de FIAGA.

```powershell
python -m pytest -q tests/test_numeric_guide.py tests/test_numeric_review_integration.py tests/test_selective_repair.py
```

Los datos de los expedientes, los borradores, las trazas de proveedor y las fichas de evaluación permanecen fuera del repositorio.
