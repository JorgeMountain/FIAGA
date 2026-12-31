# FIAGA

**Gestión de peticiones, quejas, reclamos y sugerencias (PQRS) con respaldo documental y revisión humana.**

FIAGA acompaña al equipo que prepara la respuesta a una PQRS. A partir de un PDF o un correo, abre un expediente, identifica qué pide la persona y reúne los pasajes que pueden respaldar cada respuesta. El administrador puede cotejar el borrador con el escrito original, pedir un aporte a otra dependencia y aprobar la versión que se descarga como oficio.

[Instalación](docs/instalacion/INICIO.md) · [Práctica sin IA](docs/desarrollo/AULA_ABIERTA.md) · [Arquitectura](docs/arquitectura/ARQUITECTURA.md) · [Documentación](docs/README.md) · [Contribuir](CONTRIBUTING.md)

**La rama de trabajo es `main`.** En un clon nuevo puedes arrancar la bandeja y comprobar el ejemplo sin clave de IA. Para seguir una operación en el código, consulta el [mapa de módulos](docs/arquitectura/ARQUITECTURA.md#mapa-del-código) y el [recorrido completo](docs/flujos/EXPEDIENTE.md).

## Recorrido del expediente

Una PQRS puede contener varias peticiones. FIAGA conserva el original y permite revisar **cada petición por separado** antes de reunir las respuestas en un solo oficio.

```mermaid
flowchart TD
    accTitle: Recorrido de una PQRS en FIAGA
    accDescr: El administrador revisa el borrador, pide aportes si hacen falta y aprueba el oficio antes de descargarlo.
    entrada["Recepción · PDF o Gmail"] --> pre["1. Preanálisis"]
    pre --> id["2. Identificación de peticiones"]
    id --> fuentes["3. Fuentes y redacción"]
    fuentes --> borrador["4. Borrador del oficio"]
    borrador --> inicial{"Revisión de faltantes"}
    inicial -->|"Todo está respondido"| final{"Revisión final"}
    inicial -->|"Hace falta un aporte"| turnos["Pool de trámites · turnos por dependencia"]
    turnos --> integrar["Integración de los aportes"]
    integrar --> final
    final -->|"Solicitar corrección"| turnos
    final -->|"Aprobar"| oficio["Descarga del oficio · Word, PDF o ZIP con anexos"]
```

| Quién interviene | Qué hace en el expediente |
| --- | --- |
| Administrador | En **Preanálisis**, coteja el solicitante, el lenguaje y la legibilidad con el original. En **Identificación**, puede corregir, descartar o reclasificar peticiones. Después revisa las fuentes, edita el borrador y decide qué falta para aprobarlo. |
| Tramitador | Toma el turno disponible en **Pool de trámites**, lo retoma desde **Mi trabajo** y entrega una respuesta o un archivo. Los turnos del mismo expediente siguen el orden definido por el administrador. |
| FIAGA | Propone texto con sus respaldos e integra los aportes de cada ronda en las peticiones correspondientes. En **Expedientes** quedan disponibles el original, los trámites y las decisiones para consultas posteriores. |

## Caso de ejemplo

El escrito ficticio de **Aula Abierta** pide tres cosas sobre una inscripción. Responderlas exige tres tipos de evidencia distintos. [Comprueba el caso paso a paso](docs/desarrollo/AULA_ABIERTA.md) con el [PDF de la petición](examples/peticion_ejemplo.pdf) y las [fuentes ficticias](examples/sources/).

| Qué pide la persona | Qué debe comprobar quien responde |
| --- | --- |
| El procedimiento y los requisitos para revisar una inscripción | La regla del programa enumera el formulario, la constancia de inscripción y el lugar de entrega. El administrador puede contrastar esos detalles con el borrador. [Reglas de Aula Abierta](examples/sources/norma_ficticia.txt) |
| La fecha y el estado de su caso | El caso `EJEMPLO-042` se recibió el 1 de septiembre de 2026 y figuraba «En revisión» al corte del 7 de septiembre. Esa fecha delimita el alcance de la respuesta. [Registro del caso](examples/sources/registro_ficticio.txt) |
| Una copia del acta | Para entregar la copia se necesita el archivo. El registro deja abierta incluso la existencia del acta. El administrador puede pedir a la dependencia que la verifique y, si existe, adjunte el archivo. |

### Cómo se respalda una respuesta

En el modo de biblioteca, el [buscador RA](docs/rag/busqueda-ra.md) localiza hasta 24 pasajes por petición entre las fuentes habilitadas para el expediente. Combina BM25, el contexto de las demás solicitudes y, cuando está disponible, búsqueda semántica local con E5 y FAISS. Las citas conservan el documento, la página y las líneas originales.

Cuando están disponibles las bases del [corpus unificado](docs/arquitectura/ARQUITECTURA.md#cómo-identificar-el-buscador-activo), el modo automático combina las coincidencias de texto con [búsqueda vectorial local](docs/rag/BUSQUEDA_VECTORIAL.md) en bloques, artículos y filas de Excel cuando el índice está vigente. También busca sinónimos, ajusta cuántos pasajes admite de una norma y prioriza documentos del mismo contrato. Si falta un respaldo y hay una pista documental, FIAGA puede hacer una segunda búsqueda. La [guía de medición](docs/evaluaciones/BENCHMARK_RAG.md) explica cómo comparar las opciones con las mismas preguntas.

Al preparar una respuesta, FIAGA [consulta automáticamente SECOP II](docs/integraciones/SECOP_AUTOMATICO.md) cuando la petición o la evidencia lo requiere. El seguimiento de cada consulta aparece en Fuentes. Una referencia ambigua queda pendiente de verificación.

En **Fuentes y redacción**, el **Mapa documental del expediente** permite cotejar los anexos de la petición con los adjuntos vigentes. Distingue referencias explícitas y coincidencias temáticas. Si una comunicación niega un consecutivo que figura en otro encabezado o notificación, la alerta enlaza las páginas y señala las líneas para revisión humana. El gestor debe comprobar la identidad de los oficios antes de usar esa información. El mapa no modifica citas, respuestas ni pendientes. Un anexo sin vincular puede estar disponible con otro nombre.

Al revisar los pendientes, FIAGA distingue entre facilitar el acceso a un servicio, hacer una inspección interna y entregar documentos. Si se piden varias actuaciones, conserva las obligaciones de cada una. Una entrega condicionada requiere comprobar la condición. Cuando cada inciso ya tiene una comprobación específica abierta, FIAGA conserva esas tareas y registra por qué omite el aviso genérico de búsqueda. La consolidación no cierra el trámite.

El [gestor de anexos](docs/flujos/GESTOR_ANEXOS.md) propone originales, inventarios SECOP II para entrega, cuadros de evidencia e informes comparativos por punto. El administrador revisa la selección antes de descargar el oficio y sus anexos numerados en un ZIP.


```mermaid
sequenceDiagram
    accTitle: De una petición a una respuesta respaldada
    accDescr: El buscador recupera pasajes autorizados, el lector propone citas y una persona revisa qué cubren.
    participant P as Petición
    participant B as Buscador local
    participant S as SECOP II
    participant L as Lector de fuentes
    participant R as Revisión humana
    par Recuperación local
        P->>B: Pregunta y contexto del escrito
    and Cuando se requiere contrastar un contrato
        P->>S: Identificador o términos contractuales
        S-->>L: Constancia con identidad verificada
    end
    B->>L: Pasajes candidatos de versiones autorizadas
    L-->>R: Afirmaciones, citas y puntos pendientes
    R->>R: Cotejar el pasaje y decidir qué falta
```

Cada cita remite a un fragmento y a un rango de líneas. FIAGA comprueba esas coordenadas contra el texto original del fragmento. El administrador decide si ese pasaje responde a la pregunta concreta o si hace falta otra evidencia. [Recuperación de fuentes](docs/rag/README.md) · [Citas por ubicación](docs/rag/CITAS_POR_UBICACION.md) · [Criterios de suficiencia](docs/rag/SUFICIENCIA.md)

## Arquitectura

La interfaz y la API se sirven desde un único proceso en el equipo de trabajo. Los expedientes, las versiones de fuentes y los puntos de reanudación de los grafos se guardan localmente. Las tareas que usan IA envían al proveedor configurado el contenido necesario para esa operación.

```mermaid
flowchart TB
    accTitle: Componentes locales y proveedores de FIAGA
    accDescr: La interfaz y los datos residen en Windows. El servidor consulta los proveedores de IA y, cuando corresponde, SECOP II y Gmail.
    subgraph local["Equipo Windows"]
        ui["Navegador · interfaz FIAGA"] --> api["FastAPI y Uvicorn"]
        api --> flujo["Servicios de expediente y grafos LangGraph"]
        flujo --> rag["Búsqueda documental local"]
        flujo --> datos[("SQLite y archivos")]
        rag --> datos
        flujo --> doc["Generación del oficio"]
    end
    flujo --> ia["OpenAI · análisis y redacción"]
    flujo -.-> secop["datos.gov.co · SECOP II"]
    flujo -.-> jev["JEV · clasificación opcional"]
    api -.-> gmail["Gmail · recepción opcional"]
```

- **Documentos.** La aplicación genera el oficio en Word. Para convertirlo a PDF utiliza Microsoft Word de escritorio en el equipo.
- **OCR local.** FIAGA conserva el texto nativo de los PDF y usa PaddleOCR PP-OCRv6 Small en las peticiones escaneadas e Indra Tiny en la biblioteca y los lotes del corpus. Las transcripciones requieren cotejo. [Instalación, diagnóstico y recuperación de páginas vacías](docs/instalacion/OCR_LOCAL.md)
- **IA y búsqueda.** Las llamadas a OpenAI usan `store=False`. Los vectores de la búsqueda semántica se calculan localmente y pueden reutilizarse entre sesiones. JEV es una opción para la clasificación de tipos. [Búsqueda semántica](docs/rag/busqueda-semantica-local.md) · [Clasificación con JEV](docs/agentes/JEV_CLASIFICACION.md)
- **Datos y acceso.** Los perfiles de administrador y tramitador son locales al prototipo. Git distribuye código y ejemplos ficticios. Los expedientes, la biblioteca cargada y las credenciales se gestionan por separado en cada instalación. La conexión institucional con QFDocument u Oracle y la autenticación multiusuario quedan fuera del alcance de esta versión. [Instalación y transferencia de datos](docs/instalacion/ENTREGA.md)

## Instalación en Windows

Necesitas **Git**, **PowerShell** y **uv**. Desde una terminal, clona el repositorio e instala las dependencias de Python 3.12 fijadas en `uv.lock`.

```powershell
git clone --branch main https://github.com/JorgeMountain/FIAGA.git
Set-Location FIAGA
uv python install 3.12
.\scripts\setup.ps1
if (-not (Test-Path -LiteralPath .env.local)) {
    Copy-Item -LiteralPath .env.example -Destination .env.local
}
.\scripts\dev-python.ps1 scripts/check-fiaga-startup.py
```

La comprobación de arranque utiliza una bandeja temporal. Si ya tenías FIAGA, vuelve a ejecutar `.\scripts\setup.ps1` y reinicia el servidor. La instalación necesita conexión para obtener los modelos. Una vez instalados, ambos motores leen documentos en CPU sin conexión ni clave de API.

En el archivo `.env.local` recién creado, configura `OPENAI_API_KEY` con una clave autorizada para usar las funciones de IA. Inicia el servidor y deja esa terminal abierta.

```powershell
.\scripts\start.ps1
```

Abre [FIAGA en el puerto 8772](http://127.0.0.1:8772/) y selecciona **Administrador**. Para probar el recorrido, carga el PDF de Aula Abierta desde **Recepción** y coteja en **Identificación** las tres peticiones del ejemplo. Una instalación nueva empieza con la biblioteca vacía. Para practicar la búsqueda, carga las reglas del programa en la biblioteca y vincula el registro ficticio al expediente de ejemplo. [Guía de la biblioteca](docs/rag/BIBLIOTECA_RECORRIDO.md)

<details>
<summary>Comprobar el arranque y activar la búsqueda semántica opcional</summary>

Desde una segunda terminal puedes consultar el estado de la interfaz y de la API.

```powershell
Invoke-RestMethod http://127.0.0.1:8772/recorrido-status
```

Para añadir la búsqueda por significado, abre PowerShell en la carpeta de FIAGA y descarga el modelo local una vez. La búsqueda por texto e identificadores también funciona por sí sola.

```powershell
.\scripts\dev-python.ps1 -m pqrs_claro.source_semantic --download
```

</details>

## Configuración y datos

En el entorno de práctica, separa el directorio de datos y el del corpus. Revisa las [opciones de transferencia](docs/instalacion/ENTREGA.md) antes de copiar información de otra instalación.

<details>
<summary>Ajustes de lectura, redacción y aislamiento de datos</summary>

| Ajuste | Comportamiento |
| --- | --- |
| `PQRS_CLARO_SOURCE_SERVICE_TIER` | El lector de fuentes, la clasificación de fichas SECOP y la sugerencia de responsables usan `fast` de forma predeterminada. El valor `default` selecciona el nivel habitual del proveedor. |
| `PQRS_CLARO_GENERAL_SERVICE_TIER` | El ingreso, la planificación y reordenación de la búsqueda, el cotejo visual, la redacción, la revisión y la integración usan `default`. Para pedir el nivel prioritario se debe indicar `fast`. |
| `PQRS_CLARO_FAST_MODEL` | Modelo opcional para clasificación de peticiones con OpenAI, planificación y reordenación de resultados, cotejo visual de OCR y clasificación de fichas SECOP. En blanco utiliza el modelo principal. |
| `PQRS_CLARO_AUXILIARY_REASONING_EFFORT` | En esas cinco tareas, `default` conserva el esfuerzo habitual del modelo. Solo el valor explícito `low` lo reduce. Cambiar el modelo o el nivel de servicio por separado mantiene el esfuerzo configurado. |
| `PQRS_CLARO_SOURCE_CONCURRENCY` | El lector puede evaluar hasta cinco peticiones en paralelo. La recuperación local busca pasajes de una petición a la vez. |
| `PQRS_CLARO_DRAFT_CONCURRENCY` | La redacción trabaja con tres peticiones en paralelo por defecto. La integración de aportes usa el mismo límite con un máximo de tres puntos distintos. Agrupa todos los aportes de un punto y conserva los resultados ya verificados si hay un reintento. |
| `PQRS_CLARO_SOCRATA_APP_TOKEN` | Token opcional de datos.gov.co para el servidor. La consulta automática también funciona sin configurarlo. |

Los valores de la sesión de PowerShell tienen prioridad sobre `.env.local`. Después de reiniciar, puedes consultar los límites efectivos en `GET /api/config`. Para abrir una segunda instancia con expedientes independientes, elige **otro directorio de datos y otro puerto** desde la raíz del proyecto.

```powershell
$env:PQRS_CLARO_DATA_DIR = Join-Path $PWD 'output/qa/practica'
$env:PQRS_CLARO_CORPUS_DIR = Join-Path $env:PQRS_CLARO_DATA_DIR 'corpus'
.\scripts\start.ps1 -Port 8782
```

</details>

## Desarrollo y pruebas

La interfaz usa HTML, CSS y JavaScript modular. Para seguir una operación desde la pantalla hasta el almacenamiento, estos son los puntos de entrada.

| Ruta | Qué encontrarás |
| --- | --- |
| [Interfaz de FIAGA](src/pqrs_claro/static/recorrido/) | Recepción, visor del original, editor de respuestas y turnos. |
| [Aplicación unificada](src/pqrs_claro/unified_app.py) | Arranque del servidor y conexión entre las vistas y la API. |
| [Buscador RA](src/pqrs_claro/source_search.py) | Delimita las fuentes autorizadas y selecciona los pasajes de cada solicitud. |
| [Grafo de fuentes](src/pqrs_claro/source_graph.py) | Coordina la búsqueda y la evaluación del respaldo de cada pasaje. |
| [Grafo de revisión](src/pqrs_claro/review_graph.py) | Comprobación y decisión humana por petición. |
| [Gestión de trámites](src/pqrs_claro/pool_service.py) | Turnos, integración de aportes y aprobación final del expediente. |
| [Pruebas](tests/) | Casos de Python y JavaScript, comprobaciones de integración y recorridos de navegador. |

Para ejecutar la suite completa en Windows, instala **Node.js** y **Google Chrome** además del entorno anterior. Desde la raíz del repositorio, ejecuta el siguiente comando.

```powershell
.\scripts\test.ps1
```

Las pruebas automatizadas usan datos temporales y dobles de los proveedores. [GitHub Actions](.github/workflows/fiaga.yml) contempla PR hacia `main` y `master`. Abre los nuevos PR contra `main`. La rama `master` se conserva como referencia histórica de solo lectura. Consulta la [guía para contribuir](CONTRIBUTING.md).

## Guías del proyecto

| Si necesitas… | Consulta |
| --- | --- |
| Entregar el proyecto a un compañero | [Instalación](docs/instalacion/INICIO.md) · [Datos y credenciales](docs/instalacion/ENTREGA.md) · [Práctica de Aula Abierta](docs/desarrollo/AULA_ABIERTA.md) |
| Seguir un expediente desde el PDF hasta el oficio | [Flujo y estados](docs/flujos/EXPEDIENTE.md) · [Diagramas interactivos](docs/diagramas/README.md) |
| Investigar una respuesta o una cita | [Agentes de IA](docs/agentes/AGENTES.md) · [Recuperación documental](docs/rag/README.md) · [Evaluaciones](docs/evaluaciones/README.md) |
| Encontrar un servicio o una tabla | [Arquitectura y módulos](docs/arquitectura/ARQUITECTURA.md) · [Modelo de datos](docs/bases-de-datos/MODELO.md) |
| Recibir mensajes de Gmail o consultar SECOP II | [Integraciones](docs/integraciones/README.md) |
| Consultar expedientes o restaurarlos | [Gestión de expedientes](docs/flujos/EXPEDIENTES.md) |
| Localizar otras guías o informes fechados | [Índice completo](docs/README.md) · [Archivo histórico](docs/historico/README.md) |
