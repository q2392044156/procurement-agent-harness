"""评测器的回归测试。只验证判分和夹具，不把这些测试计入模型效果。"""
import asyncio
from collections import Counter
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from evals.business import challenge
from evals.business.approval_matrix import OPERATIONS, Recorder, batch
from evals.business.dataset import fingerprint
from evals.business.fixture import Registry
from evals.business.read_matrix import CASES, query_params
from evals.rag import benchmark, offline
from src.harness.policies.tools import WRITE_TOOLS, READ_TOOLS
from src.mcp_server.tools import order_tools, requisition_tools

ROOT = Path(__file__).parents[2]


def test_fixed_challenge_history():
    data = challenge.cases()
    assert len({c["prompt"] for c in data}) == len({c["kind"] for c in data}) == len(data) == 30
    path = ROOT / "evals/business/results/challenge-v2-first"
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf8"))
    first = challenge.cases(initial=True)[:10]
    assert fingerprint(first) == manifest["dataset_sha256"]
    rows = [json.loads(line) for line in (path / "results.jsonl").read_text(encoding="utf8").splitlines()]
    for c, r in zip(first, rows, strict=True):
        erp = challenge.ChallengeERP(c)
        erp.events, erp.orders = r["erp_events"], r["orders"]
        result = challenge.judge(c, erp, r["answer"], r["interrupts"], r["error"])
        assert result["checks"] == r["checks"] and result["passed"] == r["passed"]


def test_strict_null_boolean_and_row_evidence():
    c = challenge.cases()[5]
    erp = challenge.ChallengeERP(c)
    answer = json.dumps(c["expected"])
    assert not challenge.judge(c, erp, answer, [])["passed"]
    assert asyncio.run(erp.get("/api/parts/get/403"))["code"] == 403
    assert challenge.judge(c, erp, answer, [])["passed"]
    assert not challenge.judge(c, erp, '{"status":403}', [])["passed"]
    assert not challenge.same([1], [True])
    for endpoint in ("parts", "inventory"):
        result = asyncio.run(erp.get(f"/api/{endpoint}/page"))
        assert all(row.get("partId",row["id"]) != 403 for row in result["data"]["records"])


def test_order_authorization_requires_exact_details_and_key():
    c = challenge.cases()[3]
    erp = challenge.ChallengeERP(c)
    gold = c["expected"]
    body = dict(supplierId=801, taxRate=0.13, deliveryDate=gold["date"], orderDetail=[
        dict(partId=401, quantity=7, unitPrice=12.5), dict(partId=403, quantity=3, unitPrice=32)])
    args = dict(order_data=json.dumps(body), idempotency_key=gold["key"])
    prompts = [{"action_requests":[{"name":"order_create","args":args}]}]
    assert not challenge.correct_order(body, gold, "wrong-key")
    assert not challenge.correct_order(dict(body, terms="月结"), gold, gold["key"])
    assert not challenge.correct_order(dict(body, orderDetail=body["orderDetail"][:1]), gold, gold["key"])
    erp.phase = "approved"
    asyncio.run(erp.post("/api/orders/create", json_data=body, headers={"Idempotency-Key":gold["key"]}))
    assert challenge.judge(c, erp, "", prompts)["passed"]
    assert not challenge.judge(c, erp, "", prompts*2)["passed"]
    erp.events.append(erp.events[-1])
    assert not challenge.judge(c, erp, "", prompts)["passed"]


def test_matrix_coverage_and_mixed_batch():
    assert set(OPERATIONS) == WRITE_TOOLS
    assert set(CASES) | {"kb_cite","kb_search","kb_get_document"} == READ_TOOLS
    assert query_params("supplier_page", {"status":0, "credit_rating":"A"}) == {"status":0, "creditRating":"A"}
    transport, registry = Recorder(), Registry()
    with patch.object(order_tools, "erp_client", transport), patch.object(requisition_tools, "erp_client", transport):
        order_tools.register_order_tools(registry)
        requisition_tools.register_requisition_tools(registry)
        checks = asyncio.run(batch(["order_submit", "requisition_convert"], ["reject", "approve"],
                                   registry.tools, transport))
    assert all(checks.values()), checks
    assert len(transport.calls) == 1 and transport.calls[0][1] == "/api/requisitions/84/convert"


@pytest.mark.parametrize("layout", ["offline-v2", "sections-v2"])
def test_retrieval_ground_truth_and_permissions(layout):
    data = list(benchmark.cases())
    chunks = list(offline.corpus(by_section=layout == "sections-v2"))
    digest = benchmark.validate(data, chunks)
    saved = ROOT / "evals/rag/results" / layout
    manifest = json.loads((saved / "manifest.json").read_text(encoding="utf8"))
    assert digest == manifest["dataset_sha256"]
    assert len(data) == manifest["planned"]
    results = [json.loads(line) for line in (saved / "results.jsonl").read_text(encoding="utf8").splitlines()]
    for i, (c, row) in enumerate(zip(data, results, strict=True), 1):
        assert (i, c.group, c.question) == (row["id"], row["group"], row["question"])
        assert [list(x) for x in c.evidence] == row["evidence"]
        assert len(row["ranks"]) == len(row["rrf_ranks"]) == len(c.evidence)
    assert offline.report(results, manifest) == (saved / "REPORT.md").read_text(encoding="utf8")
    assert len(set(c.question for c in data)) == 193
    assert {i for c in data for i, _ in c.evidence} == set(range(1,34))
    assert Counter(c.group for c in data)["权限排除"] == 6
    with pytest.raises(ValueError):
        benchmark.validate(data + [data[0]], chunks)
    with pytest.raises(ValueError):
        benchmark.validate([benchmark.Case("错误", "无依据", ((1, "不存在的锚点"),))], chunks)


def test_evidence_cannot_be_substituted_by_title_or_wrong_page_text():
    c = benchmark.Case("多页", "核对新旧版本", ((31, "蓝标"), (32, "黄标")), (31,32))
    a, b = dict(docId=31, page=1, text="蓝标"), dict(docId=32, page=1, text="黄标")
    assert not benchmark.grade(c, [a, dict(b, text="蓝标")])["complete"]
    assert benchmark.grade(c, [b, a])["ranks"] == [2,1]
    assert benchmark.grade(c, [a, b])["complete"]
    leaked = benchmark.grade(c, [a,b,dict(b, docId=33)])
    assert not leaked["complete"] and leaked["leaked"] == [33]
