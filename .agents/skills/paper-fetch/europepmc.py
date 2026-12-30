"""Open Europe PMC records only. Resolve an identity before requesting XML or a ZIP."""
import re
from urllib.parse import urlencode

import net
import supp_pmc
from discovery import EPMC
from net import Failure


def _retracted(hit):
    if hit.get("isRetracted") in (True, "Y", "true"):
        return True
    types = (hit.get("pubTypeList") or {}).get("pubType") or []
    if any(str(t).lower() == "retracted publication" for t in types):
        return True
    notices = (hit.get("commentCorrectionList") or {}).get("commentCorrection") or []
    return any(str(n.get("type", "")).lower().replace(" ", "") == "retractionin" for n in notices)


def match(identifier):
    """Resolve the article only. Callers still have to check access separately."""
    if identifier.startswith("10."):
        term, key = f'DOI:"{identifier}"', "doi"
    elif re.fullmatch(r"PMC[1-9][0-9]{0,11}", identifier):
        # The live service returns zero hits for a quoted PMCID.
        term, key = "PMCID:" + identifier, "pmcid"
    else:
        raise Failure("wrong_id", "Europe PMC 需要 DOI 或 PMCID。")
    query = urlencode({"query": term, "resultType": "core", "format": "json", "pageSize": 10})
    data = net.metadata(EPMC + "search?" + query)
    block = data.get("resultList")
    hits = block.get("result") if isinstance(block, dict) else None
    if not isinstance(hits, list) or data.get("errCode") not in (None, 0, "0") or data.get("error"):
        raise Failure("invalid_response", "Europe PMC 未返回有效的检索结果。")
    matches = [h for h in hits if isinstance(h, dict) and str(h.get(key)).lower() == identifier.lower()
               and isinstance(h.get("pmcid"), str) and re.fullmatch(r"PMC[1-9][0-9]{0,11}", h["pmcid"])]
    if not matches:
        raise Failure("no_pmcid", "Europe PMC 未返回与请求编号一致的 PMCID。")
    if len(matches) != 1 or int(data.get("hitCount", len(hits))) > len(hits):
        raise Failure("ambiguous_record", "Europe PMC 匹配结果不唯一或不完整，未选择版本。")
    hit = matches[0]
    if _retracted(hit):
        raise Failure("retracted", "Europe PMC 标记为撤稿，停止自动下载。")
    return hit


def resolve(identifier):
    hit = match(identifier)
    if hit.get("isOpenAccess") != "Y" or hit.get("inEPMC") == "N":
        raise Failure("not_oa", "Europe PMC 未确认可用的开放全文。")
    doi = supp_pmc.check_doi(hit["doi"]) if hit.get("doi") else None
    return {"pmcid": hit["pmcid"], "doi": doi, "has_suppl": {"Y": True, "N": False}.get(hit.get("hasSuppl"))}


def validate(root, identifier, record=None):
    """Also used offline for cached XML. Only front matter identifies the article."""
    doi, pmcid, _ = supp_pmc.jats_identity(root)
    if not pmcid or identifier.lower() not in {pmcid.lower(), (doi or "").lower()}:
        raise Failure("wrong_article", "Europe PMC 全文缺少匹配的文章编号。")
    if record and (record["pmcid"] != pmcid or
                   (record["doi"] and record["doi"].lower() != (doi or "").lower())):
        raise Failure("wrong_article", "Europe PMC 全文与检索记录不符。")
    if root.get("article-type") == "retracted-article":
        raise Failure("retracted", "Europe PMC 正文已标记撤稿，停止自动下载。")
    body = root.find("./{*}body")
    if body is None or len("".join(body.itertext()).strip()) < 120:
        raise Failure("metadata_only", "Europe PMC 未返回可核验的 JATS 正文。")
