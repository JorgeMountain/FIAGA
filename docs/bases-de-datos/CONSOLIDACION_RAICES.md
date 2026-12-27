# Consolidación de las raíces derivadas del corpus

**Estado actual.** La [herramienta de preparación](../../scripts/consolidate_roots.py) dispone de un diagnóstico de solo lectura. En la instalación real solo se consultaron los metadatos y los dos manifiestos institucionales. La copia, su verificación física y el cambio de servicio siguen pendientes. Las pruebas de escritura se hicieron sobre datos ficticios. Se mantienen el [modelo del catálogo](MODELO.md) y los controles del [cierre de estabilización](../evaluaciones/CIERRE_ESTABILIZACION.md).

## Diagnóstico de solo lectura

Desde el entorno Python de FIAGA, ejecutar la simulación con un nombre nuevo para la generación propuesta. La base es el directorio que contiene las carpetas históricas. Si se omite, se usa `D:/`.

```powershell
$base = 'D:/'
$id = 'revision01'
$plan = python -m scripts.consolidate_roots --dry-run --base $base --generation $id
if ($LASTEXITCODE -ne 0) { throw "Revisar el origen antes de continuar." }
$plan | ConvertFrom-Json
```

El diagnóstico no crea carpetas, informes, registros SQLite ni índices. Las conexiones se abren con `mode=ro&immutable=1` y `query_only=ON`. Se exige un origen estable sin diarios pendientes. El script comprueba el corte del catálogo, las raíces, los tamaños declarados, las rutas relativas, los manifiestos y el predicado de procedencia financiera. `physical_check=false` indica que sigue pendiente leer y cotejar los archivos individuales. La salida incluye la firma del origen (`source_stamp`), los recuentos y el espacio libre.

El diagnóstico exige que la familia documental corresponda a la raíz y al ámbito registrado. En `archivo_7d_actos` se espera un nombramiento y 97 localizadores. En `archivo_8_posesiones` se espera un acta de posesión. Para ambos manifiestos se cotejan nombre, SHA-256 y ámbito con el catálogo. La raíz normativa requiere una norma y las otras cinco raíces derivadas requieren extractos financieros. El cotejo físico selecciona los actos y la norma por raíz, vuelve a validar la familia y excluye los localizadores como prueba documental.

La simulación del 26 de diciembre de 2026 confirmó las cifras del inventario. El mínimo de **7.255.667.400 bytes** suma las cuatro bases, los derivados por ubicación y los dos manifiestos. Hay que reservar espacio adicional para asignación en disco, controles, índices, temporales y respaldo.

### Modos disponibles para una operación futura

Cuando se autorice preparar una candidata, registrar la firma revisada del diagnóstico y el mismo identificador. No automatizar esta fase a continuación de la simulación. La herramienta solo escribe en una generación nueva y en su resumen externo. El modo de verificación relee la copia y el origen sin cambiarlos.

```powershell
python -m scripts.consolidate_roots --prepare --base $base --generation $id --expected-stamp $firmaRevisada
if ($LASTEXITCODE -ne 0) { throw "Conservar la candidata incompleta para revisión." }
python -m scripts.consolidate_roots --verify --base $base --generation $id
if ($LASTEXITCODE -ne 0) { throw "Mantener el corpus anterior." }
```

El proceso prepara las cuatro bases y las ocho raíces según los pasos de abajo. Reproduce la procedencia financiera, el cotejo de los extractos institucionales con los PDF de custodia y la comprobación de edición de la norma. Compara los esquemas y el contenido de las tablas con el origen, incluidas las ubicaciones que se conservan. Las rutas de control privadas son `control/ubicaciones.jsonl`, `control/sin_asiento.jsonl`, `control/resumen.json` y `generaciones/<id>.json`. Los dos resúmenes deben coincidir con el inventario reconstruido. Un fallo deja los archivos creados en su sitio. Se requiere un identificador nuevo para otro intento.

