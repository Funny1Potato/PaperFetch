# PaperFetch

[English](README.en.md) · [下载 v0.1.0](https://github.com/Funny1Potato/PaperFetch/releases/tag/v0.1.0) · [MIT 许可](LICENSE)

给 Windows 上的研究者和 AI Agent 使用的文献检索与下载工具。输入 DOI、PMCID 或 arXiv 编号，优先尝试开放全文；有机构授权时也可以使用 Elsevier 或 Wiley 官方接口。命令行返回 JSON，正文留在本地。

**先试一篇开放论文，不需要密钥。** 只有设置凭据时才需要图形界面。无需安装 DSH，也不用启动常驻服务。

## 快速开始

准备 Windows、Python 3.10 或更高版本。使用设置窗口还需要 Python 的 Tcl/Tk 组件。完整解压仓库（包括隐藏目录 `.agents`），在能看到本说明的目录打开 PowerShell。若没有 `py` 启动器，把下文的 `py -3` 换成 `python`，确保是同一个 Python 环境。

```powershell
py -3 --version
$pf = ".agents/skills/paper-fetch/paper.py"
py -3 -B -X utf8 $pf doctor
py -3 -B -X utf8 $pf status
py -3 -B -X utf8 $pf download 10.1016/j.fochx.2023.101007 --source pmc --format pdf
```

`doctor` 离线检查 Python、Tk、浏览器、阅读版依赖和凭据配置。`ok` 表示基础命令行环境可用；`reading_ready` 单独表示转排环境是否就绪。窗口里也可点「环境自检」。

`status` 只显示配置状态和保存位置，不验证订阅。示例只访问 PMC 相关服务，不会动用 OpenAlex 或出版商额度。成功时从 `results[0].path` 打开 PDF。下载目录默认为 `文献下载`；同一 Windows 账户的其他副本如果保存过目录设置，实际位置以 `status` 为准。

喜欢用窗口？双击 [文献下载设置.cmd](文献下载设置.cmd)，切换到「单篇试下载」，点击「填入开放示例」再开始下载。这个按钮使用「仅开放获取」模式，若 PMC 不可用，也可能尝试已配置的计量服务。**窗口试下载会刷新同名文件。**

## 我能拿到什么？

| 需求 | 选择 | 要求与限制 |
| --- | --- | --- |
| 从题名、关键词找 DOI | `search` | 默认 Crossref，也可选 Europe PMC；检索不等于取得全文 |
| 只取开放全文 | `--source oa` | PMC、arXiv、部分 PLOS 期刊免密钥；Unpaywall 需要邮箱，OpenAlex 需要 Key 且可能计量 |
| 验证学校授权 | `--source elsevier` 或 `--source wiley` | 同时需要对应 API 凭据和授权；网页能读不代表 API 能下载 |
| 只要现成 PDF | `--format pdf` | 不接受 XML，不生成阅读版；请自行核对首页及文章版本 |
| 将 Elsevier 全文 XML 排成 PDF | `convert` 或下载时加 `--reading-pdf` | 需额外依赖和原图；图表随正文排版，页码与原刊不同 |

```powershell
# 先查题名；选定结果后再下载，不自动选第一篇
py -3 -B -X utf8 $pf search "black tea aroma" --limit 5
py -3 -B -X utf8 $pf search "black tea aroma" --db europepmc --limit 5

# 一次给出 1–20 个标识符，逐篇处理
py -3 -B -X utf8 $pf download PMC10740037 PMC12719204 --source pmc --format pdf
```

支持 DOI、PMCID、arXiv 编号和常见链接（doi.org、Wiley Online Library 的 `/doi/` 文章页、arXiv 的 `/abs/` 和 `/pdf/`）。只从链接提取编号，不访问粘贴的页面。遇到末尾标点，请核对后去掉引文标点；若标点确实属于 DOI，用 `doi:` 前缀明确保留。来源测试可加 `--refresh`，跳过缓存，校验通过后替换对应副本。

## 批量下载和续传

每次可直接传 1–20 个编号。更长的清单用 UTF-8 TXT（每行一个编号，忽略空行和 `#` 开头的注释），或 UTF-8 CSV（`id`、`doi`、`pmcid`、`arxiv` 四个列名中选一个）。例如，把下面内容保存为 `papers.csv`，其中可选的作者、期刊和标题仅演示命名，不是真实书目：

```csv
id,year,author,journal,title
PMC10740037,2023,第一作者,期刊名,示例题名一
PMC12719204,2025,第一作者,期刊名,示例题名二
```

```powershell
py -3 -B -X utf8 $pf download --input-file papers.csv --source pmc --format pdf --output-dir papers --name-style citation --progress --resume
```

- `--output-dir` 只对本次生效。`--name-style citation` 按 CSV 的年份、第一作者、期刊、题名和短哈希另存到 `named` 子目录。原缓存保留；用 `named_path` 打开命名副本。没有书目信息的行仍用编号，不额外联网查询。
- `--resume` 适用于最多 1 MiB、500 条的文件清单。每次最多尝试 20 条新任务或失败项，先处理未尝试项。保留输出目录中的 `queue-*.paperfetch.json`，以相同命令继续，程序会复查已保存文件。按篇续传，不续传文件的部分字节。不能与 `--refresh` 同用。
- `--progress` 将逐条进度写到标准错误，标准输出仍是一份 JSON。`stopped: batch_limit` 表示还有任务；`http_429` 表示被限流，应等待服务允许后再继续，不能循环重试。不要并行运行同一队列。

## 机构授权与随文阅读版

在设置窗口填入相应的 Key 或 Token，选择目录并保存。凭据保存在当前 Windows 账户的本地加密配置中，请勿发给 Agent 或写入版本库。[各渠道申请入口和权限说明](PaperFetch%20使用说明.md#如何填写)。

如果要转换，请在同一 Python 环境安装[转排依赖](.agents/skills/paper-fetch/requirements-reading.txt)，并确认已安装 Chrome 或 Edge。浏览器只用于本地打印，无需网页登录。

```powershell
py -3 -m pip install -r .agents/skills/paper-fetch/requirements-reading.txt

# 只在已获得 Elsevier 授权时使用；有现成 PDF 就直接返回，否则尝试转换
py -3 -B -X utf8 $pf download 10.1016/j.foodchem.2024.139772 --source elsevier --reading-pdf

# 将路径替换为自己的 Elsevier 结构化全文 XML
py -3 -B -X utf8 $pf convert "文献下载/文章.xml" --output-dir "随文阅读版"
```

联网补图通过 Elsevier 官方对象接口，可能使用额度。已有完整原图时可加 `--offline`。[原图命名、输出规则和错误说明](PaperFetch%20使用说明.md#把-elsevier-xml-转为随文图表-pdf)。不支持将 PMC JATS XML 转为阅读版。不要把 `--format pdf` 和 `--reading-pdf` 一起使用。

也可在窗口点「XML 转阅读版」→「选择 XML」→「开始转换」，成功后点「打开结果文件」。窗口默认离线，命令行默认可联网补图。请把阅读版和配套的 `.pdf.paperfetch.json` 一起保留。`download --reading-pdf` 会校验后复用匹配的阅读版；手动 `convert` 默认不覆盖。

## 接入 AI Agent

- **项目 Skill**：把 `.agents/skills/paper-fetch/` 和根目录的启动器按原相对路径复制到目标项目。支持项目技能发现的 Agent 可读取 [SKILL.md](.agents/skills/paper-fetch/SKILL.md)。
- **其他 Agent**：调用上面的 Python 命令，分别传递参数并解析标准输出。PaperFetch 本身不写入 Zotero，不是 MCP 服务。
- **结果处理**：退出码 `0` 表示命令成功，`1` 也可能表示部分成功。批量任务逐项检查 `ok`、`format`、`path`、`cached`、`attempts` 及批次的 `not_attempted`。参数解析错误可能返回退出码 `2` 和帮助文本，而非 JSON。
- **转排结果**：`edition: reading` 表示重排阅读版。联动失败时查看 `download.path` 是否已保留 XML。`output_exists` 是防覆盖提示，请先检查已有阅读版，不要自动删除或覆盖。

可以这样问 Agent：

> 用 paper-fetch 检索 5 篇关于红茶香气的论文。先列题名、年份、期刊和 DOI，等我选定后只从 PMC 下载 PDF。只告诉我保存位置及失败原因。

## 与 Zotero 配合（可选）

PaperFetch 本身不读写文献库。先核对 DOI 和版本，再将下载的 PDF 拖到 Zotero 的对应条目上。若 Agent 另有可写附件的 Zotero 工具，可按以下方式提出要求：

> 只核对我指定的 Zotero 分类。按 DOI 匹配本批成功的 PDF，跳过已有全文的条目；单列重复或不确定项。先给我看文件与条目的对应关系，确认后再挂接。把重排文件标为「XML 转排阅读版」。

上传和同步前请确认论文许可与机构规则允许。密钥和校验文件不属于论文附件。

## 隐私和使用范围

- 检索词和标识符会发送到相应索引或全文服务。`auto` 可能联络多个来源；要限制发送范围，请指定单一来源。
- 凭据使用 Windows DPAPI 保护；同一账户运行的程序仍可能访问它。下载的论文文件本身不是加密存储。
- 只在授权范围内使用和保存全文，遵循各来源的许可、限流和保留期限。代码的许可不涵盖下载内容。不要将机构全文、密钥、含凭据的 URL 或私人路径贴进公开 Issue。

## 离线测试

```powershell
py -3 -B -X utf8 -m unittest discover -s .agents/skills/paper-fetch -v
```

也可在仓库根目录直接执行 `py -3 -m unittest discover`。完整测试需要 Windows 桌面环境、Tk 和转排依赖；缺少可选依赖时会跳过部分转排测试。测试使用临时文件、模拟响应和虚构凭据，不需要真实订阅。

[详细使用说明](PaperFetch%20使用说明.md) · [Agent 调用说明](.agents/skills/paper-fetch/SKILL.md)
