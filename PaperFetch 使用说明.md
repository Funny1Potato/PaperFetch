# PaperFetch · 详细使用说明

[返回首页](README.md) · [English guide](GUIDE.en.md)

## 第一次使用

1. 在 Windows 上安装 Python 3.10 或更高版本，保留默认的 Tcl/Tk 组件。解压整个压缩包，包括 `.agents` 目录。
2. 双击 **文献下载设置.cmd**，选择 **单篇试下载**，粘贴自己的 DOI、PMCID、arXiv 编号或支持的链接。点 **开始下载**，完成后可打开文件或下载目录。
3. 默认保存到 `文献下载`。如需改位置，在 **密钥与目录** 里选择目录并保存。同一 Windows 账户的副本共用设置。
4. 如要测试学校订阅，指定对应出版商和一篇学校已订阅的论文。窗口下载会重新请求原文，校验成功后更新同名缓存，可能消耗额度。

不要把密钥发给 AI 助手。使用窗口以外的批量、检索或转排命令时，可在解压目录打开 PowerShell，先设置：

```powershell
$pf = ".agents/skills/paper-fetch/paper.py"
```

## 如何填写

| 项目 | 填写内容及限制 |
| --- | --- |
| [Elsevier](https://dev.elsevier.com/apikey/manage) | 填 API Key。还需要 [ScienceDirect API 授权和对应全文权限](https://dev.elsevier.com/documentation/FullTextRetrievalAPI.wadl)。只有机构另行提供 Insttoken 时再填该项。优先请求 PDF，返回单页或页数无法核实时，默认改取正文 XML；只要 PDF 时则明确报错。真正的单页短文也需要人工核对。若遇压缩页树，会尝试使用已安装的 pypdf，无此库时保守回退。 |
| [Wiley](https://onlinelibrary.wiley.com/library-info/resources/text-and-datamining) | 在学校许可范围内自行登录并获取 TDM Token，不填账户密码。需符合机构网络和订阅条件。仅提供论文 PDF，不含补充材料。两次请求间隔至少 10 秒。 |
| [PMC](https://pmc.ncbi.nlm.nih.gov/tools/cloud/)、[arXiv](https://arxiv.org/)、[PLOS](https://journals.plos.org/) | 无需密钥。通过 Europe PMC 用 DOI 匹配 PMCID，核对公开数据集版本与 DOI，尝试 PDF 或 JATS XML；也可直接给 PMCID、arXiv 编号或支持的 PLOS 期刊 DOI。 |
| [Unpaywall](https://unpaywall.org/products/api) | 可选。填真实联系邮箱，查询时会将邮箱和 DOI 发送给该服务。只取受支持的开放仓储 PDF，不自动抓取订阅网页。 |
| [OpenAlex](https://openalex.org/settings/api) | 可选。填写后启用 [开放全文缓存](https://developers.openalex.org/download/full-text-pdfs)。查询及下载会使用账户额度，受平台计量规则约束，不想使用就留空或清除。 |

用过的密钥不会回填到文本框。留空表示保留已有值；需要删除时勾选对应「清除」再保存。清除 Elsevier Key 时请一并清除对应 Insttoken。**已保存不等于授权成功**。

## 新增全文渠道

v0.3.0 新增以下四个开放 PDF 来源，无需新密钥。提供 DOI 即可；`auto` 和 `oa` 先查本地缓存，未命中时优先尝试匹配的出版商，再按需查找其他开放版本。收到 429 则立即暂停。

> 用 PaperFetch 下载这份 DOI 清单，只要开放 PDF。列出每篇的实际来源，标明哪些复用了本地文件。

| 来源 | 格式 | 获取条件 |
| --- | --- | --- |
| [Frontiers](https://www.frontiersin.org/open-access-agreements/faq-institutions) `frontiers` | PDF | 支持标准 Frontiers 期刊文章 DOI。 |
| [MDPI](https://www.mdpi.com/openaccess) `mdpi` | PDF | 用 DOI 核对开放许可和官网文章地址。不从网页路径反推 DOI。 |
| [APS Harvest](https://harvest.aps.org/docs/harvest-api) `aps` | PDF | 核对 DOI 和 Creative Commons 标记，只取开放原刊版，不取作者稿。 |
| [eLife](https://elifesciences.org/inside-elife/6933fe8e/resources-for-developers) `elife` | PDF | 只取 DOI 登记的唯一正式版 PDF，不猜版本号，不替换成预印本。 |

MDPI 和 eLife 会向 [Crossref](https://www.crossref.org/documentation/retrieve-metadata/text-and-data-mining/) 查询 DOI，核对原刊版已生效的 CC BY、CC BY-SA 或 CC0 许可。eLife 还要求唯一、同篇且明确供文本挖掘的 PDF 链接。`no_oa_license` 或 `no_tdm_pdf` 表示登记信息不满足上述条件，不能据此判断论文是否付费或存在。

也能在本地解析部分 Frontiers、eLife 和 APS（`link.aps.org`）文章链接；MDPI 请用 DOI。这四个渠道只下载正文，不新增补充材料接口。仅测试一个渠道时，指定 `--source`，例如：

```powershell
$id = Read-Host "粘贴 MDPI 论文的 DOI"
py -3 -B -X utf8 $pf download $id --source mdpi --format pdf
```

## 把 Elsevier XML 转为随文图表 PDF

在图形界面打开「XML 转阅读版」，选择一份 XML 和可选的输出目录，点「开始转换」。默认只读本地原图；如需授权联网补图，先保存 Elsevier 配置，再取消离线勾选。也可以直接告诉 Agent：

> 用 paper-fetch 把这几份 Elsevier XML 转成 PDF，插图随正文，保留原文件。

> 下载这篇论文。优先用现成 PDF；如果 Elsevier 只提供 XML，帮我转成随文图表阅读版。

图表排在对应段落之后，不会打断句子。优先使用原文的排版锚点，没有时按首次带编号链接的引用定位。同段引用多图时按出现顺序排列；一页放不下时整图和图注尽量一起移到下一页。图文摘要在摘要区，表内图片与作者照片放回对应位置。章节和图表可从导航或 PDF 书签跳转。

**适用范围**：含结构化正文的 Elsevier Article Retrieval XML，原图需有可核对的 JPEG 对象记录。不是任意 XML 转换器，不支持 PMC JATS、纯摘要或纯文本响应。仅生成阅读版，页码和排版与原刊不同；不包含另列的补充文件，不能替代要求提交的正式出版版。

**运行条件**：在本机 DSH 里直接请 Agent 使用内置 Python。其他环境需要 Python 3.10+、Chrome 或 Edge，以及 `requirements-reading.txt` 中的 lxml、Pillow、pypdf。转换不使用浏览器登录态，浏览器只打印本地静态内容。联网补图通过已配置的 Elsevier Key 和 [官方对象接口](https://dev.elsevier.com/documentation/ObjectRetrievalAPI.wadl)，消耗相应额度；程序不会把论文上传给模型。

```powershell
# 本地已下载的 XML（可一次给 1–20 个文件）
py -3 -B -X utf8 $pf convert "文献下载/文章.xml" --output-dir "随文阅读版"
# 拿到原 PDF 则保留；只有 Elsevier XML 时自动转排
$id = Read-Host "粘贴你的 Elsevier 论文 DOI"
py -3 -B -X utf8 $pf download $id --source elsevier --reading-pdf
```

默认在 XML 旁创建 `文章 [阅读版].pdf` 和配套 `.pdf.paperfetch.json` 校验文件。手动转换不覆盖已有文件；换目录或明确确认后用 `convert --overwrite` 重排。联动下载会校验 XML 与 PDF 的 SHA-256、生成器版本及 PDF 内嵌信息，匹配才复用。旧版缺少校验文件、校验失败或同名冲突时保留原件并返回 `output_exists`，可查看 `existing_path`。这些检查用于识别配对错误，不是数字签名。

- 已有原图可按 XML 对象清单放入同目录的 `文章.images`，如 `gr1_high.jpg`、`ga1_high.jpg`。优先匹配高清对象，清单无高清时匹配 `gr1_standard.jpg` 等。只使用本地图时加 `--offline`。联网补图用于当次打印，不另存图库。
- `unplaced_float` 表示图表缺少可靠位置，`missing_image`、`missing_object`、`image_mismatch` 表示未取得或无法校验图件。遇到这些情况不会输出缺图版，也不会覆盖已有 PDF。每篇限 100 张不同图件，单张 32 MiB，合计 256 MiB。
- 回执中 `edition: reading` 表示随文阅读版，`counts` 报告页数、正文图、表格、图文摘要和实际图件数等。联动转换时 `download.path` 为原 XML，转换成功后 `path` 才是阅读版。只要原始 PDF 请用 `--format pdf`，不要加 `--reading-pdf`。

## 批量下载和续传

每次可直接传 1–20 个编号。更长的清单用 UTF-8 TXT（每行一个编号，忽略空行和 `#` 开头的注释），或 UTF-8 CSV（`id`、`doi`、`pmcid`、`arxiv` 四个列名中选一个）。把下面内容保存为 `papers.csv`，将两行示例替换成你的 DOI 和对应书目信息：

```csv
id,year,author,journal,title
替换为第一篇的DOI,2024,第一作者,期刊名,示例题名一
替换为第二篇的DOI,2025,第一作者,期刊名,示例题名二
```

```powershell
py -3 -B -X utf8 $pf download --input-file papers.csv --source oa --format pdf --output-dir papers --name-style citation --progress --resume
```

- `--output-dir` 只对本次生效。`--name-style citation` 按 CSV 的年份、第一作者、期刊、题名和短哈希另存到 `named` 子目录。原缓存保留；用 `named_path` 打开命名副本。没有书目信息的行仍用编号，不额外联网查询。
- `--resume` 适用于最多 1 MiB、500 条的文件清单。每次最多尝试 20 条新任务或失败项，先处理未尝试项。保留输出目录中的 `queue-*.paperfetch.json`，以相同命令继续，程序会复查已保存文件。按篇续传，不续传文件的部分字节。不能与 `--refresh` 同用。
- `--progress` 将逐条进度写到标准错误，标准输出仍是一份 JSON。`stopped: batch_limit` 表示还有任务；`http_429` 表示被限流，应等待服务允许后再继续，不能循环重试。不要并行运行同一队列。

进度文件只记录队列标识和各行尝试次数，不保存密钥、全文或其他路径。改动清单、来源、格式或命名选项会使用不同进度文件。`index` 从 1 开始，指数据行序号，不含表头、注释和空白行。`invalid_checkpoint` 时请保留并移走异常进度文件，或改用新目录。`checkpoint_io` 时检查目录是否可写。若命名副本导出失败，`download` 中可能仍有已保存的结果。

## 只处理补充材料，不重下正文

从 v0.2.0 起，可以单独处理附件，不改变原有下载和阅读版流程。可直接告诉 Agent：

> 先离线列出我指定的 XML 中的补充材料，按文件名、编号、类型和预计大小显示。确认后只补缺失文件，保留原件，遇 429 停下。不要上传任何论文或数据。

```powershell
$xml = Read-Host "输入本机 XML 的路径"
py -3 -B -X utf8 $pf download $xml --list-supplements
py -3 -B -X utf8 $pf download $xml --supplements
# 仅取指定编号；先确认该编号在清单中
py -3 -B -X utf8 $pf download $xml --supplements --ref mmc2
# papers.txt 每行一个 XML 路径、DOI 或 PMCID（相对路径基于当前目录）
py -3 -B -X utf8 $pf download --input-file papers.txt --supplements --resume --progress
```

- `--list-supplements` 仅读本地 XML、清单、回执和已有文件，不联网、不写进度。`--supplements` 不请求正文 PDF 或 XML。两者互斥，都不要加 `--format pdf/xml`、`--reading-pdf`、`--refresh` 或引文命名。只读枚举每次最多 20 篇，不加 `--resume`。
- 直接指定 `.xml` / `.nxml` 时默认保存在 XML 旁；给编号时在已配置的目录查找该编号的标准缓存。`--output-dir` 可指定本次目录（用编号时也从这里查缓存）。多个来源同时有 XML 时，优先匹配出版商；需要特定版本请直接指定 XML 或 `--source`。
- **Elsevier**：按 `e-component` 和对象记录识别全部可核实的 `mmcN`，不把正文图、缩略图、作者稿列为独立附件。只有 DOI 或 PDF、或部分记录缺文件名时，下载模式可通过[对象接口](https://dev.elsevier.com/documentation/ObjectRetrievalAPI.wadl)获取[附件元数据](https://dev.elsevier.com/sd_object_retrieval_views.html)及文件；需相应 Key 和授权，可能消耗对象接口额度。
- **PMC**：仅取 [PMC OA](https://pmc-oa-opendata.s3.amazonaws.com/README.txt) 已核验版本中与 JATS 附件路径匹配的媒体，不把所有图片视为附件。无 XML 时可用 `download $id --source pmc --supplements --pmc-file $relative` 指定已知文件的相对路径。多版本不猜最新版；无明确版本时最多对照最近 8 个版本的元数据和本地文件校验值，无法核实则停止。
- **Wiley**：已有 WileyML 或 JATS 可指定 `--source wiley`。只有 PDF 时，提供官网列出的文件名和可选的同 DOI 官方附件直链。正文 TDM Token 不会传给附件站。没有直链时只登记入口，不猜测链接；403 后不自动重试或绕过登录。

```powershell
$id = Read-Host "输入 Wiley DOI"
$name = Read-Host "输入官方附件文件名（含扩展名）"
$link = Read-Host "输入同篇 Wiley 官方附件链接（不带任何登录凭据）"
py -3 -B -X utf8 $pf download $id --source wiley --supplements --wiley-file $name --wiley-url $link
# 无直链时去掉 --wiley-url 和 $link。自行通过官方渠道取得同名原件后：
$original = Read-Host "输入本机附件路径，保留官方文件名"
py -3 -B -X utf8 $pf download $id --source wiley --import-supplement $original
```

如果是从 XML 枚举的，请用同一 XML 代替 `$id` 进行导入。导入不联网，只复制经校验的原件，不移动或修改文件；`status: imported` 表示由用户提供，不能证明在线权限。重名时用 `--ref` 指定唯一编号。

### 如何看结果与重试

- 正文见 `results[].article`；附件见 `results[].supplements[]`。`listed` 指完成枚举，`no_candidates` 不是不存在的证明。`partial` 表示部分成功；`discovered_not_downloaded` 表示发现了但未取得，查看 `code`、`entry` 和 `warnings`。`inventory_incomplete` 提醒可能有未解析条目，不能据此断言已收齐。
- 每篇最多 200 项、单文件 96 MiB。每个已尝试附件独立记录来源、编号、DOI/PMCID、文件名、MIME、预计和实际字节数、UTC 时间、SHA-256、保存路径和校验状态，未知为 `null`。保留 `*.supplements/` 中的文件和 `.paperfetch.json` 回执；它们不加密。用同一命令按**整个附件**续传，复核通过的跳过，损坏或重名文件不覆盖。`--resume` 用于长清单，进度与正文分开。429 立即停止，`attachment_not_attempted` 和顶层 `not_attempted` 分别统计篇内剩余附件和未处理文章。
- 校验常见 Office、PDF、ZIP、CSV/TSV/TXT、部分图片和音视频；不把错误网页当 Office 文件，不执行宏、不展开到磁盘。结构校验不是查毒或内容真实性鉴定。独立的 `.xml` 附件和其他不支持的格式只列出、不保存，回执标记 `unsupported_format`。作为清单输入的正文 XML 不受影响。

### 可选：只统计本地结构

```powershell
$table = Read-Host "输入原始 XLSX、UTF-8 CSV 或 TSV 的本机路径"
py -3 -B -X utf8 $pf summarize-supplement $table
```

仅本机读取，不输出表名、列名、单元格原值、化合物名称或原始文件路径。单文件限 8 MiB、32 张表、总计 25 万格。

- `rows` 含标题和表头；`header_rows` 是在前 6 行内推断的非数据行数，支持 XLSX 合并表头。下方各项按 `rows − header_rows` 统计，列号从 1 开始。
- 数据区区分可解析数值、空白、缺测标记（如 NA、ND）与未解析项。公式不计算，形如「均值 ± 误差」的文本不拆成两个数；两者都计入未解析项。空白或未解析不等于缺测。
- `column_hints` 每列只分一类：原始测量线索 `raw_measurement`、组均值 `group_mean`、化合物清单 `compound_list`、标识 `identifier`、统计量 `statistic`、样本测量线索 `sample_measurement` 或未知 `unknown`。样本测量列可能经过处理，不能当作原始数据。
- `duplicate_header_hints` 提示同一上层分组的重名列。`numbered_group_hints` 提示编号连续且长度一致的系列，例如 A1、A2 与 B1、B2；单靠编号不能判定重复。`replicate_hints` 要求明确的重复标记、单位标注一致且每列有数值支持，仍不能据此推断独立性或样本量。

## 与 Zotero 配合（可选）

PaperFetch 本身不读写文献库。先核对 DOI 和版本，再将下载的 PDF 拖到 Zotero 的对应条目上。若 Agent 另有可写附件的 Zotero 工具，可按以下方式提出要求：

> 只核对我指定的 Zotero 分类。按 DOI 匹配本批成功的 PDF，跳过已有全文的条目；单列重复或不确定项。先给我看文件与条目的对应关系，确认后再挂接。把重排文件标为「XML 转排阅读版」。

上传和同步前请确认论文许可与机构规则允许。密钥和校验文件不属于论文附件。

## 运行与隐私

- 本地配置使用 Windows DPAPI 当前用户模式加密，位于 `%LOCALAPPDATA%\PaperFetch`。同一 Windows 用户下的副本共用设置；具有相同用户权限的代码仍可能解密，不应把该账户交给不受信任的软件。凭据不写入项目、压缩包或命令行。只有真正请求对应服务时才会将所需的认证参数发给它。
- 检索词会发送到所选学术索引。默认下载会将 DOI 依次提交给适用的服务；有保密需求时指定单个来源。程序不把全文上传给模型、不代签协议、不操作 Zotero。机构文章仅按许可使用，注意 [Elsevier TDM 要求](https://dev.elsevier.com/tdm_service.html) 和 [Wiley 条款](https://onlinelibrary.wiley.com/terms-and-conditions)，按项目要求处理本地副本。
- 优先复用所选来源与格式的有效本地文件。新下载优先开放 PDF，再按常见 DOI 前缀尝试机构 PDF，最后按需尝试全文 XML。非典型 DOI 可手动选出版商。每次最多 20 篇，串行；遇 429 停止后续批次项。单文件上限 96 MiB。工具检查 PDF 头尾、XML 正文、部分来源的 DOI 等；不保证所有 PDF 的身份和可读性，请核对首页。
- 提示 401 / 403：检查令牌和 API 权限。Wiley 404 可能是订阅或网络问题，不代表论文不存在。校园网网页能看不代表 API 一定有权下载。超时、网络错误或受限跳转也不代表没有全文。下载请求通过直连 HTTPS 工作，不调用浏览器或网页登录状态。

## 迁移与自检

将压缩包完整解压到目标项目根目录，保留 `.agents/skills/paper-fetch` 和启动器的相对位置。如果目标工作区有同名文件，先备份。支持项目 Skill 的 Agent 可直接发现；未发现时在该目录开启新会话。其他 Agent 可按 `SKILL.md` 使用 Python 命令行。

从工作区目录运行，启动器打不开时可直接用第一条命令：

```powershell
py -3 -B .agents/skills/paper-fetch/settings.py
py -3 -B .agents/skills/paper-fetch/paper.py doctor
py -3 -B .agents/skills/paper-fetch/paper.py status
$query = Read-Host "输入论文题名或关键词"
py -3 -B -X utf8 $pf search $query --limit 5
$id = Read-Host "粘贴论文 DOI 或编号"
py -3 -B -X utf8 $pf download $id --source oa --format pdf
py -3 -B -m unittest discover -s .agents/skills/paper-fetch
```

命令行输出 JSON。`results[].path` 是文件位置，`attempts` 是本次失败或跳过的来源，`cached` 表示是否复用了本地文件，`not_attempted` 是未尝试数量。`--refresh` 表示重新下载并替换对应副本。批次部分成功会返回退出码 1，请逐项查看。

## 命令行与 Agent

默认自动选择适合的来源。可以单独指定 `--source oa` 仅查开放版本，或用 `--source elsevier`、`--source wiley` 测试指定授权。普通下载会复用缓存。`--reading-pdf` 不能和 `--format pdf` 或 `--format xml` 同用。

[Agent 调用说明](.agents/skills/paper-fetch/SKILL.md) · [MIT 许可](LICENSE)
