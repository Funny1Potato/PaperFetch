# PaperFetch

给 Windows 上的研究者和 AI Agent 使用的文献检索与下载工具。输入 DOI、PMCID 或 arXiv 编号，优先尝试开放全文；有机构授权时也可以使用 Elsevier 或 Wiley 官方接口。命令行返回 JSON，正文留在本地。

**先试一篇开放论文，不需要密钥。** 只有设置凭据时才需要图形界面。无需安装 DSH，也不用启动常驻服务。

## 快速开始

准备 Windows、Python 3.10 或更高版本。使用设置窗口还需要 Python 的 Tcl/Tk 组件。完整解压仓库（包括隐藏目录 `.agents`），在能看到本说明的目录打开 PowerShell。若没有 `py` 启动器，把下文的 `py -3` 换成 `python`，确保是同一个 Python 环境。

```powershell
py -3 --version
$pf = ".agents/skills/paper-fetch/paper.py"
py -3 -B -X utf8 $pf status
py -3 -B -X utf8 $pf download 10.1016/j.fochx.2023.101007 --source pmc --format pdf
```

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

支持裸 DOI、`https://doi.org/…`、`PMC…` 和 `arXiv:…`。请勿直接粘贴出版商网页或 arXiv 页面链接。排查某一来源的授权时，指定该来源并按需加 `--refresh`；这会跳过缓存，成功后替换同名副本。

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

## 接入 AI Agent

- **项目 Skill**：把 `.agents/skills/paper-fetch/` 和根目录的启动器按原相对路径复制到目标项目。支持项目技能发现的 Agent 可读取 [SKILL.md](.agents/skills/paper-fetch/SKILL.md)。
- **其他 Agent**：调用上面的 Python 命令，分别传递参数并解析标准输出。PaperFetch 本身不写入 Zotero，不是 MCP 服务。
- **结果处理**：退出码 `0` 表示命令成功，`1` 也可能表示部分成功。批量任务逐项检查 `ok`、`format`、`path`、`cached`、`attempts` 及批次的 `not_attempted`。参数解析错误可能返回退出码 `2` 和帮助文本，而非 JSON。
- **转排结果**：`edition: reading` 表示重排阅读版。联动失败时查看 `download.path` 是否已保留 XML。`output_exists` 是防覆盖提示，请先检查已有阅读版，不要自动删除或覆盖。

可以这样问 Agent：

> 用 paper-fetch 检索 5 篇关于红茶香气的论文。先列题名、年份、期刊和 DOI，等我选定后只从 PMC 下载 PDF。只告诉我保存位置及失败原因。

## 隐私和使用范围

- 检索词和标识符会发送到相应索引或全文服务。`auto` 可能联络多个来源；要限制发送范围，请指定单一来源。
- 凭据使用 Windows DPAPI 保护；同一账户运行的程序仍可能访问它。下载的论文文件本身不是加密存储。
- 只在授权范围内使用和保存全文，遵循各来源的许可、限流和保留期限。代码的许可不涵盖下载内容。不要将机构全文、密钥、含凭据的 URL 或私人路径贴进公开 Issue。

## 离线测试

```powershell
py -3 -B -X utf8 -m unittest discover -s .agents/skills/paper-fetch -v
```

请显式指定测试目录。完整测试需要 Windows 桌面环境、Tk 和转排依赖；缺少可选依赖时会跳过部分转排测试。测试使用临时文件、模拟响应和虚构凭据，不需要真实订阅。

[详细使用说明](PaperFetch%20使用说明.md) · [Agent 调用说明](.agents/skills/paper-fetch/SKILL.md)
