# Cierre de estabilización de FIAGA

[Resultados del piloto](corpus/OLA_8.md) · [Preparación automática](../flujos/PREPARACION_AUTOMATICA.md) · [Citas por ubicación](../rag/CITAS_POR_UBICACION.md)

## Condiciones de despliegue

Para cotejar un extracto institucional, el PDF del manifiesto debe coincidir con un documento y una ubicación activa del catálogo en una raíz de archivo de solo lectura. La carpeta de almacenamiento es independiente del tipo de acto. El cotejo comprueba identidad, tamaño, huellas, pertenencia a la raíz, páginas y rangos literales. La caché tampoco exime de volver a comprobar el registro y los binarios. Ante un fallo se conserva la revisión de procedencia.

Antes de activar el código en un catálogo anterior, cotejar las huellas de los extractos acreditables con `documents`, `document_locations` y `storage_roots`. Una ruta válida en el manifiesto por sí sola es insuficiente.

1. Verificar la ruta, el tamaño, el SHA-256 y el asiento del inventario independiente para cada original faltante. Mantener los localizadores fuera del cotejo.
2. En una copia aislada registrar solo los originales confirmados, con ubicación relativa bajo la raíz existente. Usar una colección de custodia deshabilitada, el carril excluido y `deactivate_missing=False`. Conservar la revisión del extracto. El PDF de custodia queda fuera de la recuperación de contenido.
3. Comprobar que ninguna ubicación previa quedó inactiva y que los originales de custodia carecen de pasajes recuperables. Verificar integridad y regenerar los índices vinculados a la firma del catálogo antes de activar la copia. Mantener una copia anterior operativa, incluidas sus raíces externas.
4. Revalidar las citas, las denegaciones por ámbito, la cobertura y las búsquedas de referencia. El código y las bases de trabajo se distribuyen por separado.

En el corte del piloto faltaba registrar un original de nombramiento. El acta de posesión ya tenía ubicación. De cinco constancias previas, la validación estricta conservó cuatro contra el catálogo intacto. Registrar el original de custodia recuperó la quinta. La reproducción local de las evidencias guardadas mantuvo las citas de cuatro párrafos en tres de seis puntos, todos con verificaciones abiertas. Este ensayo no mide latencia ni respuestas nuevas.

### Reproducir el registro de custodia

Usar una carpeta de trabajo nueva. Identificar el `doc_id` del extracto institucional ya catalogado y comprobar el asiento del manifiesto contra el inventario del archivo. En PowerShell, con las rutas y el identificador definidos para la instalación, ejecutar desde la raíz del proyecto.

```powershell
$copia = Join-Path $trabajo "corpus"
python -m scripts.wave2 snapshot $copia --source $origen
python -m scripts.install_institutional $trabajo --custody-doc $idExtracto --inventory $inventario
python -m scripts.wave2 verify $copia
```

El inventario debe contener `binarios` y `procedencias`. El comando requiere una ubicación de archivo inequívoca y coteja los bytes y las líneas contra el PDF. Rechaza un original ya registrado o un destino activo, enlazado o ya indexado. Se debe observar un alta, cero bajas y cero errores. Si falla, conservar el origen activo e investigar la copia. Completar los pasos 3 y 4 antes de cambiar la configuración. El repositorio contiene el procedimiento y las pruebas sintéticas. Los binarios, las rutas de cada instalación y los catálogos permanecen locales.

## Límites de la redacción parcial

No añadir expresiones regulares o plantillas por petición. Las ampliaciones deben partir de metadatos verificables del catálogo, analizadores compartidos y pruebas con ejemplos y contraejemplos independientes. Mantener el pendiente cuando la evidencia sea ambigua.

- **Contratos.** La familia documental, la posición del bloque y las pistas nominales permiten citar un encabezado como candidato. Una coincidencia de nombre no confirma a las partes ni autoriza la entrega.
- **Actos.** Solo se cita una fecha de efectos explícita que concuerde con el acto y la fecha de corte. El nombramiento y la posesión no prueban la continuidad en el cargo.
- **Normas.** El número de artículo se vincula al título solicitado o a la referencia numerada mediante los analizadores de recuperación. Las discrepancias de número o estado en los metadatos disponibles impiden usar el fragmento.

## Dónde se emplean los 61,71 segundos

Este apartado conserva la medición original. La [comparación posterior de latencia](LATENCIA_IA.md) separa las fases y explica por qué el perfil compacto sigue en pruebas.

La comparación usa las trazas de la misma serie de cinco PQRS y los eventos `sources.assess` de `performance.sqlite`. La duración de `responses.parse` está incluida en la de evaluación. El total acumulado puede incluir trabajo simultáneo con otras fases.

| Caso | Llamadas | Tokens de entrada | Tokens de salida | De ellos, razonamiento | Llamada al modelo (s) | Evaluación (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| AR1 | 1 | 21.380 | 3.920 | 2.647 | 16,59 | 16,99 |
| AR2 | 2 | 35.312 | 2.306 | 1.484 | 14,22 | 14,29 |
| H11 | 1 | 12.659 | 1.853 | 966 | 10,13 | 10,42 |
| H16 | 1 | 15.773 | 2.870 | 1.552 | 15,50 | 16,17 |
| H20 | 1 | 13.868 | 627 | 200 | 3,73 | 3,83 |
| **Total sin redondear por caso** | **6** | **98.992** | **11.576** | **6.849** | **60,17** | **61,71** |

Cada punto requirió una llamada, sin reintentos. El 97,5 % de la evaluación transcurrió en `responses.parse`. Incluye red, espera, generación y tratamiento de la respuesta por el cliente. La preparación del contenido, su serialización previa y los controles posteriores comparten los 1,53 s restantes. La instrumentación actual no separa esos componentes. La entrada bajó de 173.968 a 98.992 tokens frente a 7D, un 43,1 %, mientras la duración de la evaluación bajó un 7,4 %. El modelo informó 44.845 tokens de entrada en caché. Dos puntos, AR1 y H16, concentran el 53,7 % del tiempo. Con seis observaciones no se puede atribuir el coste a una sola causa.

**Siguiente decisión tras la integración.** Comparar la evaluación actual con una salida estructurada que suprima explicaciones repetidas. Conservar todos los requisitos, referencias de líneas, contradicciones y verificaciones. Medir por separado la preparación, la llamada, los tokens de razonamiento, la salida visible y la validación. Exigir las mismas citas válidas y cobertura antes de adoptar un cambio.

Llegar a 45 s de evaluación ahorraría como máximo 16,71 s de los 27,84 s necesarios para llegar a 40 s de media por PQRS. El preanálisis acumuló 23,88 s dentro de los 64,42 s de ingreso y clasificación. Conviene medir también su contribución al tiempo de espera efectivo.

Reservar de tres a cinco PQRS inéditas para la prueba ciega. Incluir agregación real de Excel, ampliación dirigida a una segunda o tercera ronda y consulta interna con carga de respaldo y recálculo del punto. Registrar qué flujos se activaron, contrastar cada respuesta con evidencia esperada y distinguir parciales de respuestas completas. Para OnBase y una posible API de OTRS, mantener la importación incremental separada del cotejo y la redacción.