Ejecutar `--verify` antes de abrir la candidata con FIAGA o reconstruir sus índices. Dentro de `generaciones/<id>/` solo se admiten las cuatro bases SQLite, `corpus/origen.json`, los tres archivos de control, los dos manifiestos, los archivos de las ubicaciones derivadas y sus directorios. Cualquier archivo o carpeta adicional, incluso un índice nuevo o una carpeta vacía, invalida esta verificación previa. Si falla, conservar la candidata aislada para revisión.

La herramienta carece de funciones de publicación, activación o borrado. `physical_check=true` y `published=false` solo acreditan la preparación física. Quedan pendientes la reconstrucción de índices, las cinco constancias con permisos efectivos, las pruebas de recuperación y la decisión de cambio de servicio. El protocolo se puede ensayar mediante `python -m pytest tests/test_consolidate_roots.py` con un corpus temporal.

## Inventario y destino

En el corte del 25 de diciembre de 2026, `D:/fiaga_ola8/custodia/corpus/corpus_master.sqlite` registra 154.207 documentos y 185.875 ubicaciones activas. Las ocho raíces derivadas reúnen **48.874 ubicaciones de 48.861 documentos**. La suma de tamaños declarados por ubicación es 52.518.631 bytes, sin manifiestos, bases ni índices. El espacio necesario en disco debe medirse antes de copiar.

La ubicación estable propuesta es `D:/FIAGA/datos/`. Cada generación tendrá un directorio definitivo `generaciones/<id>/` con `corpus/`, `raices/` y `control/`. Usar un identificador nuevo por intento. Preparar la copia en su ruta final, fuera del servicio, para evitar invalidar rutas absolutas al publicarla. Las ocho identidades lógicas se mantienen separadas bajo la misma carpeta física de datos.

| `root_id` conservado | Origen bajo `D:/` | Destino bajo `raices/` | Ubicaciones |
| --- | --- | --- | ---: |
| `finanzas_p4_extractos_v1` | `fiaga_ola3_recovery/extractos` | `finanzas/extractos` | 572 |
| `expedientes_3b_extractos` | `fiaga_ola3b/extractos` | `expedientes/extractos` | 644 |
| `archivo_4_extractos` | `fiaga_ola4/extractos` | `archivo/extractos` | 8.837 |
| `archivo_5_extractos` | `fiaga_ola5/extractos` | `tablas/extractos` | 28.181 |
| `archivo_6_extractos` | `fiaga_ola6/extractos` | `recuperados/extractos` | 10.540 |
| `archivo_7d_actos` | `fiaga_ola7d/institucional` | `actos/institucional` | 98 |
| `archivo_8_posesiones` | `fiaga_ola8/institucional` | `posesiones/institucional` | 1 |
| `norma-publica-aa04239c218912111efeac1c` | `fiaga_ola7d/normas` | `normativa/normas` | 1 |

- Dejar intactos `espejo_z_d` y `piloto_d`, incluidas sus 116.686 y 20.315 ubicaciones, respectivamente.
- Copiar también `fiaga_ola7d/institucional.jsonl` a `actos/institucional.jsonl` y `fiaga_ola8/institucional.jsonl` a `posesiones/institucional.jsonl`, bajo `raices/`. Son dos archivos vecinos de sus carpetas (98 y 1 filas). [La verificación institucional](../../src/pqrs_claro/automatic_provenance.py) resuelve cada uno mediante `root.with_suffix(".jsonl")`. Fusionarlos o guardarlos dentro de la carpeta rompería el cotejo.
- Conservar los nombres relativos literalmente. Hay 42.761 ubicaciones derivadas con `fiaga_ola` en el nombre. Para detectar dependencias operativas hay que resolver la ruta completa. Una sustitución de texto rompería los vínculos.

## Preparación y copia verificable

