# Respaldos de OnBase y OTRS por expediente

La preparación de FIAGA puede incorporar PDF de un pedido de OnBase y mensajes o anexos de un ticket de OTRS desde carpetas locales. El administrador establece el vínculo una vez para cada versión confirmada de las peticiones. FIAGA revisa las novedades al preparar el expediente o recalcular la petición vinculada. La aplicación no inicia sesión en los portales ni descarga correos por su cuenta.

## Vincular una carpeta

Usa una carpeta local directa, por ejemplo `D:\FIAGA\entradas\mesa`. FIAGA comprueba el directorio de exportación y todos sus directorios superiores. En Windows rechaza cualquier componente marcado como punto de reanálisis (`FILE_ATTRIBUTE_REPARSE_POINT`), incluidas las uniones de directorios (`junctions`) y los enlaces simbólicos. Algunas configuraciones de OneDrive o Google Drive también usan esta marca. Si la ruta sincronizada se rechaza, descarga y copia el lote completo en una carpeta local sin redirecciones, conservando la estructura y los originales. Vuelve a verificarlo antes de vincularlo.

1. Identifica la instalación mediante `PQRS_CLARO_DATA_DIR`. Usa el identificador interno del expediente y el de la petición confirmada. Comprueba la correspondencia documental con la referencia y el permiso para usar **todo** el pedido o ticket en ese expediente. La carpeta debe estar bajo control institucional. Un archivo nuevo de la misma referencia se podrá incorporar en la siguiente preparación.
2. Desde la raíz del proyecto y con su entorno Python, revisa un lote. El ejemplo utiliza valores ficticios. El parámetro `--instance` distingue instalaciones del mismo sistema.

   ```powershell
   $entrada = @(
       "--case", "id-interno-del-expediente", "--request", "P1",
       "--system", "otrs", "--instance", "mesa",
       "--reference", "417", "--export", "C:\FIAGA\entradas\mesa"
   )
   python -m scripts.link_external_feed @entrada
   ```

3. Revisa los conteos, la huella del manifiesto y las filas ignoradas. Si corresponde, ejecuta `python -m scripts.link_external_feed @entrada --bind`. Para OnBase usa `--system onbase`, la instancia correspondiente y el pedido de diez dígitos en `--reference`. El registro valida los originales y deja el vínculo local. La publicación ocurre en la siguiente preparación.
4. En FIAGA inicia la preparación o el recálculo. Comprueba `external_inputs` en el estado de preparación y las fuentes disponibles. Una repetición del lote debería dar `published = 0`. Si ya existe una preparación terminada, vuelve a iniciarla para comprobar la carpeta. Abrir una vista o reintentar solo los errores de análisis no revisa la carpeta.
5. Para suspender el vínculo usa `python -m scripts.link_external_feed @entrada --unbind` con los mismos argumentos. Se conserva su registro inactivo y la evidencia previa. Si cambiaron las peticiones o la ruta, desactiva la configuración anterior y comprueba de nuevo el alcance antes de vincular la nueva.

Si dos administradores ejecutan `--bind` al mismo tiempo para la misma petición, sistema, instancia y referencia, se conserva el primer vínculo publicado. La segunda operación termina correctamente si el vínculo coincide por completo. Si difieren la ruta o la versión, FIAGA informa del conflicto y conserva la configuración existente.

Los originales se almacenan en la biblioteca privada del **expediente**. El punto indica cuándo revisar la entrada. Las demás peticiones del mismo expediente pueden utilizar sus fuentes según pertinencia. Los documentos no se agregan al corpus institucional. La incorporación no aprueba el borrador, no prueba por sí sola la identidad de un contrato y no implica que se haya remitido un anexo. Los pasajes seleccionados siguen el tratamiento normal de los [proveedores de IA](../agentes/AGENTES.md).

## Formato de los lotes

Cada carpeta contiene un manifiesto JSONL en UTF-8 con un objeto por línea. Usa una sola versión positiva por identidad en el lote. `version` vale 1 si se omite. Calcula `sha256` en minúsculas sobre los bytes originales. Si se declara `case_id`, debe coincidir. Las rutas son relativas al directorio del manifiesto, sin enlaces ni redirecciones.

| Sistema | Manifiesto | Datos de cada fila |
| --- | --- | --- |
| OnBase | `documentos.jsonl` | `pedido` como texto de diez dígitos, `codigo`, `formato` igual a `PDF` o `PDF/A`, `sha256`. Se recomienda `document_id` estable y `path` al PDF. Sin ID, se distingue por código, documento y folio dentro del pedido. Sin ruta, se busca el PDF por huella. |
| OTRS | `articulos.jsonl` | `ticket_id`, `article_id`, `sha256` y una sola opción entre `path` a un TXT o `body` con el texto literal en UTF-8. La lista opcional `attachments` lleva `attachment_id`, `path` y `sha256` por adjunto. Se permiten PDF, TXT, DOCX e imágenes compatibles. |

Ejemplo reproducible de un artículo de prueba sin adjuntos. El cuerpo tiene tres caracteres, sin salto de línea.

```json
{"ticket_id":"417","article_id":"5","version":1,"body":"abc","sha256":"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}
```

Una corrección requiere incrementar la versión del artículo y volver a incluir todos sus adjuntos. Las versiones antiguas se cuentan como obsoletas. Una huella distinta con la misma versión, un adjunto faltante o una referencia ausente detienen la preparación. Corrige la exportación y vuelve a preparar. Se valida cada manifiesto antes de publicar. El lote de cada referencia se almacena en una sola transacción. Si falla otra referencia, las publicaciones anteriores se conservan y el reintento reconoce sus versiones.

Se admiten hasta ocho vínculos por expediente, 10.000 filas y 8 MiB por manifiesto, 64 originales y 64 MiB por referencia, sujetos al límite individual de la biblioteca. Para auditar coincidencias de OnBase con el corpus general se mantiene el [procedimiento de conciliación](../bases-de-datos/CONSOLIDACION_RAICES.md#entradas-incrementales).
