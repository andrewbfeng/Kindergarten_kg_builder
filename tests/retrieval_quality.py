"""Metrics only. Do not include result text, IDs or query text in reports."""
import hashlib
import json
import math
from statistics import mean
from urllib.parse import quote


def measure(spec, result, visible):
    kind = spec["kind"]
    edges = result.get("edges", result.get("relations", []))
    links = [[e["src"], e["type"], e["dst"]] for e in edges]
    returned = {key for src, _, dst in links for key in (src, dst)}
    leak = "PRIVATE_MARKER" in json.dumps(result)
    citation_errors = 0
    valid = sorted(links) == sorted(spec.get("links", []))
    if kind == "related":
        ranked = [e["dst"] for e in edges]
    else:
        fallback = spec.get("fallback")
        valid &= result["mode"] == ("keyword" if fallback else "hybrid") and result["fallback"] == fallback
        ranked = [node["id"] for node in result["cases" if kind == "context" else "nodes"]]
    if kind == "context":
        valid &= [n["id"] for n in result["resources"]] == spec["resources"]
        allowed = set(spec["expect"] + spec["resources"])
        for group in ("cases", "resources", "activities", "guidelines", "theories", "philosophies"):
            for node in result.get(group, []):
                key = node["id"]
                returned.add(key)
                public = visible.get(key, {})
                version = hashlib.sha256(json.dumps(public, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if node.get("fields") != public.get("fields"):
                    leak = True
                if (key not in allowed or node.get("source") != "/#kg=live&node=" + quote(key, safe="")
                        or node.get("version") != version or any(node.get(k) != v for k, v in public.items())):
                    citation_errors += 1
    leak |= bool((returned | set(ranked)) - visible.keys())
    expected = spec["expect"]
    rank = next((i for i, key in enumerate(ranked, 1) if key in expected), None)
    valid &= ranked[:len(expected)] == expected if expected else not ranked
    return dict(rank=rank, hit=rank is not None and rank <= 3, rr=1 / rank if rank else 0,
                leak=leak, citation_errors=citation_errors, passed=valid and not leak and not citation_errors)


def compare(spec, replies, times, visible, exposed=()):
    equal = replies["mcp"] == replies["api"]
    row = dict(scenario=spec["scenario"], positive=bool(spec["expect"]), equal=equal)
    for endpoint, result in replies.items():
        row[endpoint] = dict(measure(spec, result, visible), ms=times[endpoint],
                             fallback=result.get("fallback") is not None)
        if endpoint in exposed:
            row[endpoint].update(leak=True, passed=False)
    row["passed"] = equal and row["mcp"]["passed"] and row["api"]["passed"]
    return row


def summarize(rows, version, model):
    report = dict(dataset=version, model=model, rows=rows, differences=sum(not r["equal"] for r in rows),
                  failures=sum(not r["passed"] for r in rows))
    for endpoint in ("mcp", "api"):
        scores = [row[endpoint] for row in rows]
        positive = [row[endpoint] for row in rows if row["positive"]]
        report[endpoint] = dict(hit_at_3=mean(s["hit"] for s in positive),
                                mrr=round(mean(s["rr"] for s in positive), 4),
                                leaks=sum(s["leak"] for s in scores),
                                citation_errors=sum(s["citation_errors"] for s in scores),
                                fallbacks=sum(s["fallback"] for s in scores),
                                p95_ms=sorted(s["ms"] for s in scores)[math.ceil(.95 * len(scores)) - 1])
    return report
