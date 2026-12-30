# PaperFetch

**An AI agent skill for finding and downloading academic papers.**

[简体中文](README.md) · [Download the latest release](https://github.com/Funny1Potato/PaperFetch/releases/latest) · [Full guide](GUIDE.en.md)

Give your agent a title, a paper link or a list of DOIs. PaperFetch looks for open copies first and can use your institution’s authorized Elsevier and Wiley APIs to save full text locally.

- **Search** by title or keyword, or supply a DOI, PMCID, arXiv ID or supported article link.
- **Download** PDFs from publishers, CORE or Semantic Scholar, and XML from Europe PMC, the PMC manuscript dataset or EFetch. Author manuscripts and copies of unverified editions are labeled separately.
- **Handle supplements**: list from local XML, retrieve Europe PMC bundles, select individual PMC files or find linked Zenodo and BioStudies records. Resume or import files separately and optionally summarize table structure offline.
- **Create reading PDFs** from structured Elsevier full-text XML, placing original figures near the paragraphs that discuss them.
- **Process lists** from TXT or CSV, resume by paper, reuse cached files and name copies from citation metadata.
- **Keep credentials local.** Keys are encrypted on your computer. You do not need to paste them into chat.

**v0.4.0** pauses online access to bioRxiv, medRxiv and Figshare. Offline preprint JATS imports and checks or imports against existing Figshare inventories remain available.

## 🚀 Quick start

Requires Windows and [Python 3.10+](https://www.python.org/downloads/windows/). Choose **global** to use the skill across projects under your account, or **project only** for one workspace. You only need one installation.

### Option 1: Ask your agent to install it (recommended)

Copy one of these prompts into your agent.

**Global · all projects for the current user**

```text
Install the PaperFetch academic paper skill globally for my user account.
Repository: https://github.com/Funny1Potato/PaperFetch

Follow your own skill discovery rules. Copy the entire .agents/skills/paper-fetch
folder into your user-level skills directory, not just this project.
Ask before overwriting an existing installation.

Check Python, install the optional PDF dependencies and check for Chrome or Edge.
Create a shortcut to launch settings.py from the installed skill folder.
Run the installed paper.py doctor command. Tell me where you installed the skill,
how to verify it is loaded and where I can configure keys. Do not read or display keys.
```

**Project only · current workspace**

```text
Install paper-fetch from https://github.com/Funny1Potato/PaperFetch.
Copy the complete skill into this project’s skills directory only.
Do not change global settings or overwrite an existing skill without asking.
Keep the settings tool accessible, install the PDF dependencies, run
paper.py doctor and tell me how to use the skill in this project.
```

### Option 2: Install manually

[Download and extract PaperFetch](https://github.com/Funny1Potato/PaperFetch/releases/latest). Copy the **entire** `.agents/skills/paper-fetch` folder into the appropriate directory below.

| Agent | Global directory | Project directory |
| --- | --- | --- |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | `~/.dsh/skills/` | `.agents/skills/` |
| [Codex](https://developers.openai.com/codex/skills/) | `~/.agents/skills/` | `.agents/skills/` |
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/` | `.claude/skills/` |
| Other agents | Your agent’s user-level skills directory | Its project-level skills directory |

`~` is your home folder, for example `C:\Users\YourName`. Project paths are relative to the project root. The result should end in `skills/paper-fetch/SKILL.md`.

Basic search and downloads need no extra Python packages. For illustrated PDFs, install Chrome or Edge and run this in the installed `paper-fetch` folder:

```powershell
python -m pip install -r requirements-reading.txt
```

Start a new agent session and ask:

> Check whether the paper-fetch skill is loaded and run its environment check.

## 🔑 Configure API keys

**Most open routes need no keys.** To configure an optional service, double-click `文献下载设置.cmd` in the original extracted folder, or ask your agent:

> Open the PaperFetch settings window for me.

Under **密钥与目录** (Keys and folder), fill in only what you need and click **保存设置** (Save). Projects under the same Windows account share these settings.

After upgrading, use the new settings panel. Saving from an older panel can remove CORE and Semantic Scholar keys because it does not recognize those fields.

| Source | What to enter | Where to get it |
| --- | --- | --- |
| Elsevier | API key; Insttoken only if provided by your institution | [Get a key](https://dev.elsevier.com/apikey/manage) |
| Wiley | TDM token | [Get a token](https://onlinelibrary.wiley.com/library-info/resources/text-and-datamining) |
| OpenAlex | API key | [Get a key](https://openalex.org/settings/api) |
| Unpaywall | Contact email | [API information](https://unpaywall.org/products/api) |
| CORE | API key (metered) | [Get a key](https://core.ac.uk/services/api) |
| Semantic Scholar | Optional; required for automatic lookup | [Get a key](https://www.semanticscholar.org/product/api) |
| PMC, Europe PMC, arXiv, PLOS, Frontiers, MDPI, APS, eLife | None | [Sources](GUIDE.en.md#additional-full-text-sources) |

Elsevier and Wiley require the relevant institutional permissions and network access. Campus browser access alone does not guarantee API access. Some OpenAlex requests use account credits.

## Example prompts

**Find papers**

> Use paper-fetch to find research on food flavor analysis from the past three years. List the titles, journals, years and DOIs. Wait for me to select papers before downloading.

**Download one paper**

> Download this paper. Prefer the original PDF. If only Elsevier XML is available, keep it and also make a reading PDF with the original figures alongside the text.

**Work through a list**

> Download the papers in my DOI list to a papers folder in this project. Use the year, first author and title from the list to name copies. Report anything you could not retrieve and why.

**Discover linked data**

> Look up this DOI in Zenodo and BioStudies. List verified relationships, filenames, sizes and file references before downloading anything.

**Use with Zotero**

> Check my chosen Zotero collection and download missing full texts. Show the matches between files and items, then wait for my confirmation before attaching them.

Zotero integration requires separate Zotero tools in your agent. PaperFetch itself does not access your library.

## License

The [MIT License](LICENSE) covers the code and documentation. Papers and figures remain subject to publisher and institutional terms.
