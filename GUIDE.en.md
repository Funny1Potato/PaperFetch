# PaperFetch · User guide

[Back to the project](README.en.md) · [简体中文](PaperFetch%20使用说明.md)

## Command line

From the extracted project folder, open PowerShell. If your installation uses `python` instead of `py -3`, use that command consistently. The basic CLI requires Windows and Python 3.10 or later.

```powershell
$pf = ".agents/skills/paper-fetch/paper.py"
py -3 -B -X utf8 $pf doctor
$query = Read-Host "Enter keywords or an article title"
py -3 -B -X utf8 $pf search $query --limit 5
$id = Read-Host "Enter your DOI, PMCID, or arXiv ID"
py -3 -B -X utf8 $pf download $id --source oa --format pdf --output-dir papers
```

`doctor` is offline. Check `ok` for the base CLI and `reading_ready` for the optional print environment. `configured` does **not** verify access. `status` shows the output directory and credential flags. Successful downloads return `results[].path`. Check the actual PDF and article version before relying on them.

## Identifiers and sources

- Pass a DOI, PMCID or arXiv identifier. DOI resolver links, Wiley Online Library `/doi/` links (including `full`, `abs`, `pdf`, `epdf`), and arXiv `/abs/` or `/pdf/` links are parsed locally. The pasted page is never fetched. Remove trailing citation punctuation; if it is part of the DOI, explicitly use `doi:10.…` rather than a URL.
- `search` uses Crossref or `--db europepmc` (1–20 results). Check `warnings` for incomplete records. Verify the title, year and version before selecting an identifier.
- Crossref resolves a bare DOI, a `doi:` identifier or a DOI link as a single exact record. For longer English titles it ranks up to 40 candidates locally and deduplicates DOIs. `ambiguous_title` means more than one DOI matched the normalized title, even if `--limit 1` hides other matches. Check the year, journal and edition. Short keywords, Chinese terms and Europe PMC keep the index order.
- `download` checks the requested caches first. For fresh requests, `--source auto` tries open PDFs, then a matching publisher API for recognized DOI prefixes, then supported full-text XML. Use `--format pdf` or `--format xml` to disallow the other format. `--refresh` fetches again and replaces the corresponding cached file only after validation.
- `--source oa` excludes publisher subscription APIs. Use `pmc`, `plos`, `arxiv`, `unpaywall`, `openalex` or one of the sources below to restrict the search. Some services require credentials or may be metered. A public preprint is not necessarily the final journal article.

## Additional full-text sources

Version 0.4.0 adds three routes. These commands are alternatives, not a sequence:

```powershell
py -3 -B -X utf8 $pf download $id --source core --format pdf
py -3 -B -X utf8 $pf download $id --source semanticscholar --format pdf
py -3 -B -X utf8 $pf download $id --source europepmc --format xml
```

CORE and Semantic Scholar require matching DOI metadata. They do not follow arbitrary URLs or DOI landing pages. A PDF with `edition: unverified` may be a manuscript or preprint; verify it before calling it the published version. `no_archive_pdf` means no supported repository URL was available. `auto` and `oa` can reuse cached copies but query these two services only with their respective keys.

Semantic Scholar may try one arXiv alternative from the same open record after a timeout, a truncated file or selected server errors. If the record gives an exact APS DOI resolver and an arXiv ID, only the arXiv copy is requested. A repository copy is not necessarily the published version. Authentication failures, challenges, throttling and TLS errors do not trigger another repository request.

CORE uses `deleted: "ALLOWED"` for active records. Only outputs with `fulltextStatus: "enabled"` contribute alternate HTTPS PDF links from trusted repositories. No CORE key is sent to repositories. An `http_403` attempt mentioning browser verification means the CORE file host presented a challenge. PaperFetch does not retry that mirror through the metered endpoint. This is not proof of an invalid API key; try another authorized source.

Europe PMC resolves a DOI or PMCID to a unique open record and checks the JATS identity and body. It can also supply XML when the PMC cloud route cannot. It is excluded from `--format pdf` and `--reading-pdf`.