1. **Congelar las escrituras al corpus.** Registrar la versión de FIAGA, el modelo y las versiones de bibliotecas, la configuración efectiva, la huella de generación y las rutas resueltas. Reservar espacio para dos generaciones utilizables, índices y temporales. Guardar un respaldo recuperable y probar su restauración antes del cambio. Mantener el servicio sobre el origen durante la preparación si puede seguir en lectura.
2. **Inventariar sin modificar.** Abrir el maestro con SQLite `mode=ro` y `PRAGMA query_only=ON`. Ejecutar la consulta siguiente y filtrar por la lista exacta de ocho identificadores. Comparar raíces, rutas, estado, recuentos y ubicaciones con la tabla. Si difieren, detenerse y actualizar el inventario antes de continuar. Registrar por separado los archivos sin asiento y conservarlos en origen para revisión.

```sql
SELECT r.root_id, r.base_path, r.connector_type, r.is_readonly,
       l.loc_id, l.storage_path, l.is_active, d.doc_id, d.bytes, d.sha256
FROM storage_roots r
JOIN document_locations l USING (root_id)
JOIN documents d USING (doc_id)
ORDER BY r.root_id, l.loc_id
```

3. **Crear la generación aislada.** El modo `--prepare` utiliza el respaldo de SQLite sobre las cuatro bases, comprueba su estabilidad y deja `origen.json`, siguiendo el formato de [snapshot](../../scripts/wave2.py). Esta generación ya contiene la copia. Para los controles posteriores, definir las rutas del entorno privado.

```powershell
$origen = 'D:/fiaga_ola8/custodia/corpus'
$generacion = Join-Path $base "FIAGA/datos/generaciones/$id"
$copia = Join-Path $generacion 'corpus'
```

4. **Copiar por ubicación.** Verificar que cada ruta relativa permanezca bajo su raíz, incluso tras resolverla en Windows. Rechazar rutas absolutas, escapes, redirecciones, enlaces, colisiones sin distinción de mayúsculas y destinos existentes. Copiar en modo de creación exclusiva con acceso restringido. Para cada ubicación exigir igualdad de tamaño y SHA-256 entre catálogo, origen y destino releído. Para cada manifiesto exigir igualdad byte a byte, de huella y número de filas con el original. Comprobar de nuevo al final que el origen permanece estable. Guardar en `control/` un inventario privado por `root_id`, `loc_id`, ruta relativa y `doc_id`, con tamaños, huellas y resultado. Sellar el inventario con SHA-256 y conservar otra copia del resumen fuera de la generación.
5. **Cambiar exclusivamente la copia.** Confirmar que el archivo abierto para escritura es el nuevo `corpus_master.sqlite`. Con claves foráneas activas iniciar `BEGIN IMMEDIATE`. Ejecutar la sentencia parametrizada una vez por fila del mapa, usando el valor anterior exacto leído del catálogo y la ruta absoluta definitiva en destino.

```sql
UPDATE storage_roots
SET base_path = :destino
WHERE root_id = :id AND base_path = :origen
  AND connector_type = 'local_folder' AND is_readonly = 1
```

Exigir una fila por sentencia y ocho en total. Comparar ambos catálogos por clave, incluidos esquema, ubicaciones, permisos, etiquetas, versiones, relaciones y ejecuciones. Las únicas diferencias admitidas son los ocho valores de `base_path`. Ante cualquier desviación hacer `ROLLBACK`. Tras `COMMIT`, cerrar y reabrir la copia en lectura, repetir el cotejo de rutas y huellas desde el catálogo nuevo. Exigir `PRAGMA integrity_check` igual a `ok` y `PRAGMA foreign_key_check` vacío en las cuatro bases.

## Controles previos a la activación

**Procedencia financiera.** Abrir cada maestro por separado en lectura. Obtener las parejas autorizadas con el predicado real de [financial_provenance](../../src/pqrs_claro/financial_provenance.py). El fragmento usa la conexión `db` de cada maestro.

