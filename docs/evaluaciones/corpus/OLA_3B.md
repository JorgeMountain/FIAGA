# FIAGA · Ola 3B

## Preparación de una petición

Al preparar un listado contractual que incluye giros y cuenta con matriz e inventario SECOP II, FIAGA revisa los expedientes y las exportaciones contables disponibles en el alcance de esa petición. En la interfaz, **Cobertura por campo** reúne los cotejos, las diferencias y las verificaciones pendientes. La autorización del Archivo general se conserva por expediente. Recalcular una petición actualiza su resultado. Publicar un índice no modifica oficios ni anexos guardados.

- El identificador oficial acepta puntos y guiones bajos. Solo una coincidencia inequívoca en el texto del original permite enlazarlo. Una ficha pendiente de clasificación se conserva aparte. Para citar una fecha de inicio se comprueban referencia, día, huella y los dos pasajes del mismo original. El acta de inicio requiere su propio respaldo.
- La remisión a un tercero se coteja con las filas de contrato y pago indicadas. Deben coincidir proyecto, código de contrato, registro presupuestal y fila de origen. Se usa para localizar movimientos. Un egreso del proyecto puede corresponder a un tercero.
- El [cruce financiero](../../integraciones/CRUCE_SAP_SECOP.md) separa referencias, documentos y años, números de comprobante, fechas, beneficiarios, anticipos, anulaciones, devoluciones y reversos. Una solicitud, factura, orden de pago, ingreso o saldo pendiente de reintegro no demuestra un giro efectivo. FIAGA evita sumar referencias, contar dos veces un documento o imputar al contratista los pagos de otros beneficiarios.
- Para el detalle del convenio, la matriz aporta recuentos por parte y campo sobre las filas fechadas dentro del periodo. Se distinguen los importes cero de los campos vacíos. La cobertura de las dos partes exige datos en la misma fila. La comprobación del borrador reconstruye los indicadores desde la fuente.
- Los cálculos se reutilizan en memoria durante un máximo de tres minutos. La clave distingue versión del corpus, expediente, entrada, colecciones, matriz e inventario. Un cambio de archivo invalida la entrada correspondiente. Los pasajes elegidos se vuelven a comprobar antes de citarlos. La lectura del expediente corre en paralelo con el cruce contable.

## Reconstrucción en una carpeta privada

El flujo parte de la [Ola 3A](OLA_3A_RAG.md) y la [recuperación financiera](RECUPERACION_FINANCIERA.md). Se necesita el inventario de procedencias compatible de la Ola 2, el espejo, PostgreSQL local para la primera auditoría, el entorno de FIAGA y el conversor de Office. Mantener los directorios de derivados usados por generaciones anteriores. El inventario de la auditoría y el inventario de procedencias de la Ola 2 tienen esquemas diferentes.

Ejemplo para una copia nueva del corpus anterior, desde la raíz del repositorio. Revisar los resultados de cada comando y detener el proceso si falla un control. Usar una carpeta nueva para cada intento.

```powershell
$run = './scripts/dev-python.ps1'
$src = 'D:/fiaga_ola3_recovery/corpus'
$work = 'D:/fiaga_ola3b_reproduccion'
$stage = "$work/corpus"
$inventory = 'D:/fiaga_ola2/archivo.sqlite'
$office = 'D:/fiaga_ola2/conversion/tools/lo/program'
& $run -m scripts.wave3b_audit --corpus $src --output "$work/audit"
& $run scripts/wave2.py snapshot $stage --source $src
& $run -m scripts.wave3b_archive select $stage $inventory
& $run -m scripts.wave3b_archive prepare $stage $inventory
& $run -m scripts.wave3b_archive treasury $stage $inventory
& $run scripts/wave2.py native $stage
& $run -m scripts.wave3b_extract convert $stage --program $office
& $run -m scripts.wave3b_extract plan $stage
& $run -m scripts.wave3b_extract ocr $stage --workers 5
& $run -m scripts.wave3b_extract merge $stage
& $run -m scripts.wave3b_review $stage
```

La búsqueda complementaria de Tesorería usa `scripts.wave3b_treasury` con un inventario local, las referencias y los proyectos obtenidos del cruce. Una coincidencia numérica es una pista. Validar cada extracto contra su original y documentar su procedencia. Si existen extractos revisados adicionales, se incorporan antes de reconstruir los vínculos. La prueba R01 usó tres informes mediante la siguiente instrucción.

```powershell
& $run -m scripts.wave3b_projections $stage 'D:/fiaga_ola3b/treasury/projections/manifest.json' $inventory
```

## Verificación y comparación

```powershell
& $run -m scripts.wave3_dossiers $stage
& $run -m pqrs_claro.sap_index $stage
& $run scripts/wave2.py verify $stage
& $run scripts/wave2.py vectors $stage
& $run -m scripts.wave3b_audit --corpus $stage --reuse "$work/audit" --output "$work/audit_post"
$prev = 'tmp/fiaga-verificacion-real/ia507-d7381fe1'
$base = 'D:/fiaga_sap/metrics/despues'
& $run -m scripts.financial_eval --previous $prev --corpus $stage --stage initial --output "$work/metrics/despues"
& $run -m scripts.financial_eval --previous $prev --corpus $stage --stage local --baseline $base --output "$work/metrics/despues"
```

La generación de vectores requiere el archivo de verificación terminado. Comprobar las bases SQLite, la normativa, la versión del índice de SAP, las huellas de los derivados, las citas y la estabilidad de los anexos. El cotejo posterior reutiliza el inventario físico tomado al inicio. Si el espejo ha cambiado, repetir la auditoría completa. Los resultados de una PQRS no estiman la precisión del conjunto de PQRS.

Para publicar, cambiar únicamente `PQRS_CLARO_CORPUS_DIR` en la configuración local y reiniciar el servicio con el mismo entorno y puerto cuando esté inactivo. Comprobar `/recorrido-status` y `/api/config`. Para revertir, restaurar la ruta de la generación anterior y reiniciar. Los archivos locales, matrices, informes de la PQRS y extractos permanecen fuera del repositorio.