`auto` and `oa` check local caches first. For matching DOIs, they then try the publisher directly before other open sources. The following four publishers require no keys. HTTP 429 stops the batch.

| Source | Output | Conditions |
| --- | --- | --- |
| [Frontiers](https://www.frontiersin.org/open-access-agreements/faq-institutions) `frontiers` | PDF | Standard Frontiers journal DOIs. |
| [MDPI](https://www.mdpi.com/openaccess) `mdpi` | PDF | Supply a DOI. Verify the open license and canonical MDPI article path. |
| [APS Harvest](https://harvest.aps.org/docs/harvest-api) `aps` | PDF | Matching DOI and explicit Creative Commons flag. No accepted-manuscript substitution. |
| [eLife](https://elifesciences.org/inside-elife/6933fe8e/resources-for-developers) `elife` | PDF | A unique registered version of record, not a guessed version or preprint. |

MDPI and eLife send the DOI to [Crossref](https://www.crossref.org/documentation/retrieve-metadata/text-and-data-mining/) to check for an active CC BY, CC BY-SA or CC0 license for the version of record. eLife also requires a unique, matching text-mining PDF link. `no_oa_license` and `no_tdm_pdf` indicate insufficient registry evidence, not necessarily a paywall.

Selected Frontiers, eLife and APS (`link.aps.org`) links are parsed locally. For MDPI, supply a DOI. These four sources download article PDFs only, not supplements. To check one publisher, for example, run `py -3 -B -X utf8 $pf download $id --source mdpi --format pdf` with an MDPI DOI.

### PMC manuscripts, EFetch and offline preprints

These two XML-only sources are explicit choices in the CLI and test panel. No new key is needed. They are excluded from `auto`, `oa`, `--format pdf` and `--reading-pdf`.

| Source | Selection |
|---|---|
| [PMC author manuscripts](https://pmc.ncbi.nlm.nih.gov/tools/amdataset/) `pmcmanuscript` | DOI or PMCID. Require a unique manuscript among at most eight versions, matching metadata, license, XML and official checksum. `author_manuscript` is not a version of record. `TDM` does not imply redistribution rights. |
| [PMC EFetch](https://pmc.ncbi.nlm.nih.gov/tools/developers/) `efetch` | DOI or PMCID. Check identity and retraction flags via Europe PMC, keep the original single-article XML including any `pmc-articleset` wrapper. The edition is `unverified` unless explicitly marked as a manuscript. |

```powershell
py -3 -B -X utf8 $pf download PMC9675396 --source pmcmanuscript
py -3 -B -X utf8 $pf download PMC8270360 --source efetch
```

Keep the `.xml.paperfetch.json` receipt next to the XML. Cache checks validate SHA-256, identity and edition offline, not later withdrawals or versions. Use `--refresh` only when explicitly requested. Refusals, throttling and missing or restricted XML do not establish that a paper does not exist.

**Online access to bioRxiv and medRxiv is paused.** Local cache verification still works. With no valid cache or when refreshing, legacy requests return `source_disabled` without contacting either service.

Set `$xml` to the path of an authorized local JATS file and `$preprint` to the corresponding preprint DOI. Run `py -3 -B -X utf8 $pf import-preprint $xml --source biorxiv --doi $preprint --output-dir papers` (or `medrxiv`). Import checks the DOI, server, version, open license and body offline. It does not replace a conflicting file. The default destination is beside the input. `acquisition: local_import` does not certify that the version is current. Use the same output directory for cache reuse.

## Configure a service only if you need it

Run `py -3 -B -X utf8 .agents/skills/paper-fetch/settings.py` with Tcl/Tk installed, or double-click [the Windows launcher](文献下载设置.cmd). In **密钥与目录** enter only the required fields, choose a local folder and click **保存设置**. Blank fields preserve saved values; **清除** removes them on save. **单篇试下载** refreshes the selected article and may use quota. **环境自检** checks the environment.

| Service | What you need |
| --- | --- |
| [PMC](https://pmc.ncbi.nlm.nih.gov/tools/cloud/), [arXiv](https://arxiv.org/), [PLOS](https://journals.plos.org/) | No keys; only supported open records and journals. PMC can also return JATS XML. |
| [Unpaywall](https://unpaywall.org/products/api) | A contact email is sent with the DOI. Only supported public repositories are fetched. |
| [OpenAlex](https://developers.openalex.org/download/full-text-pdfs) | A key. Queries and PDF downloads can use metered credits. |
| [CORE](https://core.ac.uk/services/api) `core` | Requires a key. Checks up to five outputs per DOI. Tries original repository PDFs before CORE mirrors (two direct links total), then at most one [CORE file API request](https://api.core.ac.uk/docs/v3). Lookups and downloads may consume quota. |
| [Semantic Scholar](https://www.semanticscholar.org/product/api) `semanticscholar` | A key is optional when explicitly selected. Anonymous calls share a rate-limited pool. |
| [Europe PMC](https://europepmc.org/RestfulWebService) `europepmc` | No key. Open JATS article XML or a separate supplementary ZIP. |
| [Elsevier](https://dev.elsevier.com/apikey/manage) | An API key, [Article Retrieval access](https://dev.elsevier.com/documentation/FullTextRetrievalAPI.wadl), and the required institution, network and format entitlements. Only enter an Insttoken if provided. Single-page or unverified PDFs are rejected; auto format can fall back to full-body XML. |
| [Wiley](https://onlinelibrary.wiley.com/library-info/resources/text-and-datamining) | A TDM token and applicable network, license and subscription access. PDF only, no separate supplements. Requests are spaced at least ten seconds apart. |

Older versions share the Windows vault but do not know the new keys. Avoid saving from an older settings panel after entering the new keys.

Campus browser access does not establish API access. Use `--source elsevier` or `--source wiley` with a known subscribed DOI and `--refresh` to test that specific API, rather than a cache or open source. A 401/403/404, timeout or missing open copy is not proof that a paper does not exist.

On Windows, anonymous EBI API, BioStudies and ACL PDF connections can use WinHTTP once if the initial connection times out, resets or ends unexpectedly **before** sending HTTP data. Both clients validate certificates. Certificate errors and responses never trigger this switch. Europe PMC uses a 60-second read timeout for article XML and 90 seconds for a ZIP.

`doctor` lists paused routes in `disabled_online_sources`. A `source_disabled` error does not mean a paper or supplement is missing. HTTP 429 pauses the batch; follow the wait hint if a valid `Retry-After` is supplied. Stop at a browser challenge (`http_403` with a verification message, or `browser_challenge`) and check access manually. A failed inventory does not prove the absence of supplements.

For fixed API and file origins, HTTP 429 persists the `Retry-After` deadline across commands for this Windows user. An absent or invalid delay defaults to 60 seconds. Local tracking is capped at 24 hours; respect longer server instructions. During cooldown the command reports the remaining wait without making a request or scheduling a retry.

## Work through a list

Use a UTF-8 TXT (one identifier per line, blank lines and `#` comment lines ignored), or a UTF-8 CSV with exactly one identifier column: `id`, `doi`, `pmcid` or `arxiv`. Optional metadata columns drive citation naming without extra lookups. For example, save this as `papers.csv`:

```csv
id,year,author,journal,title
YOUR_FIRST_DOI,2024,Author,Journal,"Local label, sample 1"
YOUR_SECOND_DOI,2025,Author,Journal,Local label 2
```

Replace both DOI placeholders with your identifiers before running the command. The optional fields above are **example labels, not bibliographic records**. Use the first author in `author`.

```powershell
py -3 -B -X utf8 $pf download --input-file papers.csv --source oa --format pdf --output-dir papers --name-style citation --progress --resume
```

- `--output-dir` is local to this command. `--name-style citation` creates a separate, sanitized copy under `named/` with a short content digest. The canonical cache stays at `path`; `named_path` points to the copy. Missing labels can produce `naming_warning`. If copying fails, check `download` for the already saved result.
- Pass up to 20 identifiers directly, or a list up to 1 MiB and 500 entries with `--resume`. Each run attempts up to 20 new or failed rows, sequentially. Run the same command again after `stopped: batch_limit`. Unseen rows precede retries. Files are rechecked before reusing them; this is per-article recovery, not partial-byte recovery. Do not run concurrent writers for the same queue.
- `--resume` requires a list and cannot be combined with `--refresh`. Keep `queue-*.paperfetch.json` in the output folder. Edited rows or different source, format or naming options select a different queue. `--progress` writes one JSON event per processed row to stderr.
- HTTP 429 stops the run immediately. Respect the service cooldown before resuming; do not loop on failures. `not_attempted` counts rows not processed in that run. Results use 1-based list indices, not physical file line numbers.

## Supplements without another article request

Use the CLI or ask the agent to list attachments offline first, then fetch only the selected missing files. These options require v0.2.0 or later.

```powershell
$xml = Read-Host "Local XML file"
py -3 -B -X utf8 $pf download $xml --list-supplements
py -3 -B -X utf8 $pf download $xml --supplements
py -3 -B -X utf8 $pf download $xml --supplements --ref mmc2
py -3 -B -X utf8 $pf download --input-file papers.txt --supplements --resume --progress
```

- `--list-supplements` is local and read-only (up to 20 papers, no `--resume`). `--supplements` never requests an article PDF or XML. Do not combine either with refresh, a specific article format, reading editions or citation naming. Pass a local XML/NXML path or an identifier. Relative paths use the current directory. XML outputs default to the input folder; identifiers use the configured cache. `--output-dir` selects another folder for both cache lookup and output. Select a specific XML or source when versions differ.
- **Elsevier** matches `e-component` locators to `mmcN` objects, excluding figure renditions and author manuscripts. With just a DOI/PDF or missing names it can request the [object inventory](https://dev.elsevier.com/sd_object_retrieval_views.html) and files via the [Object Retrieval API](https://dev.elsevier.com/documentation/ObjectRetrievalAPI.wadl). These requests require entitlements and can consume object quota.
- **PMC** matches JATS supplement paths against the [verified OA version](https://pmc-oa-opendata.s3.amazonaws.com/README.txt), not all media. Without XML, specify a known `--source pmc --pmc-file $relative` alongside the identifier and `--supplements`. For ambiguous versions, it checks local file digests against up to eight recent releases and stops if unresolved.
- **Europe PMC**: `download $id --source europepmc --supplements` fetches metadata and an official ZIP only. Use a DOI or PMCID, not local XML. A negative `hasSuppl` flag skips the ZIP request. Repeat with the same ID and folder to revalidate the cache, or use `--list-supplements` instead of `--supplements` to inspect local receipts offline (`no_inventory` if absent). Lists support `--resume`. No manual import or `--pmc-file`.
  `bundle_successes: 1` means one ZIP passed container, path, decompression-limit and CRC checks. It is not extracted. Use `supplements[0].path`. The bundle may include figures; `attachment_successes: 0` and `inventory_incomplete: true` mean no individual supplements or completeness were verified.
- **Wiley** accepts local WileyML/JATS with `--source wiley`, or a DOI with an official filename and optional same-DOI Wiley link. No TDM token is sent to the attachment site. Omit `--wiley-url $link` to record a manual handoff. A 403 is not automatically retried. Obtain the original through official channels and import it by its exact filename, using the same identifier or XML and output directory:

```powershell
$id = Read-Host "Wiley DOI"
$name = Read-Host "Official attachment filename"
$link = Read-Host "Official Wiley attachment URL without credentials"
py -3 -B -X utf8 $pf download $id --source wiley --supplements --wiley-file $name --wiley-url $link
$original = Read-Host "Path of the original file"
py -3 -B -X utf8 $pf download $id --source wiley --import-supplement $original
```

See `results[].article` separately from `supplements[]`. `listed` is discovery, `partial` means some files succeeded, and `discovered_not_downloaded` preserves the error and official entry. `imported` means a validated local copy, not a grant of access. Check `warnings` and `inventory_incomplete`; an empty list does not establish absence. `--ref` selects one unique reference or filename.

Keep each `*.supplements/` directory with its unencrypted receipts (identifiers, source, filename, MIME, expected/actual bytes, UTC time, SHA-256, path and validation; unknowns are null). Run the same command to recheck and resume by whole file; originals are not overwritten. Limits: 200 files per article, 96 MiB each. On HTTP 429, `attachment_not_attempted` counts the remaining files and `not_attempted` the remaining papers. Stop and respect the cooldown. Common Office, PDF, ZIP, text, image and media formats are structurally checked, not scanned for malware. Standalone `.xml` attachments and other unsupported formats are listed but not saved (`unsupported_format`). Article XML still works as inventory input.

Optional `py -3 -B -X utf8 $pf summarize-supplement $table` reads a local XLSX or UTF-8 CSV/TSV only (8 MiB, 32 sheets, 250,000 cells total). It never prints cell values, names or paths.

- `rows` includes titles and headers. `header_rows` estimates leading non-data rows from the first six rows, including merged XLSX headings. Numeric, empty, missing and unparsed counts exclude those rows. Formulas are not evaluated; formulas and formatted mean ± error pairs count as unparsed, not missing.
- `column_hints` assigns each one-based column a single hint: `raw_measurement`, `group_mean`, `compound_list`, `identifier`, `statistic`, `sample_measurement` or `unknown`. Sample measurements may be processed, not raw.
- `duplicate_header_hints` flags repeated labels within a parent group. `numbered_group_hints` flags balanced numbered series, not replicates. `replicate_hints` requires explicit replicate labels, consistent unit labels and numeric support in every column. No hint proves independence or sample size.

### Online repository discovery

`--discover-supplements` saves inventories, **not articles or files**. An ordinary article DOI is sent to Zenodo and BioStudies in sequence unless you specify `--source`. The test panel can also query one repository without downloading its files.

| Source | Direct inputs | Matching an article |
|---|---|---|
| [Zenodo](https://developers.zenodo.org/#records) `zenodo` | `zenodo:15274182` or a data DOI | Require the dataset DOI or `isSupplementTo`. A concept ID must resolve to a verified latest version; files use the specific record. |
| [BioStudies](https://www.ebi.ac.uk/biostudies/help) `biostudies` | Accessions such as `S-BSST1` or `E-MTAB-1` | Require the DOI or PMCID in a Publication section. External file lists are not expanded. |
| PMC OA candidates `pmcmedia` | Explicit PMCID only | Require a unique open, non-retracted release. List only supported files with a supplement marker and an MD5. Not an exhaustive inventory. |

```powershell
$id = Read-Host "Article DOI or a direct ID such as zenodo:15274182"
py -3 -B -X utf8 $pf download $id --discover-supplements
$source = Read-Host "Source of the match, e.g. zenodo"
py -3 -B -X utf8 $pf download $id --source $source --list-supplements
$ref = Read-Host "Copy the selected file ref"
py -3 -B -X utf8 $pf download $id --source $source --supplements --ref $ref
```

- Each repository checks at most five candidate records using structured links, never title similarity. Native identifiers, recognized native DOIs and PMCIDs target only their applicable service. Limit: 200 files per repository inventory, 96 MiB each. `supported` reflects only the format and reported size.
- Review `supplements[].source/record/ref/filename/expected_bytes`. `listed` does not mean downloaded. For combined queries inspect `repositories[]` and `repositories_not_attempted`. Partial failures preserve matches; 429 stops the batch. Warnings, `inventory_incomplete` or empty results do not prove no other data exist.
- Specify the source to download. Online transfers recheck attribution. `pmcmedia` requires one explicit selection. Elsewhere, omitting `--ref` attempts all candidates for that source. Select by `ref` and rediscover after a version or digest change. Use the same identifier, source and directory for reuse, `--resume` or offline `--import-supplement`. Verify size and official MD5 when supplied, plus local SHA-256. No saved URL authorizes a request.

If a Europe PMC ZIP transfer fails, `alternatives` can suggest separate repositories. Use `download PMC8497572 --source pmcmedia --discover-supplements` and then the same ID and source with `--supplements --ref $ref`. Rediscover with `--source biostudies` for an independent check. Individual files do not count as the official ZIP.

**Online access to Figshare is paused.** Requests for a live inventory or transfer return `source_disabled`. With an existing inventory, use the same ID, output directory and `--source figshare` with `--list-supplements` to recheck local copies, or `--import-supplement` and `--ref` to import an authorized file with its original name. You cannot create a new Figshare inventory.

## Illustrated PDF reading editions

Install the optional packages into the same Python environment and install Chrome or Edge. Chrome/Edge prints locally with an isolated temporary profile. No browser session is used to retrieve full text.

```powershell
py -3 -m pip install -r .agents/skills/paper-fetch/requirements-reading.txt
py -3 -B -X utf8 $pf doctor
py -3 -B -X utf8 $pf convert "papers/article.xml" --offline
py -3 -B -X utf8 $pf download $id --source elsevier --reading-pdf
```

The last command requires authorization. `--reading-pdf` requires auto format. It keeps native PDFs unchanged, skips PMC and Europe PMC XML, and converts eligible Elsevier XML only. It never expands the selected source scope. The XML is retained (`download.path`). `edition: reading` denotes a reflowed PDF, not a publisher facsimile. Pagination differs; separate supplements are not included.

For local XML, use **XML 转阅读版** or `convert`. The GUI defaults to offline; the CLI needs `--offline` for local-only mode. Provide original JPEGs in `article.images/` beside `article.xml`, e.g. `gr1_high.jpg` or `gr1_standard.jpg` as specified by the object manifest. Online mode can request missing images using the [Elsevier Object Retrieval API](https://dev.elsevier.com/documentation/ObjectRetrievalAPI.wadl), consuming quota. Unsupported structures, missing images and ambiguous figure placement fail rather than silently omitting content.

Keep the generated ` [阅读版].pdf` with its `.pdf.paperfetch.json` sidecar. Linked downloads reuse validated pairs; manual conversion refuses existing output unless you explicitly pass `--overwrite`. For a conflict, prefer a new `--output-dir`.

Definition-list paragraphs are verified individually. `rad` prints as a radical dot (`•`) in its original script position. Single-column equations with one direct `malignmark` per cell align at that mark. Other alignment groups use zero-width markers and may differ from the journal layout.

For `unsupported_structure`, use `results[].index` to identify the input and `diagnostic` for `reason`, `node` and `xml_path` (one-based indices among same-name siblings). Count failures include `check`, `expected` and `actual`. An unknown glyph may include its short `glyph` name. Share only structural details, not licensed content or credentials.

## Agent integration and Zotero

Copy `.agents/skills/paper-fetch/` and the launcher together into a project whose agent supports project skills. Other agents can invoke the CLI directly with an argument array. Treat all external strings as data; never interpolate them into shell commands. Exit `0` indicates success, `1` can include partial results, and `2` indicates argument parsing errors (possibly no JSON). Check `results[].ok`, `source`, `format`, `cached`, `attempts` and `path` individually.

Zotero is optional. PaperFetch does not access your library. Drag the PDF onto the correct existing item, or explicitly ask an agent with a separate Zotero connector to verify the DOI and parent, skip duplicates and attach only approved files. Check whether storage and sync are allowed under your license.

## Privacy, tests and license

Search terms and identifiers go to selected services. Credentials are stored under the current Windows account using DPAPI; all copies under that account share settings. Programs running as that user may still access them. Downloads, progress files and receipts are not encrypted. Keep credentials, papers, personal paths and raw logs out of issues and commits. Never upload licensed text to a model or third party without permission. Follow [Elsevier terms](https://dev.elsevier.com/tdm_service.html), [Wiley terms](https://onlinelibrary.wiley.com/terms-and-conditions) and institutional retention rules.

```powershell
py -3 -B -X utf8 -m unittest discover -s .agents/skills/paper-fetch -v
```

Tests use synthetic fixtures and mock network requests. [MIT](LICENSE) covers the code, not papers, figures, API access, or third-party software.
