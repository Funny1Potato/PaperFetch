"""Bounded file queues, progress, checkpoints and local citation-name exports."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unicodedata

from net import Failure

LIMIT = 20
QUEUE_LIMIT = 500
MAX_INPUT = 1024 * 1024
COLUMNS = ("year", "author", "journal", "title")


def read_queue(filename):
    path = Path(filename)
    if path.suffix.lower() not in (".txt", ".csv") or not path.is_file():
        raise Failure("invalid_input", "请选择 UTF-8 编码的 TXT 或 CSV 清单。")
    with path.open("rb") as f:
        raw = f.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise Failure("batch_limit", "输入清单最大 1 MiB。")
    try:
        data = raw.decode("utf-8-sig")
        if path.suffix.lower() == ".txt":
            rows = []
            for line in io.StringIO(data, newline=None):
                if line.strip() and not line.lstrip().startswith("#"):
                    rows.append({"id": line.strip()})
                    if len(rows) > QUEUE_LIMIT:
                        break
        else:
            reader = csv.reader(io.StringIO(data, newline=""), strict=True)
            header = [s.strip().lower() for s in next(reader, [])]
            keys = [s for s in header if s in ("id", "doi", "pmcid", "arxiv")]
            if len(keys) != 1 or len(set(header)) != len(header):
                raise Failure("invalid_csv", "CSV 只需一个标识符列（id、doi、pmcid 或 arxiv），列名不能重复。")
            rows = []
            for values in reader:
                if not any(s.strip() for s in values):
                    continue
                if len(values) != len(header):
                    raise Failure("invalid_csv", f"CSV 第 {reader.line_num} 行列数与表头不符。")
                fields = dict(zip(header, values))
                rows.append({"id": fields[keys[0]].strip(),
                             **{k: fields.get(k, "").strip() for k in COLUMNS}})
                if len(rows) > QUEUE_LIMIT:
                    break
    except (UnicodeError, csv.Error):
        raise Failure("invalid_input", "清单需为 UTF-8 文本，CSV 请检查引号和列长度。") from None
    if not rows or len(rows) > QUEUE_LIMIT:
        raise Failure("batch_limit", "清单应包含 1–500 条记录。")
    return rows


def inputs(opts):
    filename = getattr(opts, "input_file", None)
    resume = getattr(opts, "resume", False)
    if bool(opts.ids) == bool(filename):
        raise Failure("invalid_input", "请提供标识符，或单独使用 --input-file 指定清单。")
    if resume and (not filename or opts.refresh):
        raise Failure("invalid_options", "--resume 需要 --input-file，且不能同时刷新缓存。")
    rows = read_queue(filename) if filename else [{"id": raw} for raw in opts.ids]
    if len(rows) > LIMIT and not resume:
        raise Failure("batch_limit", "每次最多 20 条；较长清单请使用 --input-file 和 --resume 分批运行。")
    if getattr(opts, "name_style", "id") == "citation" and not any(
            row.get(k) for row in rows for k in COLUMNS):
        raise Failure("missing_metadata", "引文命名需要 CSV 中包含 year、author、journal 或 title，不另行联网查询。")
    return rows


def _component(value, length):
    text = unicodedata.normalize("NFKC", value)
    text = re.sub(r'[<>:"/\\|?*]', " ", text)
    text = "".join(c if c.isprintable() else " " for c in text)
    return " ".join(text.split())[:length].strip(" .")


def citation_copy(row, receipt):
    """Export a separate readable file. Keep canonical cache paths stable across tasks."""
    labels = [_component(row.get(k, ""), n) for k, n in zip(COLUMNS, (8, 24, 32, 80))]
    stem = " - ".join(s for s in labels if s)
    if not stem:
        return {"naming_warning": "missing_metadata"}
    source = Path(receipt["path"])
    folder = source.parent / "named"
    if folder.is_symlink() or folder.resolve() != source.parent.resolve() / "named":
        raise Failure("unsafe_output", "请将 named 设为普通子目录。")
    folder.mkdir(exist_ok=True)
    suffix = " [阅读版]" if receipt.get("edition") == "reading" else ""
    suffix += " - " + receipt["sha256"][:12] + source.suffix
    if re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:[ .]|$)", stem):
        stem = "_" + stem
    # Keep both UTF-8 byte length and Windows path length reasonable.
    while stem and (len((stem + suffix).encode()) > 235 or
                    len(str(folder / (stem + suffix)).encode("utf-16-le")) > 490):
        stem = stem[:-1]
    if not stem:
        raise Failure("name_too_long", "下载目录路径太长，未生成引文命名副本。")
    target = folder / (stem.rstrip(" .") + suffix)
    if target.is_symlink():
        raise Failure("output_exists", "引文命名目标已被占用。")
    if target.exists():
        if (not target.is_file() or target.stat().st_size != receipt["bytes"]
                or _digest(target) != receipt["sha256"]):
            raise Failure("output_exists", "已有不同内容的同名副本，未覆盖。")
    else:
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            stage = Path(temp) / "copy"
            shutil.copyfile(source, stage)
            if _digest(stage) != receipt["sha256"]:
                raise Failure("source_changed", "源文件已变化，未导出副本。")
            if os.name == "nt":
                os.rename(stage, target)
            else:
                os.link(stage, target)
    return {"named_path": str(target)}


def _digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class Checkpoint:
    """Saved indices guide scheduling only. No stored path, code or result is trusted."""
    def __init__(self, rows, cfg, opts):
        key = [rows, opts.source, opts.format, getattr(opts, "reading_pdf", False),
               getattr(opts, "name_style", "id")]
        if getattr(opts, "supplements", False):
            key.append("supplements")
        identity = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24]
        directory = Path(cfg["output"])
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / ("queue-" + identity + ".paperfetch.json")
        self.state = {}
        if self.path.is_symlink():
            raise Failure("unsafe_output", "进度文件不可使用符号链接。")
        if self.path.exists():
            try:
                with self.path.open("rb") as f:
                    raw = f.read(65537)
                if len(raw) > 65536:
                    raise ValueError
                data = json.loads(raw)
                if (not isinstance(data, dict) or data.get("queue") != identity
                        or not isinstance(data.get("attempts"), dict)):
                    raise ValueError
                for k, n in data["attempts"].items():
                    if not k.isdecimal() or not 1 <= int(k) <= len(rows) or type(n) is not int or n < 0:
                        raise ValueError
                    self.state[int(k)] = n
            except (ValueError, RecursionError):
                raise Failure("invalid_checkpoint", "进度文件无效，未覆盖。请先移走进度文件或更换目录。") from None
        self.identity = identity

    def record(self, index):
        self.state[index] = self.state.get(index, 0) + 1
        data = {"queue": self.identity, "attempts": self.state}
        with tempfile.TemporaryDirectory(dir=self.path.parent) as temp:
            stage = Path(temp) / "progress.json"
            stage.write_text(json.dumps(data), encoding="utf-8")
            os.replace(stage, self.path)


def run(rows, opts, cfg, worker, safe_call):
    """Process at most LIMIT new attempts. Resume verifies files, not past success flags."""
    checkpoint = Checkpoint(rows, cfg, opts) if getattr(opts, "resume", False) else None
    progress = getattr(opts, "progress", False)
    export = getattr(opts, "name_style", "id") == "citation"
    results = []
    pending = list(enumerate(rows, 1))
    if checkpoint:
        # Visit fresh entries before failures to avoid starving the end of a long list.
        pending.sort(key=lambda pair: checkpoint.state.get(pair[0], 0))
    attempted = 0
    stopped = None
    checkpoint_failed = False
    for index, row in pending:
        result = None
        if checkpoint and index in checkpoint.state:
            prior = safe_call(worker, row["id"], True)
            if prior and prior.get("ok"):
                result = {**prior, "resumed": True}
        if result is None:
            if attempted >= LIMIT:
                stopped = "batch_limit"
                continue
            attempted += 1
            result = safe_call(worker, row["id"], False)
        if result["ok"] and export:
            named = safe_call(citation_copy, row, result)
            if named.get("code"):
                result = {**named, "download": result, "id": result["id"]}
            else:
                result.update(named)
        results.append({"index": index, **result})
        if progress:
            print(json.dumps({"index": index, "processed": len(results), "total": len(rows),
                              "ok": result["ok"], "cached": result.get("cached", False),
                              "code": result.get("code")}), file=sys.stderr, flush=True)
        if checkpoint and not result.get("resumed"):
            try:
                checkpoint.record(index)
            except OSError:
                checkpoint_failed = True
        if (result.get("code") == "http_429"
                or any(a.get("code") == "http_429" for a in result.get("attempts", []))):
            stopped = "http_429"
            break
        if checkpoint_failed:
            stopped = "checkpoint_io"
            break
    results.sort(key=lambda r: r["index"])
    successes = sum(r["ok"] for r in results)
    output = {"ok": successes == len(rows) and not stopped, "successes": successes,
              "not_attempted": len(rows) - len(results), "results": results}
    if checkpoint:
        output.update(checkpoint=str(checkpoint.path), resumed=sum(bool(r.get("resumed")) for r in results))
    if stopped:
        output["stopped"] = stopped
    if checkpoint_failed:
        output["checkpoint_error"] = "checkpoint_io"
    return output
