# PaperFetch · 文献下载助手

PaperFetch 是 Windows 上的独立命令行工具和项目 Skill。需 Python 3.10+，设置窗口还需要 Tcl/Tk。基础下载仅用标准库，PDF 转排使用额外依赖。使用前请完整解压，保留隐藏目录 `.agents`。无需安装 DSH。

## 第一次使用

1. 在工作区根目录双击 **文献下载设置.cmd**。在「密钥与目录」中，只填写需要的项，选好目录后点 **保存设置**。不用将任何凭据发给 Agent。
2. 切到 **单篇试下载**，点 **填入开放示例 → 开始下载**。成功后点 **打开下载目录**。默认保存到工作区下的 `文献下载`。
3. 验证校园网时，不要选「自动选择」：请指定 **Wiley** 或 **Elsevier**，输入一篇已知可读的该出版商 DOI，再点 **开始下载**。试下载会重新请求并在校验通过后更新同名文件，可能计入额度。
4. 回到同一工作区，直接告诉 Agent 要找哪篇、下载哪批，或明确只取开放版。示例：

> 用 paper-fetch 从 Wiley 下载 10.1002/smll.75362，告诉我结果和保存位置。

> 通过 Elsevier 下载 10.1016/j.foodchem.2024.139772，如果只有 XML 也可以。

> 搜索金牡丹红茶香气论文，先列出期刊版 DOI，等我选定后只下载开放 PDF。

## 如何填写

