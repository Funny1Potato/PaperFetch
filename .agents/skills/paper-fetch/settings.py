"""PaperFetch native settings panel. Never display previously stored secrets."""
import ctypes
import os
import queue
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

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
}
OPTIONS = {"自动选择 · 优先开放 PDF": "auto", "仅开放获取": "oa", "Elsevier · PDF / XML": "elsevier",
           "Wiley · TDM PDF": "wiley", "PubMed Central": "pmc", "OpenAlex · 计量": "openalex",
           "Unpaywall · 开放仓储": "unpaywall", "arXiv": "arxiv", "PLOS": "plos"}


def merge_changes(current, edits, removals, output):
    updated = dict(current, output=output)
    for key in FIELDS:
        if key in removals:
            updated[key] = ""
        elif edits.get(key, "").strip():
            updated[key] = edits[key].strip()
    return vault.validate(updated)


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
        root.protocol("WM_DELETE_WINDOW", self.close)
        top = tk.Frame(root, bg=CARD)
        top.pack(fill="x")
        icon = tk.Canvas(top, width=p(38), height=p(38), bg=ACCENT, highlightthickness=0)
        icon.pack(side="left", padx=(p(26), p(12)), pady=p(17))
        icon.create_rectangle(p(10), p(7), p(27), p(29), width=p(2), outline=CARD)
        for y, end in ((13, 23), (18, 23), (23, 19)):
            icon.create_line(p(14), p(y), p(end), p(y), width=p(2), fill=CARD)
        self.label(top, "文献下载", 20, True).pack(side="left")
        self.label(top, "PaperFetch", 13, color=SUB).pack(side="left", padx=p(11), pady=(p(5), 0))
        self.label(top, "Windows 账户加密", 12, True, ACCENT, PALE, padx=p(12), pady=p(6)).pack(side="right", padx=p(26))
        tabs = tk.Frame(root, bg=CARD)
        tabs.pack(fill="x")
        self.tabs, self.lines = [], []
        for i, name in enumerate(("密钥与目录", "单篇试下载")):
            box = tk.Frame(tabs, bg=CARD)
            box.pack(side="left", padx=(p(26) if not i else p(12), 0))
            btn = self.button(box, name, lambda idx=i: self.show(idx), "tab")
            btn.pack()
            line = tk.Frame(box, height=p(3))
            line.pack(fill="x")
            self.tabs.append(btn)
            self.lines.append(line)
        self.pages = [tk.Frame(root, bg=BG) for _ in range(2)]
        self.settings_page(self.pages[0])
        self.test_page(self.pages[1])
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
        self.pages[idx].pack(fill="both", expand=True, padx=self.p(24), pady=self.p(16))

    def card(self, parent, heading, note):
        p = self.p
        card = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=LINE, padx=p(16), pady=p(10))
        card.pack(fill="x", pady=(0, p(10)))
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", pady=(0, p(5)))
        self.label(head, heading, 15, True).pack(side="left")
        self.label(head, note, 12, color=SUB).pack(side="left", padx=(p(14), 0))
        return card

    def field(self, parent, key):
        p = self.p
        title, url = FIELDS[key]
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=p(4))
        row.grid_columnconfigure(1, weight=1)
        row.grid_columnconfigure(0, minsize=p(155))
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
        public = self.card(page, "开放获取", "PMC、arXiv、PLOS 免密钥。填写 OpenAlex 后会使用账户额度。")
        self.field(public, "unpaywall")
        self.field(public, "openalex")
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
        self.label(card, "DOI、doi.org 链接、PMCID 或 arXiv 编号", 13, color=SUB).pack(anchor="w", pady=(p(6), p(4)))
        self.identifier = self.entry(card)
        self.identifier.pack(fill="x", pady=(0, p(10)))
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x")
        self.select = ttk.Combobox(row, state="readonly", values=list(OPTIONS), font=self.font(14), width=26)
        self.select.current(0)
        self.select.pack(side="left", ipady=p(4))
        self.start_btn = self.button(row, "开始下载", self.start, "primary")
        self.start_btn.pack(side="right")
        self.button(row, "填入开放示例", self.example, "link").pack(side="right", padx=p(14))
        results = self.card(page, "下载结果", "只显示来源、保存位置和诊断，不显示凭据。")
        self.report = tk.Text(results, height=8, width=1, wrap="word", font=self.font(13), fg=SUB, bg="#F5F8FA",
                              relief="flat", padx=p(12), pady=p(10), spacing3=p(3))
        scroll = ttk.Scrollbar(results, orient="vertical", command=self.report.yview)
        self.report.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.report.pack(fill="both", expand=True)
        self.display("可先用开放示例检查下载链路。\n\n验证 Wiley 时请选择 Wiley，并输入学校已订阅的 DOI。\n验证 Elsevier 时如无 PDF 权限，将尝试获取全文 XML。")
        foot = tk.Frame(page, bg=BG)
        foot.pack(side="bottom", fill="x")
        self.button(foot, "打开下载目录", self.open_folder).pack(side="right")
        self.label(foot, "试下载会重新请求原文，成功后更新同名副本。", 12, color=SUB).pack(side="left")

    def example(self):
        self.identifier.delete(0, "end")
        self.identifier.insert(0, "10.1016/j.fochx.2023.101007")
        self.select.current(1)

    def open_folder(self):
        folder = Path(self.status["output"])
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except OSError:
            self.display("无法打开已设置的下载目录。", RED)

    def display(self, text, color=SUB):
        self.report.configure(state="normal", fg=color)
        self.report.delete("1.0", "end")
        self.report.insert("1.0", text)
        self.report.configure(state="disabled")

    def start(self):
        if self.busy:
            return
        if self.dirty():
            self.display("你有尚未保存的修改，请先返回「密钥与目录」保存设置。", RED)
            return
        source, text = OPTIONS[self.select.get()], self.identifier.get()
        try:
            job = paper.Fetch(text, vault.load(), source=source, refresh=True)
        except (paper.Failure, vault.SettingsError) as exc:
            self.display(str(exc), RED)
            return
        self.busy = True
        self.start_btn.configure(state="disabled", text="下载中…")
        self.display("正在请求全文并检查文件，请稍候…\nWiley 两次请求之间至少间隔 10 秒。")
        threading.Thread(target=lambda: self.events.put(paper.safe_call(job.run)), daemon=True).start()
        self.root.after(120, self.finish)

    def finish(self):
        try:
            result = self.events.get_nowait()
        except queue.Empty:
            self.root.after(120, self.finish)
            return
        self.busy = False
        self.start_btn.configure(state="normal", text="开始下载")
        if result["ok"]:
            lines = ["已下载  ·  {}   /   {}   /   {:.2f} MB".format(result["source"], result["format"].upper(), result["bytes"] / 1048576),
                     result["path"], result.get("rights", "请按原文许可使用。")]
        else:
            lines = [result.get("message", "未取得全文。请检查下方各来源的响应。")]
        for row in result.get("attempts", []):
            lines.append("{source} · {format} · {code}  {message}".format(**row))
        self.display("\n".join(lines), ACCENT if result["ok"] else RED)

    def close(self):
        if self.busy:
            messagebox.showinfo("下载中", "请等待本次试下载结束后再关闭。", parent=self.root)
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
