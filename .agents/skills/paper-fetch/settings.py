"""PaperFetch native settings panel. Never display previously stored secrets."""
import ctypes
import os
import queue
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import doctor
import paper
import vault

BG, CARD, INK, SUB = "#F2F5F8", "#FFFFFF", "#162B3F", "#506579"
ACCENT, PALE, LINE, RED = "#006C64", "#E0F4EE", "#D8E1E8", "#AE3C32"
FONT = "Microsoft YaHei UI"
FIELDS = {
    "elsevier": ("Elsevier API Key", "https://dev.elsevier.com/apikey/manage"),
    "insttoken": ("Insttoken（可选）", None),
    "wiley": ("Wiley TDM Token", "https://onlinelibrary.wiley.com/library-info/resources/text-and-datamining"),
    "unpaywall": ("Unpaywall 邮箱", "https://unpaywall.org/products/api"),
    "openalex": ("OpenAlex API Key", "https://openalex.org/settings/api"),
    "core": ("CORE API Key", "https://core.ac.uk/services/api"),
    "semanticscholar": ("Semantic Scholar Key（可选）", "https://www.semanticscholar.org/product/api"),
}
OPTIONS = {"自动选择 · 优先开放 PDF": "auto", "仅开放获取": "oa", "Elsevier · PDF / XML": "elsevier",
           "Wiley · TDM PDF": "wiley", "PubMed Central": "pmc", "OpenAlex · 计量": "openalex",
           "CORE · 按额度 · 可能为作者版": "core", "Semantic Scholar · 可能为作者版": "semanticscholar",
           "Europe PMC · 仅 XML": "europepmc",
           "PMC 作者稿 · 仅 XML": "pmcmanuscript", "PMC EFetch · 仅 XML": "efetch",
           "bioRxiv 预印本 · 仅 XML": "biorxiv", "medRxiv 预印本 · 仅 XML": "medrxiv",
           "PMC 开放附件 · 仅查候选": "pmcmedia",
           "Zenodo · 仅查附件": "zenodo", "Figshare · 仅查附件": "figshare", "BioStudies · 仅查附件": "biostudies",
           "Unpaywall · 开放仓储": "unpaywall", "arXiv": "arxiv", "PLOS": "plos",
           "Frontiers": "frontiers", "MDPI": "mdpi", "APS · 开放 PDF": "aps", "eLife · 开放 PDF": "elife"}
OPTIONS = {label: source for label, source in OPTIONS.items() if source in paper.SOURCES}


def merge_changes(current, edits, removals, output):
    updated = dict(current, output=output)
    for key in FIELDS:
        if key in removals:
            updated[key] = ""
        elif edits.get(key, "").strip():
            updated[key] = edits[key].strip()
    return vault.validate(updated)


def local_path(path):
    return path.is_absolute() and not path.anchor.startswith(("\\", "//"))