```python
from pqrs_claro.financial_provenance import COLLECTION, verified_pair

sql = f"""
    SELECT f.source_id, f.source_sha, f.doc_id, f.extract_sha
    FROM financial_extracts f
    JOIN documents o ON o.doc_id = f.source_id
    JOIN documents d ON d.doc_id = f.doc_id
    WHERE {verified_pair(db)}
    ORDER BY f.source_id, f.source_sha, f.doc_id, f.extract_sha
"""
parejas = list(db.execute(sql, (COLLECTION,)))
```

Comparar las listas completas, las filas denegadas y el conjunto de derivados cuyas parejas están todas autorizadas. En este corte hay 49.382 registros, **48.774 parejas verificadas** y **608 filas sin derivado** (`doc_id` y `extract_sha` nulos) que deben seguir excluidas. El predicado comprueba vínculos de catálogo. La huella física de cada extracto se verifica en la copia. Los originales restringidos permanecen en sus raíces y fuera de la búsqueda.

El maestro consultado carece de `financial_origins` y aplica la compatibilidad histórica. Crear la tabla vacía cambiaría el criterio de autorización. Preservar su ausencia en esta migración. Si ya existe en un futuro corte, cotejar también ubicaciones, ejecuciones de original y extracto, estados, errores y permisos. Bloquear cualquier ampliación o pérdida de acceso.

**Índices.** La [firma del corpus](../../src/pqrs_claro/corpus_vectors.py) cambia al copiar las bases. Antes del cambio de servicio, reconstruir los índices en la copia y verificar su firma. Conservar en almacenamiento estable los inventarios SQLite de localizadores nominales (`$nombres`) y filas adicionales (`$filas`), sus SHA-256 y las entradas necesarias para reproducirlos. Verificar `$filas` contra `meta.source_hash` de `large_book_refs.sqlite`. Si faltan entradas acreditadas, suspender la activación. Estos comandos existentes se limitan a los índices y las verificaciones.

```powershell
python -m pqrs_claro.sap_index $copia
python -m scripts.wave4_hints $copia $nombres
python -m scripts.wave5_large $copia $filas
python -m scripts.wave8_links $copia
python -m scripts.wave2 verify $copia
python -m scripts.wave2 vectors $copia --source $origen
```

Contrastar integridad, versión cuando corresponda y contenido lógico de `sap_links.sqlite`, `archive_hints.sqlite`, `large_book_refs.sqlite` y `document_links.sqlite`. Exigir que el índice vectorial cargue en estado `ready`, con el mismo modelo, claves y cobertura. Se permite reutilizar vectores verificados. Evitar editar firmas a mano. Repetir la comparación lógica de las cuatro bases y comprobar que el servicio sigue apuntando al origen.

**Citas y bloqueos.** Ejecutar `automatic_provenance.verify(library, case_id, source)` en instancias aisladas con caché inicialmente vacía, sobre los mismos pasajes, permisos, casos y fechas. Repetir con caché caliente. Comparar documento, SHA-256, página, líneas, texto, método, origen de la evidencia y decisión. El digest de la constancia puede cambiar porque incluye la ruta. Exigir que se conserven las cinco constancias del cierre, en particular las de nombramiento y posesión. Cotejar filas únicas de manifiesto, huellas, tamaños, PDF originales registrados, fechas, ámbitos, páginas y rangos. Confirmar la URL y edición institucional de la norma y que los 97 localizadores sigan sin acreditar hechos.

Probar con datos sintéticos los rechazos por expediente ajeno, alteración de un byte, manifiesto ambiguo y pérdida de permiso. Ejecutar el banco local conocido de [73 consultas](../evaluaciones/corpus/OLA_8.md) contra ambos corpus con la misma muestra, sin usar la muestra ciega. Usar rutas de salida distintas y privadas.

```powershell
python -m pytest tests/test_automatic_provenance.py tests/test_financial_provenance.py
python -m scripts.wave5_eval --sample $muestra --corpus $origen --output $antes --trace
python -m scripts.wave5_eval --sample $muestra --corpus $copia --output $despues --trace
python -m scripts.wave5_eval --compare $antes $despues --output $comparacion
@'
import sys
from pathlib import Path
from scripts.wave5_eval import check_traces, read

check_traces(read(Path(sys.argv[1])), read(Path(sys.argv[2])))
'@ | python - $antes $despues
```

