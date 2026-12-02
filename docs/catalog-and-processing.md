# Catalog evidence and document processing

Use the [architecture guide](architecture.md) for the complete flow and
[CONTRIBUTING](../CONTRIBUTING.md) for setup. This guide explains where source
meaning, admission checks, and evidence belong when changing that flow.

## Keep selection decisions in the catalog

The source adapter supplies an immutable source-native release. A pinned policy
defines its document universe and interprets its rows. Supporting docket or
Federal Register lookups enrich that universe; they do not silently add documents
to it. The builder retains selected, excluded, deleted, unavailable, and failed
outcomes, with reasons and counts that can be reconciled against the source.

[`SourceCatalogItem`](../src/docspec/domain/source_catalog.py) is the catalog's
full evidence row. Its `to_processing_item()` method produces the smaller
`SourceItem` used for processing. Keep candidate selection, source paths, and
interpretations in the full row even when downstream processing needs only the
selected file. A failed interpretation must remain an accountable outcome.

Source policies own joins, normalization, selection, and provenance. In
particular, a field's source path identifies the observation used for that
field; a general item-level provenance label cannot replace it. Preserve raw
observations when interpreting malformed or ambiguous values. Changing selection
meaning or output identity requires reviewing the policy and schema pins, not
just changing a serializer.

The [catalog builder](../src/docspec/adapters/catalog_artifact/builder.py) uses
bounded staging and deterministic row ordering. Keep its one-pass source reads,
SQLite workspace, and digest framing intact when changing policy execution.
See [policy admission tests](../tests/test_source_catalog_policy.py),
[row tests](../tests/test_source_catalog_rows.py), and
[serial/worker equivalence tests](../tests/test_source_catalog_workers.py).

## Choose the verification depth deliberately

The [catalog reader](../src/docspec/adapters/catalog_artifact/reader.py) exposes
two operations. `open_snapshot()` admits pinned artifacts and their receipts,
then supplies rows with checks during iteration. `verify_snapshot()` also
rederives the complete sealed row evidence. It memoizes successful verification
for the exact catalog identity and digest within that reader instance.

A constructed reference proves that its fields have valid shapes. It does not
prove that the referenced bytes exist or satisfy their declared meaning. Use
the appropriate reader and full gate before relying on a catalog for publication.
The descriptor-pinned [catalog store](../src/docspec/adapters/source_catalog_store/)
owns directory identity checks, safe staging, and pointer advancement. Its
filesystem checks are part of the behavior; replacing them with generic path
helpers would weaken that behavior.

## Create a policy member through the CLI

`docspec source-catalog write-policy` builds a policy through its application
owner, checks its canonical round trip, and exclusively creates the output.
The parent output directory must exist. Existing files and symlinks are refused.
The command also prints the written member as JSON.

```sh
uv run --frozen --extra dagster docspec source-catalog write-policy \
  --policy regulations-gov --input fields.json --output member.json
```

For `regulations-gov`, the input object requires `document_input` and
`agency_names`. Each input selector has exactly `sourceSystemId`,
`sourceSystemVersion`, `scopeId`, `schemaName`, and `schemaVersion`, using the
identities in the source release. A build refuses an input whose rows state a
schema version the policy does not read for that scope and schema name (the
Federal Register lookup names the version its release states), rather than
building a catalog without them. `agency_names` is either an object mapping
agency IDs to names or a JSON file path resolved relative to `fields.json`.
Optional fields are `docket_input`, `federal_register_input`, `comment_input`,
`sample`, `max_selected_items`, `language`, and `source_url_template`. Omitted
fields use the policy defaults. Selectors and samples use the policy owners'
closed shapes; see [the selector](../src/docspec/ports/source_catalog.py) and
[sample policy](../src/docspec/application/regulations_gov_catalog/sampling.py).

For `federal-register`, use `--policy federal-register` and supply
`expected_source_system_id` in the input object. These fields configure a policy;
the resulting member contains its sealed identity and settings. Use the
[CLI owner](../src/docspec/cli/catalog_policy.py) and
[command tests](../tests/test_catalog_policy_cli.py) when changing this interface.
Catalog build and verification commands live in
[`cli/source_catalog.py`](../src/docspec/cli/source_catalog.py).

Federal Register policy `1.4.0` accepts source schemas `1.1`, `1.2`, and `1.3`.
Each release declares one version. Fields added in `1.2` and `1.3` stay in the
item's native facts. The policy selects the first usable format in this order:
publisher-stated XML, body HTML, landing-page HTML, then PDF.
All offered families and source fields remain evidence; `html_url` remains the
normalized landing-page reference. HTML/PDF are alternatives when XML is absent,
not automatic retries after an XML download fails. No XML URL is constructed.
Agency normalization uses an explicit publisher slug or numeric ID. A printed
`raw_name` without either stays in the original facts and unparseable-field
evidence; it no longer becomes an agency identifier. This changes future
catalog policy output, not already retained catalogs.
Regulations.gov policy `1.3.0` uses raw schema `1.0` for its own records and accepts
the same three Federal Register source schema versions for its optional lookup.
Rebuild previous policy members under the installed policy before new runs.

Regulations.gov files take priority over a joined Federal Register document.
When that lookup supplies the body, the catalog selects one representation using
the same XML-first order. Every usable offer stays in the catalog evidence;
only the selected body enters the fetch list. Ambiguous Federal Register filings
remain unmatched. A failed download does not trigger another format automatically.

## Preserve evidence across acquisition, extraction, and segmentation

A [content fetcher](../src/docspec/ports/content_fetcher.py) supplies a stream
and metadata. Execution writes the captured blob, checks declared byte count and
digest when present, and records capture evidence. The
[fetcher adapters](../src/docspec/adapters/content_fetchers/) separately own
local files, HTTPS, S3, and routing. Keep provider errors, stream cleanup, and
capture verification at their respective owners.

Extraction turns captured bytes into a representation and coordinates that
trace back to those bytes. See [representation choices](representations.md) for
supported defaults, visible-text experiments, PDF/image limits, and coordinate
inspection. `DefaultExtractorRegistry` selects text, HTML, XML, JSON, image,
or lazy PDF extraction. An experiment can choose `VisibleTextExtractor` with
`VisibleTextBlockSegmenter`; the executor records the injected implementations.
That adapter already connects the lower-level HTML/XML parsers to current
`ExtractionResult` evidence. Export reads retained outputs and does not run a
second extraction pipeline.

Text segments use half-open UTF-8 byte ranges: the start is included and the end
is excluded. Preserve exact coordinate round trips for non-ASCII text, tokenizer
identity, segment limits, and coverage or exclusion evidence. The
[extraction implementations](../src/docspec/processing/extraction.py),
[visible-text extraction](../src/docspec/processing/visible_text.py), and
[bounded segmenter](../src/docspec/processing/bounded_segmentation.py) own these
rules. Check changes with [pipeline tests](../tests/test_processing_pipeline.py),
[visible-text tests](../tests/test_visible_text.py), and
[segmentation tests](../tests/test_bounded_segmentation.py).
