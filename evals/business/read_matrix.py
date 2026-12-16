"""只读工具契约评测。真实工具 + 记录请求的 HTTP 替身，检查参数转换和错误保真。"""
import argparse
import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import Mock, patch

from src.harness.policies.tools import READ_TOOLS
from src.mcp_server.tools import (
    analytics_tools, inventory_tools, kb_tools, operations_tools, order_tools, parts_tools,
    receipt_tools, requisition_tools, suppliers_tools, workflow_tools,
)
from .fixture import Registry

PAGE = dict(current=2, size=7)
DATES = dict(start_date="2026-01-30", end_date="2026-02-01")
# 用户参数与预期 ERP 字段按工具明确列出；空值不参与匹配。
CASES = {
    "part_query": (dict(id=401), "parts/get/401"),
    "part_search": (dict(q="轴承", tracking_mode="BATCH", brand="NX"), "parts/search"),
    "part_page": (dict(**PAGE, supplier_id=801, specification="2Z"), "parts/page"),
    "part_by_supplier": (dict(supplier_id=802), "parts/supplier/802"),
    "part_price_history": (dict(id=402), "parts/402/price-history"),
    "supplier_query": (dict(name="华北"), "suppliers/search"),
    "supplier_get": (dict(id=801), "suppliers/get/801"),
    "supplier_page": (dict(**PAGE, status=0, credit_rating="A"), "suppliers/page"),
    "supplier_scorecard": (dict(supplier_id=802, year=2025), "analytics/suppliers/802/scorecard"),
    "inventory_risk": ({}, "analytics/inventory-risk"),
    "inventory_warning": ({}, "inventory/warning"),
    "inventory_page": (dict(**PAGE, part_name="轴承", warehouse_location="西仓"), "inventory/page"),
    "inventory_check": ({}, "inventory/check"),
    "inventory_get": (dict(id=606), "inventory/get/606"),
    "spend_analysis": (dict(year=2025, group_by="supplier"), "analytics/spend"),
    "approval_sla": (dict(threshold_hours=12), "workflow/todo"),
    "price_trend": (dict(material_id=401, months=2), "parts/401/price-history"),
    "warehouse_list": ({}, "warehouses"),
    "warehouse_get": (dict(id=17), "warehouses/17"),
    "issue_page": (dict(**PAGE, keyword="领料"), "inventory/issues"),
    "issue_get": (dict(id=29), "inventory/issues/29"),
    "budget_list": (dict(year=2024), "budgets"),
    "contract_get": (dict(id=304), "contracts/get/304"),
    "contract_page": (dict(**PAGE, status="EXPIRED", keyword="设备"), "contracts/page"),
    "order_page": (dict(**PAGE, **DATES, order_number="PO-", status="REJECTED"), "orders/page"),
    "order_get": (dict(id=71), "orders/get/71"),
    "order_search_details": (dict(**DATES, part_name="油封"), "orders/search-details"),
    "order_statistics": (DATES, "orders/statistics"),
    "receipt_page": (dict(**PAGE, order_no="PO-18"), "receipts/page"),
    "receipt_get": (dict(id=317), "receipts/get/317"),
    "requisition_page": (dict(**PAGE, status="CONVERTED", keyword="检修"), "requisitions/page"),
    "requisition_get": (dict(id=81), "requisitions/get/81"),
    "workflow_todo": ({}, "workflow/todo"),
    "workflow_done": ({}, "workflow/done"),
    "workflow_timeline": (dict(business_type="REQUISITION", business_id=81), "workflow/timeline/REQUISITION/81"),
    "dashboard_summary": ({}, "dashboard/summary"),
    "alerts_summary": (dict(qualification_days=9, delivery_days=2, approval_hours=7), "alerts/summary"),
}
FIELDS = {"credit_rating": "creditRating", "tracking_mode": "trackingMode", "supplier_id": "supplierId",
          "group_by": "groupBy", "part_name": "partName", "warehouse_location": "warehouseLocation",
          "start_date": "startDate", "end_date": "endDate", "order_no": "orderNo", "order_number": "orderNumber",
          "qualification_days": "qualificationDays", "delivery_days": "deliveryDays", "approval_hours": "approvalHours"}


def query_params(name, args):
    excluded = {"id", "material_id", "months", "threshold_hours", "business_type", "business_id"}
    if name != "part_page":
        excluded.add("supplier_id")
    return {FIELDS.get(k, k): v for k, v in args.items() if k not in excluded}


class Reader:
    async def get(self, path, params=None):
        self.requests.append((path, {k:v for k,v in (params or {}).items() if v is not None}))
        return self.response