El comando de comparación resume las diferencias. `check_traces` exige igualdad por consulta en evidencia, revisión y orden, excluyendo tiempos. La opción `--parity` exige la misma generación vectorial y por eso aquí se cotejan directamente las trazas. Documentar los tiempos y comprobar también las agregaciones de Excel y los bloqueos. Si falta una prueba o queda una discrepancia abierta, mantener el origen activo.

## Cambio de servicio, reversión y retiro posterior

1. Al cerrar la ventana de preparación, drenar las solicitudes y comprobar de nuevo la firma del origen y el inventario. Guardar el valor anterior y dónde se definió. Cambiar solo `PQRS_CLARO_CORPUS_DIR` a `$copia` y reiniciar FIAGA. La variable de entorno prevalece sobre la configuración local. Confirmar `Settings.load().resolved_corpus_dir`, el arranque, los índices y consultas de control con citas, Excel y SAP. Revalidar las lecturas que queden desactualizadas, preservando textos editados y decisiones humanas.
2. Si falla un control, detener nuevas solicitudes, restablecer el valor y origen de configuración previos, reiniciar y repetir los controles sobre el corpus anterior. Conservar la candidata aislada y el registro de diferencias. Mantener suspendidas las escrituras al corpus hasta completar la decisión.
3. **Retiro separado.** Conservar todas las carpetas. Antes de plantear un retiro futuro, disponer de otra generación restaurable que tampoco dependa de las carpetas antiguas. Auditar las rutas efectivamente abiertas por FIAGA, tareas programadas, exportaciones, índices, inventarios y herramientas de reconstrucción. Clasificar por separado las referencias históricas como `origen.json`. En un entorno aislado sin acceso a los directorios antiguos, repetir arranque, regeneración de índices, cotejos y reversión. Exigir cero lecturas necesarias de esas carpetas, respaldo comprobado de los archivos ajenos al catálogo y autorización independiente para cualquier retiro.

## Entradas incrementales

La biblioteca de un expediente ya admite [altas desde exportaciones locales de OnBase y OTRS](../integraciones/ENTRADAS_POR_EXPEDIENTE.md). El procedimiento siguiente se refiere al corpus institucional y a una posible conexión futura a la API de OTRS.

Separar las entradas privadas por conector y lote bajo `D:/FIAGA/datos/entradas/`. Mantener fuera del corpus activo los estados, manifiestos y pendientes. Cada alta aprobada se preparará en una generación aislada, con controles de alcance, procedencia y publicación equivalentes. Las nuevas fuentes se identifican por sistema e identificador estable.

- **OnBase.** [El reconciliador existente](../../scripts/onbase_delta.py) recibe una exportación local con `documentos.jsonl` y PDF. Cada fila requiere `sha256`, `pedido` de diez dígitos, `codigo` y `formato` PDF o PDF/A. Ejecutar `python -m scripts.onbase_delta --export $exportacion --corpus $activo --output $pendientes` con un destino privado nuevo fuera de la exportación, el repositorio y el corpus. Revisar `resumen.json` y `pendientes.json`. Distinguir vínculos previos, coincidencias por revisar, archivos faltantes y PDF nuevos. El comando prepara la revisión sin incorporar documentos.
- **OTRS futuro.** Proponer lectura paginada de la API con permisos mínimos, marca de tiempo e identificador de desempate. Registrar instancia, ticket, artículo, adjunto, versión y SHA-256. Repetir una página debe producir cero altas duplicadas. Mantener el vínculo al expediente y la visibilidad privada incluso ante coincidencias de huella. Confirmar el avance del cursor solo tras registrar de forma durable la publicación verificada o el pendiente de revisión. Un fallo debe permitir reanudar el lote sin perder registros.
