# FIAGA · Cruce de SAP, SECOP II y Tesorería

El cruce usa la constancia de SECOP II y las exportaciones contables disponibles en el corpus local. Las consultas de listados con una matriz y un campo de giro lo activan dentro de la preparación de la petición. El alcance de cada búsqueda se conserva. Los originales de contabilidad permanecen en la colección de origen. No se requiere una conexión en vivo a SAP.

## Cómo se lee el resultado

**Cobertura por campo** muestra proyectos, claves SAP, documentos de pago, números de comprobante y sus fechas. Un código puede aparecer en campos distintos. Se cuentan las referencias por tipo, código y ejercicio cuando consta. Los documentos de pago se distinguen por código y ejercicio y los números de comprobante por contrato y número. Los recuentos se solapan. No se deben sumar ni tratar como giros únicos.

El cruce comprueba la huella de la constancia y exige un contrato incluido, con ID oficial único, fila del periodo y sin discrepancias pendientes con SECOP. Puede partir de una relación explícita entre identificadores en una fila o pasaje o de las hojas de la matriz que señalan la misma fila y referencia. Una referencia de contrato, un importe o un nombre aislado no permiten asignar una transacción.

Para seguir el vínculo, FIAGA vuelve a leer las filas y pasajes autorizados y revisa la huella del original. Se descartan asociaciones ambiguas y se distingue la orden de pedido de la referencia SAP, el documento de pago y el comprobante. El enlace por documento considera su tipo y ejercicio y descarta proyectos contradictorios. Un proyecto puede financiar pagos a terceros.

Una fila de egreso con número de comprobante localiza un asiento. Se distingue la fecha contable de la de pago. Las fechas se contrastan con el periodo solicitado y, por separado, con las fechas de ejecución disponibles en SECOP. Un asiento posterior al cierre puede requerir conciliación. Para identificar un soporte de giro directo se exigen, entre otros datos, un vínculo de contrato o pedido sin ambigüedad, emisor, pago efectuado, comprobante, fecha e importe positivo. El flujo conserva la revisión y no añade importes a los totales de la matriz.

El borrador puede incluir un ejemplo con las citas de las hojas del mismo libro, el inventario y las filas de contabilidad. Cuando coinciden únicamente por proyecto, una orden y un egreso se describen por separado. Las filas auxiliares no autorizan adjuntar el libro de contabilidad y se respeta el límite de soportes del borrador.

## Generación del índice

Conservar el corpus de [recuperación financiera](../evaluaciones/corpus/RECUPERACION_FINANCIERA.md) en una carpeta local con acceso restringido. El índice auxiliar contiene identificadores contables. La construcción lee los documentos y hojas catalogados, verifica la integridad del índice, comprueba que no cambió el corpus y sustituye el archivo de forma atómica. Los datos originales y el índice de vectores se conservan.

```powershell
$run = './scripts/dev-python.ps1'
$corpus = 'D:/fiaga_ola3_recovery/corpus'
& $run -m pqrs_claro.sap_index $corpus
```

Repetir la construcción al publicar un corpus nuevo o cambiar las reglas de extracción. El archivo `sap_links.sqlite` contiene la versión y la huella del corpus. Si falta o está desactualizado, la búsqueda anterior conserva los resultados de la matriz y SECOP sin atribuirles datos del índice. Tras desplegar el código, comprobar el estado de FIAGA y preparar de nuevo la petición para ver la cobertura.

## Comparación local

Se necesitan la PQRS de prueba, su inventario congelado y la medición base. Usar una carpeta privada nueva. Se miden tres repeticiones por punto para la consulta inicial del piloto y el recorrido local con seis y siete colecciones. El séptimo permiso solo se añade en una copia temporal. Las comprobaciones de los nuevos pasajes y los anexos se completan fuera del tramo medido.

```powershell
$prev = 'tmp/fiaga-verificacion-real/ia507-d7381fe1'
$baseline = 'D:/fiaga_ola3_recovery/metrics/despues'
$dest = 'D:/fiaga_sap/medicion_nueva'
& $run -m scripts.financial_eval --previous $prev --corpus $corpus --stage initial --output $dest
& $run -m scripts.financial_eval --previous $prev --corpus $corpus --stage local --baseline $baseline --output $dest
```

Los ensayos no incluyen la latencia de consultas en vivo a SECOP, de generación remota o de la interfaz. Para revertir la integración se puede retirar el índice auxiliar del directorio del corpus y recalcular la petición. La reversión no cambia documentos ni borradores ya guardados.
