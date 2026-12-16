"""采购工具能力清单。仅注册明确分类的远程工具。"""
READ_TOOLS = frozenset("""
part_query part_search part_by_supplier part_page
supplier_query supplier_page supplier_get supplier_scorecard
inventory_risk inventory_warning inventory_page inventory_check inventory_get
spend_analysis approval_sla price_trend warehouse_list warehouse_get
issue_page issue_get budget_list contract_get contract_page part_price_history
order_page order_get order_search_details order_statistics
kb_search kb_get_document kb_cite receipt_page receipt_get
requisition_page requisition_get workflow_todo workflow_done workflow_timeline
dashboard_summary alerts_summary
""".split())

WRITE_TOOLS = frozenset("""
order_create order_update order_submit order_close order_cancel
requisition_create requisition_submit requisition_cancel requisition_convert
supplier_create supplier_update_status part_create
""".split())

MCP_TOOLS = READ_TOOLS | WRITE_TOOLS
INTERRUPT_ON_TOOLS = dict.fromkeys(WRITE_TOOLS, True)


def blocks_review_replay(name: str) -> bool:
    # Delegated work can include writes invisible to the parent graph.
    return name in WRITE_TOOLS or name in {
        "execute", "install_skill", "task", "write_file", "edit_file",
        "remember", "download_sandbox_file", "generate_chart",
        "generate_document", "generate_table_report",
    }
