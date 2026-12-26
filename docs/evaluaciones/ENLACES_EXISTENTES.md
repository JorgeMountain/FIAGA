# Auditoría de los enlaces existentes de FIAGA

**26 de diciembre de 2026 · Fase A acotada · Base de código `da6736a`**

**Decisión recomendada.** Mantener por ahora el límite de recuperación vigente. Los índices contienen 146 claves que superan los 32 documentos. Con el año disponible se podrían acotar algunos grupos, pero faltan pruebas de que mejoren las respuestas sin introducir cruces erróneos. No se creó un índice ni se cambió el buscador.

## Qué se contó

El diagnóstico lee las estructuras existentes del corpus en custodia. Las cifras corresponden al inventario global. Los permisos de una petición pueden reducir los documentos que FIAGA puede consultar. Un localizador apunta a un posible respaldo y requiere cotejar el original antes de citarlo.

| Estructura | Resultado |
| --- | --- |
| `dossiers` y `document_dossiers` en `corpus_master.sqlite` | 7.903 expedientes. 2.244 contienen al menos dos documentos distintos, contando una sola vez cada documento aunque tenga varios roles. |
| `wave3_links` en el mismo catálogo | 31.118 filas en 29.594 documentos. 1.504 documentos tienen referencias de varios tipos. |
| `document_links.sqlite` | 38.255 localizadores en 32.002 documentos. 4.110 documentos tienen dos o más referencias y 2.934 contienen varios tipos. Las 198 filas de SECOP corresponden a 58 identificadores distintos. No hay filas de tipo `message`. |
| `sap_links.sqlite` | 1.074.429 enlaces a 577.501 registros de evidencia en 3.730 documentos, con 572.997 registros tabulares y 4.504 documentales. Hay 2.881 registros marcados para revisión y cero enlaces sin fila de evidencia. |

Las estructuras se solapan. Sumar sus recuentos duplicaría documentos. La presencia de dos identificadores en un documento no demuestra que designen el mismo contrato. La integridad de un enlace SAP tampoco demuestra que se efectuó un giro.

## Referencias con más de 32 documentos

En [el lector de enlaces](../../src/pqrs_claro/document_links.py), `_read_links` consulta hasta 33 filas por clave y omite la clave completa cuando encuentra la fila 33. El límite precede a la autorización de documentos y al cotejo de fechas y texto. La unidad es una combinación de tipo, referencia y documento. Las 146 claves concentran 24.795 filas, un 64,8 % de los localizadores. Los mismos documentos pueden figurar bajo varias claves. Este porcentaje no mide preguntas afectadas ni documentos perdidos por otras vías de búsqueda.

| Tipo | Claves masivas | Filas | Filas con año | Filas con rol específico | Claves con algún grupo viable por año | Por rol |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Código | 100 | 16.482 | 2.851 | 1.008 | 22 | 7 |
| Acto | 36 | 7.112 | 6.190 | 2.630 | 26 | 10 |
| Contrato o pedido | 10 | 1.201 | 444 | 303 | 3 | 0 |
| **Total** | **146** | **24.795** | **9.485** | **3.941** | **51** | **17** |

**Simulación conservadora.** Para cada clave se agrupó por separado por cada año y cada rol observados. En cada grupo se sumaron todas las filas de esa clave que carecían del dato usado como filtro. Un grupo se consideró viable solo si quedó entre 1 y 32 documentos. El cálculo evalúa el tamaño de conjuntos hipotéticos, sin usar el texto de peticiones ni seleccionar resultados.

- **Año.** Se usó `documents.year`. Ninguna de estas 24.795 filas tiene `documents.doc_date` informado. El año del documento puede diferir del año del acto que cita o del ejercicio solicitado. De 560 grupos por año, 251 quedaron dentro del límite. Se reparten entre 51 claves.
- **Rol.** Se tomaron los roles de `document_dossiers` y los de `wave3_links` con `trusted=1` y huella coincidente. Se excluyó el rol genérico `soporte`. La ausencia de un rol específico único se trató como dato desconocido. De 390 grupos por rol, 46 quedaron dentro del límite. Se reparten entre 17 claves. El rol describe el documento y puede corresponder a otro expediente.
- **Alcance.** Las columnas de viabilidad se solapan y no deben sumarse. El cálculo excluye filas sin documento coincidente, con huella distinta, versión antigua o sustituida, de casos particulares o de otra vía de recuperación. En esta ejecución ninguna fila masiva cayó en esas exclusiones. La simulación no valida permisos de una petición concreta, vigencia material ni líneas originales.

## Propuesta de ensayo posterior

Probar primero referencias de actos con año explícito del documento buscado. Mantener las filas de año desconocido. El rol puede ayudar a ordenar candidatos, aunque en contratos ninguna de las diez claves masivas se redujo al límite con el rol por sí solo. Si el grupo sigue siendo demasiado grande, conservar la abstención del localizador y las búsquedas textual y vectorial. Evitar elegir arbitrariamente los primeros 32 documentos.

Antes de activar cualquier cambio, comparar en paralelo con la versión actual usando los mismos permisos, fecha de corte y presupuesto. Verificar el original, la huella, la vigencia y las líneas en cada salto. Conservar las 95 referencias entre los diez primeros resultados del [banco de 73 consultas](EVIDENCIA_ESTABLE.md), sin cruces de contratos, fugas de alcance ni pérdidas de citas. Medir también el p95 local y las respuestas completas en preguntas con evidencia anotada que realmente dependan de estas claves. Una reducción del número de candidatos por sí sola no acredita una mejora.

## Reproducción

Ejecutar [la auditoría](../../scripts/audit_existing_links.py) sobre una generación sin escrituras activas, desde el entorno de FIAGA. La salida es JSON agregado por consola. No contiene rutas del corpus, referencias individuales, identificadores documentales, valores de pagos ni texto de las fuentes.

```powershell
python -m scripts.audit_existing_links --corpus $corpus
python -m pytest -q tests/test_audit_existing_links.py
```

El programa abre las tres bases con `mode=ro&immutable=1`, activa `query_only` y usa memoria para operaciones temporales. Rechaza archivos WAL o diarios con contenido, comprueba versiones y firma de generación de los dos índices auxiliares y contrasta los archivos antes y después. Estas comprobaciones requieren una copia estable. No se deben retirar ni vaciar diarios para ejecutar la auditoría.