async def evaluate():
    registry, client, rows = Registry(), Reader(), []
    with ExitStack() as stack:
        for module, register in [
            (parts_tools, parts_tools.register_parts_tools), (order_tools, order_tools.register_order_tools),
            (suppliers_tools, suppliers_tools.register_supplier_tools), (inventory_tools, inventory_tools.register_inventory_tools),
            (analytics_tools, analytics_tools.register_analytics_tools), (operations_tools, operations_tools.register_operations_tools),
            (receipt_tools, receipt_tools.register_receipt_tools), (requisition_tools, requisition_tools.register_requisition_tools),
            (workflow_tools, workflow_tools.register_workflow_tools),
        ]:
            stack.enter_context(patch.object(module, "erp_client", client))
            register(registry)
        kb_tools.register_kb_tools(registry)
        tools = {t.name:t for t in registry.tools if t.name in READ_TOOLS}
        if not (set(tools) == READ_TOOLS == set(CASES) | {"kb_search", "kb_cite", "kb_get_document"}):
            raise ValueError("请同步只读清单和测试数据")
        for name, (args, path) in CASES.items():
            for code in (0, 403, 503):
                client.requests = []
                client.response = dict(code=code, data=[] if code == 0 else None,
                                       message={0:"ok",403:"无权限",503:"服务暂不可用"}[code])
                failed = []
                try:
                    response = json.loads(await tools[name].ainvoke(args))
                    if response.get("code") != code:
                        failed.append("错误码丢失")
                    if name not in ("approval_sla", "price_trend") and response.get("data") != client.response["data"]:
                        failed.append("数据失真")
                except Exception as exc:
                    failed.append(type(exc).__name__)
                if client.requests != [("/api/" + path, query_params(name, args))]:
                    failed.append("路径或参数错误")
                rows.append(dict(tool=name, scenario=f"上游{code}", failed=failed))

        # 有效数据与空集、服务错误分开，覆盖跨时区、临界时长和历史价格窗口。
        client.response = {"code": 0, "data": [
            {"id":1, "createdAt":"2026-06-01T08:00:00+08:00"},
            {"id":2, "createdAt":"2026-05-31T23:00:00+00:00"}]}
        with patch.object(analytics_tools, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
            sla = json.loads(await tools["approval_sla"].ainvoke({"threshold_hours":12}))["data"]
        rows.append(dict(tool="approval_sla", scenario="跨时区且恰好在阈值",
                         failed=[] if sla["overdue"] == 1 and sla["averageHours"] == 12.5 else ["SLA边界"]))
        client.response = {"code":0, "data":[{"unitPrice":12, "createdAt":"2026-05-19T12:00:00Z"},
                                             {"unitPrice":10, "createdAt":"2026-05-01T12:00:00Z"},
                                             {"unitPrice":90, "createdAt":"2023-03-01T12:00:00Z"}]}
        with patch.object(analytics_tools, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 6, 1, tzinfo=timezone.utc)
            trend = json.loads(await tools["price_trend"].ainvoke(CASES["price_trend"][0]))["data"]
        rows.append(dict(tool="price_trend",scenario="剔除窗口外历史价格",
                         failed=[] if trend["sampleCount"] == 2 and trend["changePercent"] == 20 else ["窗口外价格混入"]))

        auth = {"X-User-Id":"user-5", "X-Internal-Token":"fixture-only"}
        stack.enter_context(patch.object(kb_tools, "authenticated_headers", return_value=auth))
        with patch.object(kb_tools, "visible_documents", return_value=[{"id":4,"title":"验收"}]) as docs:
            for doc in (4, 9):
                result = json.loads(await tools["kb_cite"].ainvoke(dict(doc_id=doc, page=17)))
                correct = result.get("code") == 404 if doc == 9 else result["data"]["citation"] == "《验收》第17页"
                rows.append(dict(tool="kb_cite", scenario="不可见" if doc == 9 else "可见",
                                 failed=[] if correct and docs.call_args.args == ("user-5",) else ["引用或身份异常"]))
        with patch.object(kb_tools, "kb_search_sync", return_value={"data":{"results":[]}}) as search:
            await tools["kb_search"].ainvoke(dict(query="合同累计变更",top_k=3))
            rows.append(dict(tool="kb_search", scenario="用户和条数隔离",
                             failed=[] if search.call_args.args == ("合同累计变更","user-5",3) else ["用户或条数异常"]))
        response = Mock(status_code=403, text="不可访问")
        response.json.side_effect = ValueError()
        with patch.object(kb_tools.httpx, "get", return_value=response) as get:
            result = json.loads(await tools["kb_get_document"].ainvoke(dict(id=9)))
            ok = result["code"] == 403 and get.call_args.kwargs["headers"] == auth
            rows.append(dict(tool="kb_get_document", scenario="非JSON拒绝响应", failed=[] if ok else ["拒绝响应失真"]))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("x", encoding="utf8") as stream:
        data = asyncio.run(evaluate())
        for row in data:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(len(data), "checks", len({row["tool"] for row in data}), "read tools")
    for row in data:
        if row["failed"]:
            print(row)
    raise SystemExit(int(any(row["failed"] for row in data)))
