# Aula Abierta · práctica con una PQRS ficticia

El expediente `EJEMPLO-042` permite practicar cómo separar tres peticiones, justificar dos respuestas y reconocer que falta un documento. Empieza con el [entorno instalado en Windows](../instalacion/INICIO.md). Para la primera parte basta con la terminal.

## 1. Leer el escrito y decidir qué puede contestarse

Abre el [PDF de dos páginas](../../examples/peticion_ejemplo.pdf). Antes de mirar la tabla, identifica las tres solicitudes y busca qué respalda cada una en las [reglas del programa](../../examples/sources/norma_ficticia.txt) y el [registro del caso](../../examples/sources/registro_ficticio.txt).

| Petición | Qué debes comprobar |
| --- | --- |
| 1. Procedimiento y requisitos, página 1 | Las reglas indican presentar en ventanilla el formulario con identificador y motivo, junto con copia de la constancia de inscripción. |
| 2. Fecha y estado, página 1 | El registro de `EJEMPLO-042` acredita recepción el 1 de septiembre de 2026 y estado «En revisión» al corte del 7 de septiembre de 2026. |
| 3. Copia completa del acta, página 2 | Falta la copia. Pide al responsable verificar si existe el acta y aportarla si existe. La reunión tampoco está acreditada. |

El escrito está fechado el 7 de septiembre de 2026 y omite el nombre del solicitante. Distingue esa fecha de la recepción de la solicitud de revisión citada en el segundo punto. El [inventario de fuentes](../../examples/sources/manifest.json) marca como `default` los dos archivos del ejercicio. Reserva la norma de segunda versión y el oficio de otro caso para sus pruebas específicas.

## 2. Comprobar los archivos sin IA

Copia el bloque completo en PowerShell desde la raíz del repositorio. Usa el extractor de FIAGA y el caso `principal` de [cases.json](../../examples/cases.json). Solo lee los archivos del ejemplo. No necesita servidor, clave ni acceso al corpus operativo.

```powershell
$comprobar = @'
import json
from pathlib import Path
from pqrs_claro.extraction import PDFExtractor

base = Path('examples')
casos = json.loads((base / 'cases.json').read_text(encoding='utf-8'))
caso = next(c for c in casos if c['id'] == 'principal')
paginas = PDFExtractor().extract(str(base / caso['file']))
assert len(paginas) == 2 and all(p.method == 'native' for p in paginas)
assert caso['expected_date'] in paginas[0].text
assert len(caso['expected_requests']) == caso['expected_count'] == 3
for punto in caso['expected_requests']:
    texto = paginas[punto['page'] - 1].text.casefold()
    assert all(t.casefold() in texto for t in punto['terms']), punto
norma = (base / 'sources/norma_ficticia.txt').read_text(encoding='utf-8')
registro = (base / 'sources/registro_ficticio.txt').read_text(encoding='utf-8')
assert 'formulario' in norma and 'constancia' in norma
assert all(t in registro for t in ('EJEMPLO-042', '2026-09-01', '2026-09-07', 'En revisión'))
assert 'No se adjunta copia del acta' in registro
print('OK | PDF de 2 hojas | 3 grupos de palabras | 2 fuentes ficticias')
'@
.\scripts\dev-python.ps1 -B -c $comprobar
```

El resultado esperado es `OK | PDF de 2 hojas | 3 grupos de palabras | 2 fuentes ficticias`. Esta comprobación valida la lectura del PDF y la presencia de términos en las páginas previstas. La tabla anterior sirve para valorar la suficiencia de la evidencia.

## 3. Comparar la identificación del modelo, opcional

Este paso envía el texto ficticio a OpenAI y puede consumir saldo. Si tienes una clave autorizada configurada, ejecuta lo siguiente.

```powershell
.\scripts\dev-python.ps1 scripts/check_live.py --case principal
```

Comprueba que `actual` sea `3`, `passed` sea `true` y `issues` esté vacío. El informe se guarda en `output/qa/live-principal.json` y se reemplaza en la siguiente ejecución. Si hay diferencias, coteja las citas, la fecha y el solicitante con el original.

## 4. Revisar la evidencia en la interfaz

Esta parte utiliza el proveedor de IA. Abre la [instancia de práctica](../instalacion/INICIO.md#3-abrir-la-interfaz-con-datos-de-práctica) y sigue el [recorrido de un expediente](../flujos/EXPEDIENTE.md).

1. Como administrador, carga el PDF de Aula Abierta en Recepción. Coteja el original en Preanálisis y revisa que Identificación conserve los tres puntos de la tabla.
2. En la [biblioteca](../rag/BIBLIOTECA_RECORRIDO.md), incorpora la norma ficticia y vincula el registro del caso al expediente. Revisa que ambas fuentes estén dentro del alcance de la búsqueda. Si ya preparaste las respuestas antes de incorporar los archivos, actualiza los resultados afectados.
3. Compara las citas y los textos con la tabla. Rechaza cualquier afirmación que dé por celebrada la reunión o por entregada el acta sin un documento que lo demuestre.
4. En la revisión de faltantes, prepara un trámite ficticio para verificar el acta. La práctica termina cuando puedes explicar qué quedó respaldado y qué debe aportar la dependencia. La aprobación final corresponde a una persona.

[Primer arranque](../instalacion/INICIO.md) · [Índice de documentación](../README.md)
