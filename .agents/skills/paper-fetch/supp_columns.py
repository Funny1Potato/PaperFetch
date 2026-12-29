"""Private, conservative column hints. Only indices and fixed category names leave this module."""
from collections import defaultdict
import re
import unicodedata

_COMPOUND = re.compile(
    r"(?:(?:(?:volatile|identified|aroma|organic|chemical) )*(?:compounds?|analytes?|metabolites?)"
    r"(?: (?:names?|id|identification))?|chemical names?|cas(?: no[.]?| number|号)?|"
    r"(?:挥发性|香气|已鉴定)?(?:化合物|代谢物|分析物)(?:名|名称|编号)?|物质名称)"
)
_IDENTIFIER = re.compile(
    r"(?:(?:gene|compound|metabolite|item|pathway|group|protein|go|category|sample|kegg|feature|peak|"
    r"entry|substance|accession|enzyme|ontology|uniprot) )?(?:no[.]?|names?|id|symbol|identifier|code|"
    r"number|index|description|accession|class|category|serial|type|term|gene|pathway|protein|sample|"
    r"group|annotation)|(?:样品|样本|组别|类别|序号|编号|名称|样品名|样品编号|样本编号)"
)
_STAT = re.compile(
    r"\b(?:[pfqt] ?(?:val|value)|fdr|padj|fc|log[0-9]*fc|ratio|fold|score|vip|statistic|anova|"
    r"correlation|significance|enrichment|zscore|odds|rank|percentile|coefficient|"
    r"mean (?:absolute |squared? )?error|mean square|mse|rmse|log[0-9]*)\b|"
    r"显著性|富集倍数|变化倍数|相关系数|[pq]值|比值"
)
_SPREAD = re.compile(r"\b(?:sd|std|stdev|sem|se|rsd|cv|variance|median|standard (?:error|deviation))\b|"
                     r"标准差|标准误|方差|中位数|变异系数")
_MEAN = re.compile(r"\b(?:means?|avg|averages?)\b|均值|平均值?|组均值")
_RAW = re.compile(r"(?:^raw$|\braw (?:data|values?|measurements?)\b|原始(?:值|数据|测量值|记录))")
_MEASURE = re.compile(r"\b(?:concentrations?|contents?|intensit(?:y|ies)|areas?|abundances?|amounts?|"
                      r"responses?|levels?|measurements?|signals?|readings?)\b|含量|浓度|丰度|强度|峰面积|测量值")
_DERIVED = re.compile(r"\b(?:relative|normalized|normalised|scaled|calculated|pooled|summed|total|"
                      r"percent(?:age)?s?)\b|归一化|百分比|相对|合计|总量|%")
_REPLICATE = re.compile(r"(?:(.+) )?(replicate|rep|重复测定|重复|平行样?|平行测定) *([0-9]{1,4})")
_SERIES = re.compile(r"([^0-9]{1,40}?) *([0-9]{1,3})")
_NOT_SAMPLE = re.compile(r"\b(?:peak|time|day|week|month|year|dose|run|factor|feature|component|stage|"
                         r"batch|group|class|type|code|id|no|index|pc)\b|批次|时间|处理组|峰号|编号")
_UNIT = re.compile(r" *(?:[(][^()]{1,32}[)]|\[[^\[\]]{1,32}\])$")
_SPACE = re.compile(r"[\s_‐‑–—-]+")


def _label(value):
    # Do not truncate a long caption into an apparently meaningful header.
    if not value or len(value) > 256:
        return ""
    return _SPACE.sub(" ", unicodedata.normalize("NFKC", value).casefold()).strip()


def has_label(row):
    """Evidence for another header level without an explicit merged band."""
    for value in row:
        leaf = _UNIT.sub("", _label(value)).strip()
        if (_COMPOUND.fullmatch(leaf) or _IDENTIFIER.fullmatch(leaf) or _REPLICATE.fullmatch(leaf)
                or _MEAN.search(leaf) or _STAT.search(leaf) or _RAW.search(leaf) or _SPREAD.search(leaf)):
            return True
    return False


