# PaperFetch

**为 AI Agent 设计的学术文献检索与下载 Skill。**

[English](README.en.md) · [下载最新版](https://github.com/Funny1Potato/PaperFetch/releases/latest) · [详细使用说明](PaperFetch%20使用说明.md)

把论文题名、链接或 DOI 清单交给 Agent，让它优先查找开放全文，也可以通过学校已授权的 Elsevier 和 Wiley 接口下载论文，保存到本机。

- **文献检索**：按题名或关键词查找论文，支持 DOI、PMCID、arXiv 编号和常见论文链接。
- **全文下载**：通过出版商、CORE 或 Semantic Scholar 找 PDF，从 Europe PMC、PMC 作者稿库或 EFetch 取 XML。作者稿和未核实版别的副本会单独标记。
- **独立补充材料**：从本地 XML 列清单、取 Europe PMC 资料包、按 PMCID 选择 PMC 单件，或按 DOI 查 Zenodo 和 BioStudies。支持按文件续传、导入和本机表格结构统计。
- **XML 转 PDF**：如果 Elsevier 只提供结构化全文 XML，可获取原图并生成阅读版 PDF，插图放在对应段落旁边。
- **批量处理**：导入 TXT 或 CSV 清单，按篇续传，复用已有文件，按书目信息命名。
- **密钥保护**：凭据在本机加密保存，不必发给 Agent。

**v0.4.0** 暂停 bioRxiv、medRxiv 和 Figshare 在线访问。仍可离线导入预印本 JATS，或按已有 Figshare 清单核对和导入附件。

## 🚀 快速安装

适用于 Windows 和 [Python 3.10+](https://www.python.org/downloads/windows/)。经常在不同项目中使用，选**全局安装**；只想在当前项目使用，选**项目级安装**。两种方式任选其一。

### 方式一：让 Agent 自动安装（推荐）

复制下面一段提示词发送给你的 Agent。

**全局安装 · 当前用户的所有项目**

```text
请帮我全局安装 PaperFetch 学术文献下载 Skill。
仓库：https://github.com/Funny1Potato/PaperFetch

请按你自身的 Skill 加载规则，把仓库中的 .agents/skills/paper-fetch
整个文件夹安装到当前用户的全局技能目录，不要只装到当前项目。
如果已有同名技能，请先询问我，不要直接覆盖。

检查 Python 环境，安装 PDF 转排所需的依赖，并检查 Chrome 或 Edge。
为安装目录中的 settings.py 创建一个方便打开的快捷方式。
用安装后的 paper.py doctor 执行环境自检，告诉我安装位置、
如何确认技能已加载，以及在哪里配置 API Key。不要读取或显示密钥。
```

**项目级安装 · 仅当前项目**

```text
请从 https://github.com/Funny1Potato/PaperFetch 安装 paper-fetch。
只把完整技能目录安装到当前项目的 Skills 目录，不改全局配置。
如果已有同名技能，请先询问我。保留配置工具，安装 PDF 转排依赖，
运行 paper.py doctor 自检，并告诉我如何在本项目中使用。
```

### 方式二：手动安装

[下载并解压 PaperFetch](https://github.com/Funny1Potato/PaperFetch/releases/latest)，将 `.agents/skills/paper-fetch` **整个文件夹**复制到对应目录。

| AI Agent | 全局安装目录 | 项目级安装目录 |
| --- | --- | --- |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | `~/.dsh/skills/` | `.agents/skills/` |
| [Codex](https://developers.openai.com/codex/skills/) | `~/.agents/skills/` | `.agents/skills/` |
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/` | `.claude/skills/` |
| 其他 Agent | 对应的用户级 Skills 目录 | 对应的项目级 Skills 目录 |

`~` 表示当前用户的主目录，例如 `C:\Users\你的用户名`。项目级目录从项目根目录算起。复制后应能看到 `skills/paper-fetch/SKILL.md`。

基础检索和下载不需要额外的 Python 包。如需 XML 转 PDF，请确保已安装 Chrome 或 Edge，并在安装后的 `paper-fetch` 文件夹中运行：

```powershell
python -m pip install -r requirements-reading.txt
```

安装后开启新的 Agent 会话，发送：

> 请检查 paper-fetch Skill 是否已加载，并执行环境自检。

## 🔑 配置 API Key

**下载开放论文通常不用配置密钥。** 需要使用下列密钥或邮箱时，双击原始解压目录中的 `文献下载设置.cmd`，或者告诉 Agent：

> 请帮我打开 PaperFetch 的密钥配置窗口。

在「密钥与目录」中自行填写需要的项目，点击「保存设置」。同一 Windows 用户的不同项目可以共用配置。

升级后请用新版设置窗口保存。旧窗口不识别 CORE 和 Semantic Scholar 密钥，再次保存可能清除这两项。

| 数据来源 | 需要填写 | 申请入口 |
| --- | --- | --- |
| Elsevier | API Key；仅在机构提供时填写 Insttoken | [申请密钥](https://dev.elsevier.com/apikey/manage) |
| Wiley | TDM Token | [申请令牌](https://onlinelibrary.wiley.com/library-info/resources/text-and-datamining) |
| OpenAlex | API Key | [申请密钥](https://openalex.org/settings/api) |
| Unpaywall | 联系邮箱 | [API 说明](https://unpaywall.org/products/api) |
| CORE | API Key（按额度使用） | [申请密钥](https://core.ac.uk/services/api) |
| Semantic Scholar | 可选；自动查询需配置 | [申请密钥](https://www.semanticscholar.org/product/api) |
| PMC、Europe PMC、arXiv、PLOS、Frontiers、MDPI、APS、eLife | 无需配置 | [渠道说明](PaperFetch%20使用说明.md#新增全文渠道) |

Elsevier 和 Wiley 还需要相应的机构授权及网络条件。校园网能打开论文，不代表 API 一定能取得全文。OpenAlex 部分请求会消耗账户额度。

## 如何使用

**检索文献**

> 用 paper-fetch 检索近三年关于食品风味分析的研究论文，列出标题、期刊、年份和 DOI，等我选定后再下载。

**下载单篇论文**

> 帮我下载这篇论文，优先获取原始 PDF。如果只有 Elsevier XML，就保留原文件，另做一份插图随正文排版的 PDF 阅读版。

**批量下载**

> 按我提供的 DOI 清单批量下载论文，保存到当前项目的「文献下载」文件夹。按清单中的年份、第一作者和题名命名，最后列出未下载成功的论文和原因。

**查找关联数据**

> 用论文 DOI 查 Zenodo 和 BioStudies。先列出能确认关联的记录、文件名、大小和编号，不下载文件。

**配合 Zotero 使用**

> 检查我指定的 Zotero 分类，尝试下载缺少全文的论文。先列出文件和条目的对应关系，等我确认后再添加附件。

Zotero 联动需要 Agent 另有相应的 Zotero 工具。PaperFetch 本身不读写文献库。

## 许可证

项目代码和文档采用 [MIT License](LICENSE)。下载的论文及图片仍受出版商和机构的许可约束。
