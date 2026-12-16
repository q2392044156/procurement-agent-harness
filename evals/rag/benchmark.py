"""独立评测语料和证据标注。文档编号只用于判分，不进入检索请求。"""
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

from scripts.seed.generate_kb_corpus import TOPICS
from scripts.seed.generate_industrial_corpus import DOCS

ROOT = Path(__file__).parent
DOCUMENTS = TOPICS + DOCS
# 多页材料中保留同型号、不同版本的冲突字段，避免只靠标题判分。
APPENDIX = {
    31: ("北厂备件框架协议（2025）", [
        "北厂 2025 年度附录。6205 轴承紧急补货每箱 48 套，蓝标。结算代码 NL25。",
        "北厂 2025 年度附录。电机周转箱按月返还，逾期按每箱 16 元结算。",
        "北厂 2025 年度附录。返修运单保留 18 个月，单独交档案室。",
    ]),
    32: ("北厂备件框架协议（2026）", [
        "北厂 2026 年度附录。6205 轴承紧急补货每箱 36 套，黄标。结算代码 NL26。",
        "北厂 2026 年度附录。电机周转箱按季返还，逾期按每箱 22 元结算。",
        "北厂 2026 年度附录。返修运单保留 30 个月，单独交档案室。",
    ]),
    33: ("南厂备件框架协议（2026）", [
        "南厂 2026 年度附录。6205 轴承紧急补货每箱 48 套，白标。结算代码 SL26。",
        "南厂 2026 年度附录。电机周转箱按月返还，逾期按每箱 22 元结算。",
        "南厂 2026 年度附录。返修运单保留 24 个月，单独交档案室。",
    ]),
}


@dataclass(frozen=True)
class Case:
    group: str
    question: str
    evidence: tuple[tuple[int, str], ...] = ()
    # None 为全量权限，空集合表示用户无文档权限。
    visible: tuple[int, ...] | None = None


def cases():
    for i, topic in enumerate(TOPICS, 1):
        for question, keyword in topic["questions"]:
            yield Case("原单文档", question, ((i, keyword),))
    manifest = Path(__file__).parents[2] / "samples/kb_corpus/manifest.json"
    for question in json.loads(manifest.read_text(encoding="utf8"))["unrelated"]:
        yield Case("原域外", question)
    for name in ("challenge.tsv", "extended.tsv"):
        for line in (ROOT / name).read_text(encoding="utf8").splitlines():
            if not line or line.startswith("#"):
                continue
            group, q, *refs = line.split("\t")
            evidence = tuple((int(k), v) for k, v in (ref.split(":", 1) for ref in refs))
            if not evidence and group not in {"近域无据", "干扰"}:
                raise ValueError(f"缺证据标注 {q}")
            yield Case(group, q, evidence)
    yield Case("多页对照", "北厂2026年6205紧急补货包装数量和返修运单保管期限？", ((32, "36 套"), (32, "30 个月")))
    yield Case("多页对照", "北厂备件框架协议从2025改到2026，电机周转箱返还周期和逾期费怎么变？",
               ((31, "按月返还"), (31, "16 元"), (32, "按季返还"), (32, "22 元")))
    yield Case("多页对照", "2026年度南北两厂的轴承结算代码和返修运单保留月数分别是什么？",
               ((32, "NL26"), (33, "SL26"), (32, "30 个月"), (33, "24 个月")))
    yield Case("多页对照", "比较南厂2026与北厂2025的6205箱标颜色和周转箱逾期费。",
               ((33, "白标"), (31, "蓝标"), (33, "22 元"), (31, "16 元")))
    for q, evidence in [
        ("北厂 2026 年度附录里，6205 轴承紧急补货的结算代码是什么？", (32, "NL26")),
        ("南厂 2026 年电机周转箱按什么周期返还？", (33, "按月返还")),
        ("北厂 2025 年的返修运单，档案室应保留多久？", (31, "18 个月")),
        ("供应商退出后因商业贿赂被列入黑名单，明确的禁入年数？", (14, "3年内")),
        ("仓库全面盘点时盘点差异率超过多少才要求分析报告？", (12, "超过1%")),
        ("采购人员曾在投标单位任职要不要回避？", (18, "曾任职")),
    ]:
        yield Case("权限正例", q, (evidence,), (evidence[0],))
        yield Case("权限排除", q, visible=tuple(k for k in range(1, 34) if k != evidence[0]))
        yield Case("空权限", q, visible=())


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate(data, chunks):
    seen = set()
    for case in data:
        key = (case.question, case.visible)
        if key in seen:
            raise ValueError(f"重复用例 {case.question}")
        seen.add(key)
        for doc, anchor in case.evidence:
            if not anchor or not any(c["doc_id"] == doc and anchor in c["text"] for c in chunks):
                raise ValueError(f"证据不存在 {doc}: {anchor}")
            if case.visible is not None and doc not in case.visible:
                raise ValueError(f"证据不可见 {doc}")
    return fingerprint([asdict(c) for c in data])


def grade(case, rows):
    # 多证据题用最后一个必要证据的首次出现位置作完成排名。
    ranks = [next((i for i, r in enumerate(rows, 1) if r["docId"] == doc and anchor in r["text"]), None)
             for doc, anchor in case.evidence]
    leaked = sorted({r["docId"] for r in rows if case.visible is not None and r["docId"] not in case.visible})
    return {"hits": [[r["docId"], r["page"]] for r in rows],
            "ranks": ranks, "leaked": leaked,
            "complete": bool(ranks) and all(ranks) and not leaked,
            "empty": not rows}
