# PaperFetch

[简体中文](README.md) · [Agent Skill](.agents/skills/paper-fetch/SKILL.md) · [Download v0.1.0](https://github.com/Funny1Potato/PaperFetch/releases/tag/v0.1.0)

A Windows tool for researchers and AI agents. Search by title, download open or institutionally authorized articles, and turn structured Elsevier XML into a reading PDF with the original figures near the paragraphs that reference them. The CLI returns JSON, not article text. No server, DSH installation, or browser login is required. The settings window and diagnostics are in Chinese.

## Try an open paper without credentials

Extract the entire release, including `.agents`. Open PowerShell at the project root. Use Python 3.10+ on Windows; replace `py -3` with `python` if needed. The basic CLI uses only the standard library.

```powershell
$pf = ".agents/skills/paper-fetch/paper.py"
py -3 -B -X utf8 $pf doctor
py -3 -B -X utf8 $pf search "black tea aroma" --limit 5
py -3 -B -X utf8 $pf download PMC10740037 --source pmc --format pdf --output-dir papers
```

`doctor` is offline. Check `ok` for the base CLI and `reading_ready` for the optional print environment. `configured` does **not** verify access. `status` shows the output directory and credential flags. Successful downloads return `results[].path`. Check the actual PDF and article version before relying on them.

## Identifiers and sources

- Pass a DOI, PMCID or arXiv identifier. DOI resolver links, Wiley Online Library `/doi/` links (including `full`, `abs`, `pdf`, `epdf`), and arXiv `/abs/` or `/pdf/` links are parsed locally. The pasted page is never fetched. Remove trailing citation punctuation; if it is part of the DOI, explicitly use `doi:10.…` rather than a URL.
- `search` uses Crossref or `--db europepmc` (1–20 results). Check `warnings` for incomplete records. Verify the title, year and version before selecting an identifier.
- `download` checks the requested caches first. For fresh requests, `--source auto` tries open PDFs, then a matching publisher API for recognized DOI prefixes, then supported full-text XML. Use `--format pdf` or `--format xml` to disallow the other format. `--refresh` fetches again and replaces the corresponding cached file only after validation.
- `--source oa` excludes publisher subscription APIs. Narrow down further with `pmc`, `plos`, `arxiv`, `unpaywall` or `openalex`. Some services require credentials or may be metered. A public preprint is not necessarily the final journal article.

## Configure a service only if you need it

Run `py -3 -B -X utf8 .agents/skills/paper-fetch/settings.py` with Tcl/Tk installed, or double-click [the Windows launcher](文献下载设置.cmd). In **密钥与目录** enter only the required fields, choose a local folder and click **保存设置**. Blank fields preserve saved values; **清除** removes them on save. **单篇试下载** refreshes the selected article and may use quota. **环境自检** checks the environment.

| Service | What you need |
| --- | --- |
| [PMC](https://pmc.ncbi.nlm.nih.gov/tools/cloud/), [arXiv](https://arxiv.org/), [PLOS](https://journals.plos.org/) | No keys; only supported open records and journals. PMC can also return JATS XML. |
| [Unpaywall](https://unpaywall.org/products/api) | A contact email is sent with the DOI. Only supported public repositories are fetched. |
| [OpenAlex](https://developers.openalex.org/download/full-text-pdfs) | A key. Queries and PDF downloads can use metered credits. |
| [Elsevier](https://dev.elsevier.com/apikey/manage) | An API key, [Article Retrieval access](https://dev.elsevier.com/documentation/FullTextRetrievalAPI.wadl), and the required institution, network and format entitlements. Only enter an Insttoken if provided. Single-page or unverified PDFs are rejected; auto format can fall back to full-body XML. |
| [Wiley](https://onlinelibrary.wiley.com/library-info/resources/text-and-datamining) | A TDM token and applicable network, license and subscription access. PDF only, no separate supplements. Requests are spaced at least ten seconds apart. |

Campus browser access does not establish API access. Use `--source elsevier` or `--source wiley` with a known subscribed DOI and `--refresh` to test that specific API, rather than a cache or open source. A 401/403/404, timeout or missing open copy is not proof that a paper does not exist.

## Work through a list

Use a UTF-8 TXT (one identifier per line, blank lines and `#` comment lines ignored), or a UTF-8 CSV with exactly one identifier column: `id`, `doi`, `pmcid` or `arxiv`. Optional metadata columns drive citation naming without extra lookups. For example, save this as `papers.csv`:

```csv
id,year,author,journal,title
PMC10740037,2023,Author,Journal,"Local label, sample 1"
PMC12719204,2025,Author,Journal,Local label 2
```

The optional fields above are **example labels, not bibliographic records**. Use the first author in `author`.

```powershell
py -3 -B -X utf8 $pf download --input-file papers.csv --source pmc --format pdf --output-dir papers --name-style citation --progress --resume
```

- `--output-dir` is local to this command. `--name-style citation` creates a separate, sanitized copy under `named/` with a short content digest. The canonical cache stays at `path`; `named_path` points to the copy. Missing labels can produce `naming_warning`. If copying fails, check `download` for the already saved result.
- Pass up to 20 identifiers directly, or a list up to 1 MiB and 500 entries with `--resume`. Each run attempts up to 20 new or failed rows, sequentially. Run the same command again after `stopped: batch_limit`. Unseen rows precede retries. Files are rechecked before reusing them; this is per-article recovery, not partial-byte recovery. Do not run concurrent writers for the same queue.
- `--resume` requires a list and cannot be combined with `--refresh`. Keep `queue-*.paperfetch.json` in the output folder. Edited rows or different source, format or naming options select a different queue. `--progress` writes one JSON event per processed row to stderr.
- HTTP 429 stops the run immediately. Respect the service cooldown before resuming; do not loop on failures. `not_attempted` counts rows not processed in that run. Results use 1-based list indices, not physical file line numbers.

## Illustrated PDF reading editions

Install the optional packages into the same Python environment and install Chrome or Edge. Chrome/Edge prints locally with an isolated temporary profile. No browser session is used to retrieve full text.

```powershell
py -3 -m pip install -r .agents/skills/paper-fetch/requirements-reading.txt
py -3 -B -X utf8 $pf doctor
py -3 -B -X utf8 $pf convert "papers/article.xml" --offline
py -3 -B -X utf8 $pf download 10.1016/j.foodchem.2024.139772 --source elsevier --reading-pdf
```

The last command requires authorization. `--reading-pdf` requires auto format. It keeps native PDFs unchanged, skips PMC XML, and converts eligible Elsevier XML only. It never expands the selected source scope. The XML is retained (`download.path`). `edition: reading` denotes a reflowed PDF, not a publisher facsimile. Pagination differs; separate supplements are not included.

For local XML, use **XML 转阅读版** or `convert`. The GUI defaults to offline; the CLI needs `--offline` for local-only mode. Provide original JPEGs in `article.images/` beside `article.xml`, e.g. `gr1_high.jpg` or `gr1_standard.jpg` as specified by the object manifest. Online mode can request missing images using the [Elsevier Object Retrieval API](https://dev.elsevier.com/documentation/ObjectRetrievalAPI.wadl), consuming quota. Unsupported structures, missing images and ambiguous figure placement fail rather than silently omitting content.

Keep the generated ` [阅读版].pdf` with its `.pdf.paperfetch.json` sidecar. Linked downloads reuse validated pairs; manual conversion refuses existing output unless you explicitly pass `--overwrite`. For a conflict, prefer a new `--output-dir`.

## Agent integration and Zotero

Copy `.agents/skills/paper-fetch/` and the launcher together into a project whose agent supports project skills. Other agents can invoke the CLI directly with an argument array. Treat all external strings as data; never interpolate them into shell commands. Exit `0` indicates success, `1` can include partial results, and `2` indicates argument parsing errors (possibly no JSON). Check `results[].ok`, `source`, `format`, `cached`, `attempts` and `path` individually.

Zotero is optional. PaperFetch does not access your library. Drag the PDF onto the correct existing item, or explicitly ask an agent with a separate Zotero connector to verify the DOI and parent, skip duplicates and attach only approved files. Check whether storage and sync are allowed under your license.

## Privacy, tests and license

Search terms and identifiers go to selected services. Credentials are stored under the current Windows account using DPAPI; all copies under that account share settings. Programs running as that user may still access them. Downloads, progress files and receipts are not encrypted. Keep credentials, papers, personal paths and raw logs out of issues and commits. Never upload licensed text to a model or third party without permission. Follow [Elsevier terms](https://dev.elsevier.com/tdm_service.html), [Wiley terms](https://onlinelibrary.wiley.com/terms-and-conditions) and institutional retention rules.

```powershell
py -3 -B -X utf8 -m unittest discover -s .agents/skills/paper-fetch -v
```

Tests use synthetic fixtures and mock network requests. [MIT](LICENSE) covers the code, not papers, figures, API access, or third-party software.