class Panel:
    def __init__(self, root):
        self.root = root
        self.root.title("文献下载设置  ·  PaperFetch")
        self.root.configure(bg=BG)
        self.status = vault.status(vault.load())
        self.scale = max(.85, min(root.winfo_fpixels("1i") / 96, (root.winfo_screenheight() - 100) / 660,
                                   (root.winfo_screenwidth() - 60) / 780))
        p = self.p
        root.minsize(p(742), p(625))
        self.fields, self.flags, self.chips = {}, {}, {}
        self.folder = tk.StringVar(value=self.status["output"])
        self.events = queue.Queue()
        self.busy = False
        self.download_path = self.reading_path = None
        root.protocol("WM_DELETE_WINDOW", self.close)
        top = tk.Frame(root, bg=CARD)
        top.pack(fill="x")
        icon = tk.Canvas(top, width=p(38), height=p(38), bg=ACCENT, highlightthickness=0)
        icon.pack(side="left", padx=(p(26), p(12)), pady=p(12))
        icon.create_rectangle(p(10), p(7), p(27), p(29), width=p(2), outline=CARD)
        for y, end in ((13, 23), (18, 23), (23, 19)):
            icon.create_line(p(14), p(y), p(end), p(y), width=p(2), fill=CARD)
        self.label(top, "文献下载", 20, True).pack(side="left")
        self.label(top, "PaperFetch", 13, color=SUB).pack(side="left", padx=p(11), pady=(p(5), 0))
        self.label(top, "Windows 账户加密", 12, True, ACCENT, PALE, padx=p(12), pady=p(6)).pack(side="right", padx=p(26))
        tabs = tk.Frame(root, bg=CARD)
        tabs.pack(fill="x")
        self.tabs, self.lines = [], []
        for i, name in enumerate(("密钥与目录", "单篇试下载", "XML 转阅读版")):
            box = tk.Frame(tabs, bg=CARD)
            box.pack(side="left", padx=(p(26) if not i else p(12), 0))
            btn = self.button(box, name, lambda idx=i: self.show(idx), "tab")
            btn.pack()
            line = tk.Frame(box, height=p(3))
            line.pack(fill="x")
            self.tabs.append(btn)
            self.lines.append(line)
        self.check_btn = self.button(tabs, "环境自检", self.diagnose, "link")
        self.check_btn.pack(side="right", padx=p(26))
        self.pages = [tk.Frame(root, bg=BG) for _ in self.tabs]
        self.settings_page(self.pages[0])
        self.test_page(self.pages[1])
        self.reading_page(self.pages[2])
        self.sync()
        self.show(0)
        root.update_idletasks()
        w, h = max(p(782), root.winfo_reqwidth()), max(p(642), root.winfo_reqheight())
        root.geometry(f"{w}x{h}")
        root.minsize(max(p(742), root.winfo_reqwidth()), h)

    def p(self, value):
        return max(1, round(value * self.scale))

    def font(self, size, bold=False):
        return (FONT, -self.p(size), "bold" if bold else "normal")

    def label(self, parent, text, size=14, bold=False, color=INK, bg=None, **kw):
        return tk.Label(parent, text=text, font=self.font(size, bold), fg=color,
                        bg=bg or parent["bg"], anchor="w", justify="left", **kw)

    def button(self, parent, text, action, style="normal"):
        p = self.p
        bg, fg = {"primary": (ACCENT, CARD), "normal": (PALE, ACCENT),
                  "link": (CARD, ACCENT), "tab": (CARD, INK)}[style]
        return tk.Button(parent, text=text, command=action, font=self.font(13 if style == "link" else 14, True),
                         bg=bg, fg=fg, activebackground="#CAEBE3", activeforeground=ACCENT, relief="flat",
                         bd=0, highlightthickness=0, padx=p(5 if style == "link" else 14),
                         pady=p(5 if style == "link" else 8), cursor="hand2")

    def entry(self, parent, **kw):
        return tk.Entry(parent, relief="flat", font=self.font(14), bd=self.p(5), fg=INK, bg="#F9FBFC",
                        width=15, highlightthickness=1, highlightbackground=LINE, highlightcolor=ACCENT, **kw)

    def show(self, idx):
        for i, page in enumerate(self.pages):
            page.pack_forget()
            self.tabs[i].configure(fg=ACCENT if i == idx else SUB)
            self.lines[i].configure(bg=ACCENT if i == idx else CARD)
        self.pages[idx].pack(fill="both", expand=True, padx=self.p(24), pady=self.p(12))

    def card(self, parent, heading, note):
        p = self.p
        card = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=LINE, padx=p(16), pady=p(6))
        card.pack(fill="x", pady=(0, p(7)))
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", pady=(0, p(5)))
        self.label(head, heading, 15, True).pack(side="left")
        self.label(head, note, 12, color=SUB).pack(side="left", padx=(p(14), 0))
        return card

    def field(self, parent, key):
        p = self.p
        title, url = FIELDS[key]
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=p(2))
        row.grid_columnconfigure(1, weight=1)
        row.grid_columnconfigure(0, minsize=p(216))
        row.grid_columnconfigure(4, minsize=p(66))
        self.label(row, title, 13, True).grid(row=0, column=0, sticky="w")
        field = self.entry(row, show="●", exportselection=False)
        field.grid(row=0, column=1, sticky="ew", padx=(0, p(8)))
        chip = self.label(row, "", 12, color=SUB, width=7)
        chip.grid(row=0, column=2)
        flag = tk.BooleanVar()
        tk.Checkbutton(row, text="清除", font=self.font(12), fg=SUB, bg=CARD, activebackground=CARD,
                       variable=flag, command=lambda: field.configure(state="disabled" if flag.get() else "normal")).grid(row=0, column=3)
        if url:
            self.button(row, "说明 ↗" if key == "unpaywall" else "申请 ↗",
                        lambda: webbrowser.open_new_tab(url), "link").grid(row=0, column=4, sticky="e")
        self.fields[key], self.flags[key], self.chips[key] = field, flag, chip

    def settings_page(self, page):
        p = self.p
        org = self.card(page, "机构全文", "需学校订阅及 API 权限；Insttoken 仅在机构另行提供时填写。")
        for key in ("elsevier", "insttoken", "wiley"):
            self.field(org, key)
        public = self.card(page, "开放获取", "PMC、Frontiers、MDPI 等免密钥。OpenAlex、CORE 仅在配置密钥后调用，消耗账户额度。")
        for key in ("unpaywall", "openalex", "core", "semanticscholar"):
            self.field(public, key)
        folder = self.card(page, "下载目录", "只保存到本机，不自动上传全文。")
        self.button(folder, "选择目录", self.browse).pack(side="right", padx=(p(10), 0))
        self.entry(folder, textvariable=self.folder, state="readonly", readonlybackground="#F9FBFC").pack(side="left", fill="x", expand=True)
        foot = tk.Frame(page, bg=BG)
        foot.pack(side="bottom", fill="x", pady=(p(3), 0))
        self.button(foot, "  保存设置  ", self.save, "primary").pack(side="right")
        self.notice = self.label(foot, "输入新值可替换；留空保留原值，勾选清除后保存才会删除。", 12, color=SUB)
        self.notice.pack(side="left")

    def browse(self):
        path = filedialog.askdirectory(parent=self.root, title="选择论文保存目录", initialdir=self.folder.get())
        if path:
            self.folder.set(str(Path(path)))

    def sync(self):
        for key, field in self.fields.items():
            field.configure(state="normal")
            field.delete(0, "end")
            self.flags[key].set(False)
            ready = self.status["configured"][key]
            self.chips[key].configure(text="已保存" if ready else "未设置", fg=ACCENT if ready else SUB)

    def dirty(self):
        return (self.folder.get() != self.status["output"] or any(f.get() for f in self.fields.values())
                or any(f.get() for f in self.flags.values()))

    def save(self):
        removals = [k for k, flag in self.flags.items() if flag.get()]
        if removals and not messagebox.askyesno("清除已存配置？", "将清除：" + "、".join(FIELDS[k][0] for k in removals), parent=self.root):
            return
        try:
            updated = merge_changes(vault.load(), {k: f.get() for k, f in self.fields.items()}, removals, self.folder.get())
            self.status = vault.status(vault.save(updated))
            self.sync()
            self.notice.configure(text="已在本机加密保存。切换到「单篇试下载」可验证访问权限。", fg=ACCENT)
        except vault.SettingsError as err:
            messagebox.showerror("保存失败", str(err), parent=self.root)
        except OSError:
            messagebox.showerror("保存失败", "无法写入本地设置，请检查权限。", parent=self.root)

    def test_page(self, page):
        p = self.p
        card = self.card(page, "测试文献", "只使用已保存的设置。选定出版商可单独验证机构授权。")
        self.label(card, "DOI、文章链接、PMCID、arXiv 或仓储编号（如 zenodo:15274182）", 13, color=SUB).pack(anchor="w", pady=(p(6), p(4)))
        self.identifier = self.entry(card)
        self.identifier.pack(fill="x", pady=(0, p(10)))
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x")
        self.select = ttk.Combobox(row, state="readonly", values=list(OPTIONS), font=self.font(14), width=31)
        self.select.current(0)
        self.select.pack(side="left", ipady=p(4))
        self.start_btn = self.button(row, "开始下载", self.start, "primary")
        self.select.bind("<<ComboboxSelected>>", lambda _: self.update_action())
        self.start_btn.pack(side="right")
        self.button(row, "清空编号", lambda: self.identifier.delete(0, "end"), "link").pack(side="right", padx=p(14))
        self.report = self.report_box(page, "下载结果", "只显示来源、保存位置和诊断，不显示凭据。")
        self.display("请输入自己的论文编号。测试开放论文时，选择「仅开放获取」。\n\n验证 Wiley 时请选择 Wiley，并输入学校已订阅的 DOI。\n验证 Elsevier 时如无 PDF 权限，将尝试获取全文 XML。")
        foot = tk.Frame(page, bg=BG)
        foot.pack(side="bottom", fill="x")
        self.open_download = self.result_button(foot, lambda: self.open_file(self.download_path))
        self.button(foot, "打开下载目录", self.open_folder).pack(side="right", padx=p(8))
        self.label(foot, "试下载更新原文副本；查附件仅保存清单。", 12, color=SUB).pack(side="left")

    def reading_page(self, page):
        p = self.p
        self.xml_file = tk.StringVar()
        self.output_dir = tk.StringVar()
        self.offline = tk.BooleanVar(value=True)
        card = self.card(page, "Elsevier 全文 XML", "一次选择一个本地文件，不支持 PMC 或 Europe PMC 的 JATS。")
        inputs = tk.Frame(card, bg=CARD)
        inputs.pack(fill="x", pady=p(5))
        inputs.grid_columnconfigure(1, weight=1)
        self.reading_controls = []
        for i, (label, var, button, choose) in enumerate((
                ("本地文件", self.xml_file, "选择 XML", self.choose_xml),
                ("输出目录", self.output_dir, "选择目录", self.choose_output))):
            self.label(inputs, label, 13, True).grid(row=i, column=0, sticky="w")
            self.entry(inputs, textvariable=var, state="readonly", readonlybackground="#F9FBFC").grid(
                row=i, column=1, sticky="ew", padx=p(10), pady=p(4))
            picker = self.button(inputs, button, choose)
            picker.grid(row=i, column=2, sticky="ew")
            self.reading_controls.append(picker)
        clear = self.button(inputs, "清空", lambda: self.output_dir.set(""), "link")
        clear.grid(row=1, column=3, padx=(p(6), 0))
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x")
        offline = tk.Checkbutton(row, text="离线（只使用本地原图）", variable=self.offline, font=self.font(13),
                                 fg=INK, bg=CARD, activebackground=CARD)
        offline.pack(side="left")
        self.reading_controls.extend((clear, offline))
        self.convert_btn = self.button(row, "开始转换", self.convert, "primary")
        self.convert_btn.pack(side="right")
        self.label(card, "取消离线后，可能使用已保存的 Elsevier 凭据联网补图并消耗额度。", 12, color=SUB).pack(anchor="w")
        self.conversion = self.report_box(page, "转换结果", "阅读版为重排 PDF，页码与原刊不同。", height=6)
        foot = tk.Frame(page, bg=BG)
        foot.pack(side="bottom", fill="x")
        self.open_reading = self.result_button(foot, lambda: self.open_file(self.reading_path))
        self.label(foot, "保留原 XML，不覆盖已有阅读版。", 12, color=SUB).pack(side="left")
        self.reset_reading()
        for var in (self.xml_file, self.output_dir):
            var.trace_add("write", self.reset_reading)

    def reset_reading(self, *_):
        self.reading_path = None
        self.open_reading.configure(state="disabled")
        self.display("输出目录留空时，阅读版保存在 XML 旁边。\n离线原图示例：文章.xml 对应 文章.images/gr1_high.jpg。",
                     box=self.conversion)

    def choose_xml(self):
        path = filedialog.askopenfilename(parent=self.root, title="选择 Elsevier 全文 XML",
                                          initialdir=self.status["output"], filetypes=[("XML 文件", "*.xml")])
        if path:
            self.xml_file.set(str(Path(path)))

    def choose_output(self):
        path = filedialog.askdirectory(parent=self.root, title="选择阅读版输出目录")
        if path:
            self.output_dir.set(str(Path(path)))

    def report_box(self, page, title, note, height=8):
        results = self.card(page, title, note)
        box = tk.Text(results, height=height, width=1, wrap="word", font=self.font(13), fg=SUB, bg="#F5F8FA",
                      relief="flat", padx=self.p(12), pady=self.p(10), spacing3=self.p(3))
        scroll = ttk.Scrollbar(results, orient="vertical", command=box.yview)
        box.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        box.pack(fill="both", expand=True)
        return box

    def result_button(self, parent, command):
        button = self.button(parent, "打开结果文件", command)
        button.configure(state="disabled")
        button.pack(side="right")
        return button

    def open_file(self, name):
        path = Path(name or "")
        try:
            if (not local_path(path) or path.suffix.lower() not in (".xml", ".pdf")
                    or path.is_symlink() or not path.is_file()):
                raise OSError
            os.startfile(str(path))
        except OSError:
            messagebox.showerror("打开失败", "请确认结果文件仍在本机，并已设置对应的默认应用。", parent=self.root)

    def open_folder(self):
        folder = Path(self.status["output"])
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except OSError:
            self.display("无法打开已设置的下载目录。", RED)

    def display(self, text, color=SUB, box=None):
        box = box or self.report
        box.configure(state="normal", fg=color)
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    def run_task(self, button, progress, done, fn, *args):
        # Only the Tk thread reads widgets or updates them. One job owns the queue.
        self.busy = True
        label = button["text"]
        self.select.configure(state="disabled")
        button.configure(text=progress)
        controls = (self.start_btn, self.convert_btn, self.check_btn, *self.reading_controls)
        for control in controls:
            control.configure(state="disabled")

        def finish():
            try:
                result = self.events.get_nowait()
            except queue.Empty:
                self.root.after(120, finish)
                return
            self.busy = False
            self.select.configure(state="readonly")
            button.configure(text=label)
            for control in controls:
                control.configure(state="normal")
            done(result)

        threading.Thread(target=lambda: self.events.put(paper.safe_call(fn, *args)), daemon=True).start()
        self.root.after(120, finish)

    def diagnose(self):
        if not self.busy:
            self.run_task(self.check_btn, "检查中…", self.show_checks, doctor.run)

    def show_checks(self, result):
        if "suggestions" not in result:
            messagebox.showerror("环境自检", result.get("message", "自检失败。"), parent=self.root)
            return

        def state(ready):
            return "就绪" if ready else "未就绪"

        lines = [f"Python {result['python']}  ·  基础命令行：{state(result['ok'])}",
                 f"Tk：{state(result['tk'])}  ·  Chrome / Edge：{state(result['browser'])}",
                 f"阅读版环境：{state(result['reading_ready'])}",
                 "  ·  ".join(f"{name}：{state(ready)}" for name, ready in result["packages"].items()),
                 "", *result["suggestions"], "本次检查未联网，不验证 API 授权。"]
        messagebox.showinfo("环境自检", "\n".join(lines), parent=self.root)

    def convert(self):
        if self.busy:
            return
        self.reading_path = None
        self.open_reading.configure(state="disabled")
        path = self.xml_file.get()
        output_dir = self.output_dir.get() or None
        offline = self.offline.get()
        if Path(path).suffix.lower() != ".xml" or any(not local_path(Path(p)) for p in (path, output_dir) if p):
            self.display("请选择本机的 XML 文件和本地输出目录（可留空）。", RED, self.conversion)
            return
        if not offline and self.dirty():
            self.display("联网补图前，请先返回「密钥与目录」保存设置。", RED, self.conversion)
            return
        try:
            cfg = {} if offline else vault.load()
        except vault.SettingsError as exc:
            self.display(str(exc), RED, self.conversion)
            return
        self.display("正在离线转换…" if offline else "正在转换，可能联网补图…", box=self.conversion)
        self.run_task(self.convert_btn, "转换中…", self.finish_reading,
                      paper.reading_copy, path, cfg, output_dir, offline, False)

    def finish_reading(self, result):
        if not result["ok"] or result.get("edition") != "reading":
            code = result.get("code", "unexpected")
            message = result.get("message", "未能确认生成阅读版。")
            if code == "output_exists":
                message = "已有同名阅读版或校验文件，未覆盖。请先检查已有文件或另选输出目录。"
            self.display(f"转换失败  ·  {code}\n{message}", RED, self.conversion)
            return
        self.reading_path = result["path"]
        self.open_reading.configure(state="normal")
        counts = result.get("counts", {})
        action = "已复用" if result.get("cached") else "已生成"
        lines = [f"{action} XML 转排阅读版  ·  {counts.get('pages', 0)} 页  /  {counts.get('images', 0)} 张图片  /  "
                 f"{counts.get('tables', 0)} 个表格", self.reading_path, result.get("rights", "请按原文许可使用。")]
        self.display("\n".join(lines), ACCENT, self.conversion)

    def update_action(self):
        lookup = OPTIONS[self.select.get()] in paper.supplements.REPOSITORIES
        self.start_btn.configure(text="查询附件" if lookup else "开始下载")

    def finish_inventory(self, output):
        result = (output.get("results") or [output])[0]
        if not result["ok"]:
            text = result.get("code", "") + "  " + result.get("message", "清单校验失败。")
            if snapshot := result.get("local_snapshot"):
                text += f"\n本地复核通过：{len(snapshot['supplements'])} 项（非最新清单）"
                for item in snapshot["supplements"]:
                    text += "\n" + item["path"]
            self.display(text, RED)
            return
        items = result["supplements"]
        lines = [f"{result['source']} · {len(items)} 项候选 · 仅保存清单，未下载附件。", result["inventory"]]
        if result.get("warnings"):
            lines.append("清单可能不完整：" + ", ".join(result["warnings"]))
        for item in items:
            note = "" if item["supported"] else "（格式或大小超限）"
            lines.append(f"{item['ref']}  {item['filename']}{note}")
        self.display("\n".join(lines), ACCENT)

    def start(self):
        if self.busy:
            return
        self.download_path = None
        self.open_download.configure(state="disabled")
        if self.dirty():
            self.display("你有尚未保存的修改，请先返回「密钥与目录」保存设置。", RED)
            return
        source, text = OPTIONS[self.select.get()], self.identifier.get()
        if source in paper.supplements.REPOSITORIES:
            opts = paper.parse_args(["download", "--source", source, "--discover-supplements", "--", text])
            self.display("正在查询公开仓储，只核对关联并保存清单，不下载文件。")
            self.run_task(self.start_btn, "查询中…", self.finish_inventory, paper.cli, opts)
            return
        try:
            cfg = vault.load()
            if source == "core" and not cfg.get("core"):
                self.display("请先在「密钥与目录」填写并保存 CORE API Key。CORE 按账户额度使用。", RED)
                return
            fmt = "xml" if source in paper.XML_ONLY else "auto"
            job = paper.Fetch(text, cfg, source=source, fmt=fmt, refresh=True)
        except (paper.Failure, vault.SettingsError) as exc:
            self.display(str(exc), RED)
            return
        self.display("正在请求全文并检查文件，请稍候…\nWiley 两次请求之间至少间隔 10 秒。")
        self.run_task(self.start_btn, "下载中…", self.finish_download, job.run)

    def finish_download(self, result):
        if result["ok"]:
            self.download_path = result["path"]
            self.open_download.configure(state="normal")
            label = "本地导入" if result.get("acquisition") == "local_import" else "已下载"
            lines = [f"{label}  ·  {result['source']}   /   {result['format'].upper()}   /   {result['bytes'] / 1048576:.2f} MB",
                     result["path"], result.get("rights", "请按原文许可使用。")]
            if result["source"] in ("core", "semanticscholar"):
                lines.append("此 PDF 可能是作者版本，请核对是否为所需版本。")
            if result.get("edition") == "preprint":
                lines.append(f"预印本 v{result['preprint_version']}，不是正式期刊版。")
                if result.get("acquisition") == "local_import":
                    lines.append("本机导入的 XML，未联网确认最新版本。")
                if result.get("published_doi"):
                    lines.append("另有发表版 DOI：" + result["published_doi"])
            elif result.get("edition") == "author_manuscript":
                lines.append("PMC 作者稿，非原刊排版。TDM 许可不等于开放再分发。")
            elif result["source"] == "efetch":
                lines.append("EFetch 返回的 XML 版本未经确认，请核对。")
            if result.get("license") and result["source"] in paper.XML_ONLY:
                lines.append("许可：" + result["license"])
        else:
            lines = [result.get("message", "未取得全文。请检查下方各来源的响应。")]
        for row in result.get("attempts", []):
            lines.append("{source} · {format} · {code}  {message}".format(**row))
        self.display("\n".join(lines), ACCENT if result["ok"] else RED)

    def close(self):
        if self.busy:
            messagebox.showinfo("任务进行中", "请等待本次任务结束后再关闭。", parent=self.root)
            return
        if not self.dirty() or messagebox.askyesno("放弃更改？", "尚未保存设置，确定要退出吗？", parent=self.root):
            self.root.destroy()


def main():
    ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    root.withdraw()
    try:
        Panel(root)
    except vault.SettingsError as exc:
        messagebox.showerror("PaperFetch", str(exc), parent=root)
        root.destroy()
        return
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
