# Migración Normativa Estructurada (`norm_v2`)

> **Archivo histórico.** Las rutas, ramas y resultados corresponden a esta etapa. Consulta la [guía vigente de FIAGA](../../README.md) o el [índice histórico](../README.md).

Este documento define el contrato técnico y el plan incremental (PR 1 a PR 5) para
construir, auditar e integrar una proyección normativa estructurada derivada de
`data/biblioteca.sqlite`, manteniendo `legacy_ra` como motor predeterminado hasta
completar la evaluación integrada con el lector real (`OpenAISourceAssessor`),
los permisos por edición y la redacción de FIAGA.

## 1. Principios de no-regresión

1. **`data/biblioteca.sqlite` es solo lectura para el constructor (`?mode=ro`):**
   nunca se modifica ni se migra destructivamente; sigue siendo la fuente de verdad
   para importaciones, permisos, expedientes e históricos.
2. **Proyección derivada atómica:** la base estructurada (`data/normativa_estructurada.sqlite`)
   se escribe en un archivo temporal (`*.sqlite.tmp`), se valida antes de publicarse
   y se intercambia con `os.replace` conservando la última generación válida
   (`*.prev.sqlite`). Ante cualquier inconsistencia, se aborta la publicación y se
   conserva la generación anterior (o `legacy_ra`).
3. **Separación de vigencia de catálogo vs. inferencia estructural:**
   `catalog_validity` (`unknown`, `current`, `superseded`) se copia sin alteraciones
   desde `biblioteca.sqlite` para no suprimir los pendientes humanos exigidos por
   `source_validity.py`. La inferencia del grafo de reformas y derogaciones se
   almacena por separado en `norm_role`, `inferred_doc_status`, `article_status` y
   `effective_period_start` / `effective_period_end`.
4. **Citas 100 % literales sin líneas sintéticas:**
   `norm_unit_segments` conserva segmentos ordenados por página y rango de líneas
   originales, validados byte a byte contra `sources.pages`. El contexto estructural
   (`breadcrumb`, estado, período) vive solo en `search_text` y metadatos dedicados,
   nunca antepuesto a `quote` para evitar desplazar la numeración de `source_passages.py`.
5. **Protección de datos y exclusión de rastros de firma:**
   se excluyen del índice (`norm_units`, `norm_unit_segments`, `norm_units_fts`)
   los informes de auditoría electrónica (`Informe de auditoría final`,
   `Adobe Acrobat Sign`, direcciones IP) y bloques finales de firma, sin alterar
   el original en `biblioteca.sqlite`. Asimismo se excluyen fuentes con `case_id`
   y colecciones de archivo de peticiones históricas (`historical_petition`).
6. **Etiquetas honestas de procedencia OCR:**
   se distinguen `text_origin` (`native` | `ocr`), `ocr_quality_tier`
   (`native` | `auto_tier_a` | `auto_tier_b` | `auto_tier_c`) y `needs_review`
   por página, sin presentar calidad algorítmica como revisión humana.

## 2. Esquema de la base derivada (`SCHEMA_VERSION = 2.0.0`)

