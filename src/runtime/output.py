"""Publish only the final root answer with evidence from this turn."""
import json
from src.kb.grounding import enforce
from src.runtime.events import visible_text_content


def search_results(content):
    blocks = content if isinstance(content, list) else [content]
    for block in blocks:
        if isinstance(block, dict) and "text" in block:
            block = block["text"]
        try:
            payload = json.loads(block) if isinstance(block, str) else block
            if isinstance(payload, dict) and payload.get("code", 0) == 0:
                for row in (payload.get("data") or {}).get("results", []):
                    if isinstance(row, dict) and row.get("title") and row.get("page"):
                        yield f"《{row['title']}》第{row['page']}页"
        except (ValueError, TypeError, AttributeError):
            continue


def final_answer(state):
    review = state.get("review_result") or {}
    if review.get("verdict") not in (None, "satisfied"):
        return "本轮答复未通过评审。已执行的业务操作可能已生效，请先核对业务记录。"
    messages = state.get("messages", [])
    # 答复和可引用的页码都从本轮提取，避免用旧检索结果给新答复作证。
    start = state.get("_review_start", 0)
    turn = messages[start:]
    answer = next((visible_text_content(m) for m in reversed(turn)
                   if visible_text_content(m) and not getattr(m, "tool_calls", [])), "")
    searches = [m for m in turn if getattr(m, "type", "") == "tool" and m.name == "kb_search"]
    if searches:
        citations = [c for m in searches for c in search_results(m.content)]
        return enforce(answer, citations, empty=not citations)
    return answer