| 项目 | 填写内容及限制 |
| --- | --- |
| [Elsevier](https://dev.elsevier.com/apikey/manage) | 填 API Key。还需要 [ScienceDirect API 授权和对应全文权限](https://dev.elsevier.com/documentation/FullTextRetrievalAPI.wadl)。只有机构另行提供 Insttoken 时再填该项。优先请求 PDF，返回单页或页数无法核实时，默认改取正文 XML；只要 PDF 时则明确报错。真正的单页短文也需要人工核对。若遇压缩页树，会尝试使用已安装的 pypdf，无此库时保守回退。 |
| [Wiley](https://onlinelibrary.wiley.com/library-info/resources/text-and-datamining) | 在学校许可范围内自行登录并获取 TDM Token，不填账户密码。需符合机构网络和订阅条件。仅提供论文 PDF，不含补充材料。两次请求间隔至少 10 秒。 |
| [PMC](https://pmc.ncbi.nlm.nih.gov/tools/cloud/)、[arXiv](https://arxiv.org/)、[PLOS](https://journals.plos.org/) | 无需密钥。通过 Europe PMC 用 DOI 匹配 PMCID，核对公开数据集版本与 DOI，尝试 PDF 或 JATS XML；也可直接给 PMCID、arXiv 编号或支持的 PLOS 期刊 DOI。 |
| [Unpaywall](https://unpaywall.org/products/api) | 可选。填真实联系邮箱，查询时会将邮箱和 DOI 发送给该服务。只取受支持的开放仓储 PDF，不自动抓取订阅网页。 |
| [OpenAlex](https://openalex.org/settings/api) | 可选。填写后启用 [开放全文缓存](https://developers.openalex.org/download/full-text-pdfs)。查询及下载会使用账户额度，受平台计量规则约束，不想使用就留空或清除。 |

用过的密钥不会回填到文本框。留空表示保留已有值；需要删除时勾选对应「清除」再保存。清除 Elsevier Key 时请一并清除对应 Insttoken。**已保存不等于授权成功**。

## 把 Elsevier XML 转为随文图表 PDF

在图形界面打开「XML 转阅读版」，选择一份 XML 和可选的输出目录，点「开始转换」。默认只读本地原图；如需授权联网补图，先保存 Elsevier 配置，再取消离线勾选。也可以直接告诉 Agent：

> 用 paper-fetch 把这几份 Elsevier XML 转成 PDF，插图随正文，保留原文件。

> 下载这篇论文。优先用现成 PDF；如果 Elsevier 只提供 XML，帮我转成随文图表阅读版。

图表排在对应段落之后，不会打断句子。优先使用原文的排版锚点，没有时按首次带编号链接的引用定位。同段引用多图时按出现顺序排列；一页放不下时整图和图注尽量一起移到下一页。图文摘要在摘要区，表内图片与作者照片放回对应位置。章节和图表可从导航或 PDF 书签跳转。

**适用范围**：含结构化正文的 Elsevier Article Retrieval XML，原图需有可核对的 JPEG 对象记录。不是任意 XML 转换器，不支持 PMC JATS、纯摘要或纯文本响应。仅生成阅读版，页码和排版与原刊不同；不包含另列的补充文件，不能替代要求提交的正式出版版。

**运行条件**：在本机 DSH 里直接请 Agent 使用内置 Python。其他环境需要 Python 3.10+、Chrome 或 Edge，以及 `requirements-reading.txt` 中的 lxml、Pillow、pypdf。转换不使用浏览器登录态，浏览器只打印本地静态内容。联网补图通过已配置的 Elsevier Key 和 [官方对象接口](https://dev.elsevier.com/documentation/ObjectRetrievalAPI.wadl)，消耗相应额度；程序不会把论文上传给模型。

```powershell
# 本地已下载的 XML（可一次给 1–20 个文件）
python -B -X utf8 .agents/skills/paper-fetch/paper.py convert "文献下载/文章.xml" --output-dir "随文阅读版"
# 拿到原 PDF 则保留；只有 Elsevier XML 时自动转排
python -B -X utf8 .agents/skills/paper-fetch/paper.py download 10.1016/j.foodchem.2024.139772 --source elsevier --reading-pdf
```

默认在 XML 旁创建 `文章 [阅读版].pdf` 和配套 `.pdf.paperfetch.json` 校验文件。手动转换不覆盖已有文件；换目录或明确确认后用 `convert --overwrite` 重排。联动下载会校验 XML 与 PDF 的 SHA-256、生成器版本及 PDF 内嵌信息，匹配才复用。旧版缺少校验文件、校验失败或同名冲突时保留原件并返回 `output_exists`，可查看 `existing_path`。这些检查用于识别配对错误，不是数字签名。

- 已有原图可按 XML 对象清单放入同目录的 `文章.images`，如 `gr1_high.jpg`、`ga1_high.jpg`。优先匹配高清对象，清单无高清时匹配 `gr1_standard.jpg` 等。只使用本地图时加 `--offline`。联网补图用于当次打印，不另存图库。
- `unplaced_float` 表示图表缺少可靠位置，`missing_image`、`missing_object`、`image_mismatch` 表示未取得或无法校验图件。遇到这些情况不会输出缺图版，也不会覆盖已有 PDF。每篇限 100 张不同图件，单张 32 MiB，合计 256 MiB。
- 回执中 `edition: reading` 表示随文阅读版，`counts` 报告页数、正文图、表格、图文摘要和实际图件数等。联动转换时 `download.path` 为原 XML，转换成功后 `path` 才是阅读版。只要原始 PDF 请用 `--format pdf`，不要加 `--reading-pdf`。

## 队列与导出

参见[批量下载和续传](README.md#批量下载和续传)。进度文件只记录队列标识和各行尝试次数，不保存密钥、全文或其他路径。改动清单、来源、格式或命名选项会使用不同进度文件。`index` 从 1 开始，指数据行序号，不含表头、注释和空白行。`invalid_checkpoint` 时请保留并移走异常进度文件，或改用新目录。`checkpoint_io` 时检查目录是否可写。若命名副本导出失败，`download` 中可能仍有已保存的结果。

对接文献管理工具时参见[与 Zotero 配合](README.md#与-zotero-配合可选)，按使用许可管理原件和副本。

## 运行与隐私

- 本地配置使用 Windows DPAPI 当前用户模式加密，位于 `%LOCALAPPDATA%\PaperFetch`。同一 Windows 用户下的副本共用设置；具有相同用户权限的代码仍可能解密，不应把该账户交给不受信任的软件。凭据不写入项目、压缩包或命令行。只有真正请求对应服务时才会将所需的认证参数发给它。
- 检索词会发送到所选学术索引。默认下载会将 DOI 依次提交给适用的服务；有保密需求时指定单个来源。程序不把全文上传给模型、不代签协议、不操作 Zotero。机构文章仅按许可使用，注意 [Elsevier TDM 要求](https://dev.elsevier.com/tdm_service.html) 和 [Wiley 条款](https://onlinelibrary.wiley.com/terms-and-conditions)，按项目要求处理本地副本。
- 优先复用所选来源与格式的有效本地文件。新下载优先开放 PDF，再按常见 DOI 前缀尝试机构 PDF，最后按需尝试全文 XML。非典型 DOI 可手动选出版商。每次最多 20 篇，串行；遇 429 停止后续批次项。单文件上限 96 MiB。工具检查 PDF 头尾、XML 正文、部分来源的 DOI 等；不保证所有 PDF 的身份和可读性，请核对首页。
- 提示 401 / 403：检查令牌和 API 权限。Wiley 404 可能是订阅或网络问题，不代表论文不存在。校园网网页能看不代表 API 一定有权下载。超时、网络错误或受限跳转也不代表没有全文。下载请求通过直连 HTTPS 工作，不调用浏览器或网页登录状态。

## 迁移与自检

将压缩包完整解压到目标项目根目录，保留 `.agents/skills/paper-fetch` 和启动器的相对位置。如果目标工作区有同名文件，先备份。支持项目 Skill 的 Agent 可直接发现；未发现时在该目录开启新会话。其他 Agent 可按 `SKILL.md` 使用 Python 命令行。本机使用 DSH 0.4.0-rc.1 的 [项目技能加载规则](https://github.com/deepseek-ai/deepseek-harness) 并已验证可加载。

从工作区目录运行，启动器打不开时可直接用第一条命令：

```powershell
py -3 -B .agents/skills/paper-fetch/settings.py
py -3 -B .agents/skills/paper-fetch/paper.py doctor
py -3 -B .agents/skills/paper-fetch/paper.py status
py -3 -B .agents/skills/paper-fetch/paper.py search "black tea aroma" --limit 5
py -3 -B .agents/skills/paper-fetch/paper.py download 10.1016/j.fochx.2023.101007 --source oa --format pdf
py -3 -B -m unittest discover -s .agents/skills/paper-fetch
```

命令行输出 JSON。`results[].path` 是文件位置，`attempts` 是本次失败或跳过的来源，`cached` 表示是否复用了本地文件，`not_attempted` 是未尝试数量。`--refresh` 表示重新下载并替换对应副本。批次部分成功会返回退出码 1，请逐项查看。