| Tabla | Propósito | Campos clave |
|---|---|---|
| `norm_build_meta` | Versionado y auditoría de generación | `schema_version`, `builder_version`, `segmentation_version`, `manifest_sha256`, `generation_digest`, `source_db_fingerprint`, `contradictions_count`, `literal_verified_count`, `audit_lines_stripped`, `signature_lines_stripped` |
| `norm_documents` | Catálogo canónico deduplicado de normas públicas | `doc_id`, `document_id`, `version`, `sha256`, `extraction_status`, `extraction_revision`, `catalog_validity`, `is_latest`, `canonical_key`, `tipo_norma`, `numero_norma`, `anio`, `norm_role`, `inferred_doc_status`, `effective_period_start`, `effective_period_end`, `text_origin`, `ocr_quality_tier`, `any_page_needs_review`, `pending_reason` |
| `norm_document_editions` | Registro completo de todas las ediciones (canónica y secundarias) | `canonical_doc_id`, `source_id_origen`, `document_id`, `version`, `sha256`, `catalog_validity`, `edition_role`, `collection_id`, `differs_collection_from_canonical`, `text_origin`, `ocr_quality_tier`, `selection_reason` |
| `norm_references` | Grafo operativo de derogaciones, sustituciones y reformas | `source_doc_id`, `relation_type`, `target_tipo`, `target_numero`, `target_anio`, `target_doc_id`, `target_detalle`, `evidence_text`, `source_page`, `source_scope` |
| `norm_structure_nodes` | Tabla de contenido jerárquica | `node_id`, `doc_id`, `parent_node_id`, `node_type`, `label`, `heading_title`, `depth`, `ordinal_index`, `page_start`, `page_end` |
| `norm_units` | Artículos y secciones estructurados | `unit_id`, `doc_id`, `node_id`, `unit_type`, `article_number`, `article_status`, `article_status_evidence`, `citation_label`, `breadcrumb`, `clean_text`, `concordancias_text`, `search_text`, `any_segment_needs_review` |
| `norm_unit_segments` | Segmentos literales reproducibles byte a byte | `unit_id`, `seq`, `source_id`, `page`, `line_start`, `line_end`, `method`, `needs_review`, `literal_text` |
| `norm_units_fts` | Índice léxico FTS5 (`unicode61 remove_diacritics 2`) | `unit_id`, `doc_id`, `citation_label`, `breadcrumb`, `clean_text`, `concordancias_text` |

## 3. Uso del constructor y verificador (PR 1)

Desde la raíz del repositorio en cualquier equipo que cuente con `data/biblioteca.sqlite`:

```powershell
# Construir y auditar la proyección derivada en modo solo lectura sobre biblioteca.sqlite
.\scripts\dev-python.ps1 -m pqrs_claro.norm_index_builder `
    --src-db data/biblioteca.sqlite `
    --out-db data/normativa_estructurada.sqlite

# Reauditar una proyección existente (cotejando byte a byte contra biblioteca.sqlite)
.\scripts\dev-python.ps1 -m pqrs_claro.norm_index_builder `
    --verify-only `
    --src-db data/biblioteca.sqlite `
    --out-db data/normativa_estructurada.sqlite
```

## 4. Plan de integración por PRs

| PR | Alcance | Estado / Criterio de salida |
|---|---|---|
| **PR 1 · Constructor atómico y auditoría (`feat/norm-v2-builder`)** | `src/pqrs_claro/norm_index_builder.py`, `tests/test_norm_index_builder.py` y esta especificación. `legacy_ra` intacto como predeterminado. | 0 contradicciones de vigencia, 0 fugas IP/auditoría, 100 % segmentos literales byte a byte, 0 sobrescrituras `catalog_validity`, respaldo `.prev.sqlite` y rollback atómico validados. |
| **PR 2 · `NormativeRetriever` + flags apagados** | Permisos por edición (`source_search.authorized_rows`), selección interna hasta `28` candidatos -> máximo configurable de `14` pasajes normativos, resolución temporal de presupuestos, prompts genéricos sin fuga de ejemplos y flags en `config.py` (`legacy_ra` por defecto). | 0 fugas de permisos por edición y banco independiente con objetivos OCR, artículos derogados, consultas temporales y negativos del mismo dominio. |
| **PR 3 · Acople en `source_search.py` y `source_service.py`** | Canal `N` acoplado conservando cupos `E` y `P/D/H` (tope total `24`), versionado de `analysis_fingerprint` y checkpoints, y comparación integrada real (`legacy_ra` vs `norm_v2_direct` vs `norm_v2_adaptive`) con y sin concurrencia. | Suite completa en verde y medición real de citas completas por pretensión, abstenciones, tiempos p50/p95 y tokens. |
| **PR 4 · Promoción de modo predeterminado** | Cambio de default únicamente tras validar evidencia integrada de PR 3, conservando rollback inmediato a `legacy_ra`. | Aprobación con evidencia A/B real en FIAGA. |
| **PR 5 · Oleada 2 OCR (`2000–2014`) y revisión Nivel B** | Ampliación independiente de cobertura OCR (`+444` normas `2000–2014` y cola de `29` normas de ruido moderado) separada de la promoción del motor. | 0 contradicciones y sin regresión de precisión ni tiempos. |