def summary_label(value):
    """An unscoped caption may veto a raw claim, never assign a role by itself."""
    label = _label(value)
    return bool(label and any(p.search(label) for p in (_MEAN, _SPREAD, _DERIVED, _STAT)))


def _series_groups(candidates, usable):
    """Balanced consecutive suffixes are only structural hints, not replicates."""
    balanced = defaultdict(list)
    for (parent, unit, _), pairs in candidates.items():
        cols, suffixes = zip(*pairs)
        if (2 <= len(cols) <= 12 and usable.issuperset(cols) and cols[-1] - cols[0] + 1 == len(cols)
                and list(suffixes) == list(range(1, len(cols) + 1))):
            balanced[parent, unit, len(cols)].append(list(cols))
    return sorted(g for groups in balanced.values() if len(groups) > 1 for g in groups)


def hints(headers, parents, numbers, text, paired, ambiguous):
    """One exclusive role per column; uncertainty always falls back to unknown."""
    roles = {}
    usable = numbers - paired
    duplicates, replicates, series = defaultdict(list), defaultdict(list), defaultdict(list)
    for col, raw in enumerate(headers, 1):
        label = _label(raw)
        parent = tuple(_label(v) for v in parents.get(col, ()))
        if label:
            duplicates[parent, " ".join(raw.casefold().split())].append(col)
        leaf = _UNIT.sub("", label).strip()
        unit = label[len(leaf):].strip()
        context = " ".join((*parent, label))
        role = "unknown"
        rep = _REPLICATE.fullmatch(leaf)
        # Collect whole families before looking at numeric support. A missing or
        # conflicting sibling must not make a duplicate family look complete.
        derived = _DERIVED.search(context)
        raw_hint = _RAW.search(leaf) or any(_RAW.fullmatch(p) for p in parent)
        if not (_STAT.search(context) or _MEAN.search(context) or _SPREAD.search(context)):
            if rep and not (derived or ambiguous):
                prefix, token, n = rep.groups()
                replicates[parent, unit, prefix, token].append((col, int(n)))
            elif not rep and not raw_hint:
                m = _SERIES.fullmatch(leaf)
                if m and not _NOT_SAMPLE.search(m[1].strip()):
                    series[parent, unit, m[1].strip()].append((col, int(m[2])))
        if not label or not (col in numbers or col in text or col in paired):
            continue
        if _COMPOUND.fullmatch(leaf) and not _STAT.search(label):
            role = "compound_list"
        elif _IDENTIFIER.fullmatch(leaf) and not _STAT.search(label):
            role = "identifier"
        elif col in numbers or col in paired:
            if _STAT.search(context) or (_SPREAD.search(label) and not _MEAN.search(label)):
                role = "statistic"
            elif _MEAN.search(context):
                if not rep and not _RAW.search(context):
                    role = "group_mean"
            elif _SPREAD.search(context):
                role = "statistic"
            elif col in usable and raw_hint and not (ambiguous or rep or derived):
                role = "raw_measurement"
        roles[col] = role

    explicit = sorted([col for col, _ in group] for group in replicates.values()
                      if len(group) > 1 and len({n for _, n in group}) == len(group)
                      and all(col in usable and n > 0 for col, n in group))
    for group in explicit:
        for col in group:
            roles[col] = "raw_measurement"

    # A flat sheet with analyte IDs may have numbered labels without a parent.
    # Report the resemblance, but only assign measurements with a measurement header.
    numbered = []
    has_compounds = "compound_list" in roles.values()
    for group in _series_groups(series, usable):
        if any(_MEASURE.search(_label(p)) for p in parents.get(group[0], ())):
            for col in group:
                roles[col] = "sample_measurement"
        elif not has_compounds:
            continue
        numbered.append(group)

    categories = {name: [] for name in ("raw_measurement", "group_mean", "compound_list", "identifier",
                                         "statistic", "sample_measurement", "unknown")}
    for col in range(1, len(headers) + 1):
        categories[roles.get(col, "unknown")].append(col)
    return {"column_hints": categories, "replicate_hints": explicit, "numbered_group_hints": numbered,
            "duplicate_header_hints": [g for g in duplicates.values() if len(g) > 1]}
