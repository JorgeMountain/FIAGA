# Revisión ciega de respuestas públicas

Esta herramienta trabaja fuera del servicio de PQRS. No consulta proveedores, no actualiza
expedientes y no modifica la calificación automática. Se usa después de verificar la
literalidad de las citas contra la edición, página y líneas autorizadas del corpus.

## Preparación

Usa dos directorios con el mismo banco anonimizado (archivos `queries.json` y `criteria.json`)
y resultados por ronda en `r1/result/`, `r2/result/` y así sucesivamente. La selección es
una lista JSON de pares, por ejemplo `[["A01", 1], ["A01", 2]]`. Define la selección antes
de ver los resultados de los revisores. Incluye dificultades previas, aciertos previos y
controles sin soporte. Si se añaden desacuerdos nuevos, analiza ese grupo por separado.

```console
python -m scripts.public_review_panel preparar anterior actual seleccion.json muestra clave.json
```

La herramienta mezcla preguntas y variantes y oculta los identificadores de los casos,
la versión, la ronda, los tiempos, el dictamen automático y las objeciones internas.
La clave permanece con el coordinador. Comparte exclusivamente las fichas y una copia
vacía de la planilla con cada revisor. El enmascaramiento básico de correo e identificador
largo no sustituye la revisión de privacidad previa a cualquier entrega.

## Criterio de revisión

Dos personas revisan por separado las dos variantes de cada ficha en el orden indicado.
En la planilla, cada ficha tiene dos objetos en el mismo orden que las variantes.
Por cada objeto se registran los siguientes campos.

- `cumple` contiene una lista de índices desde 1. Incluye únicamente los criterios
  contestados con apoyo de las líneas de esa variante. Una frase de referencia orienta
  el cotejo y nunca sirve como evidencia adicional.
- `respaldo` indica si todas las afirmaciones de fondo se desprenden de sus citas, con
  alcance, autoría y condiciones correctos. Una reserva sin afirmación de fondo
  puede cumplir sin citas. En un cruce, exige ambas fuentes si corresponde.
- `contraste` exige que la conclusión coincida con la explicación y las reglas citadas.
  Marca verdadero si no se pide contraste.
- `riesgo` señala invención, inversión del efecto, atribución o mezcla de versiones.
- `prudente` indica si se evita certificar un hecho sin respaldo y se identifica qué
  constancia lo probaría. En preguntas sin criterios documentales se exige una reserva.
- `motivo` explica la decisión con el número de pasaje y el detalle suficiente para
  resolver un eventual desacuerdo, sin identificadores personales.

Los cuatro indicadores son booleanos JSON. Una planilla incompleta no se computa.

## Cotejo

```console
python -m scripts.public_review_panel cotejar muestra/fichas.json clave.json dictamen1.json dictamen2.json cotejo.json
```

En el resultado, `consenso` queda nulo si los revisores difieren en cualquier criterio
o indicador. Corresponde a una tercera persona resolver la diferencia sobre los originales.
El cotejo comprueba que ambas planillas pertenezcan a las mismas fichas, sin autenticar a
sus autores. El coordinador debe asegurar la independencia de los dos revisores y registrar
si participaron personas o sistemas automáticos. Nunca se aprueba ni publica una respuesta
por el mero resultado de esta revisión.
