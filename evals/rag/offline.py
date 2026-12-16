"""本地 BGE-M3 + 内存 Qdrant 基准。运行时不访问线上 ERP、模型 API 或已有索引。"""
import argparse
from collections import Counter
from dataclasses import asdict
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from .benchmark import APPENDIX, DOCUMENTS, cases, fingerprint, grade, validate


def corpus(by_section=False):
    from scripts.seed import generate_industrial_corpus as industrial
    from scripts.seed.generate_kb_corpus import TOPICS, build_document
    from src.kb.chunker import chunk_pages
    from src.kb.parser import parse_document

    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(industrial, "OUT", root):
            industrial.build()
        for i, doc in enumerate(DOCUMENTS, 1):
            path = root / doc.get("file", f"policy-{i}.docx")
            if i <= len(TOPICS):
                build_document(doc, path)
            if by_section:
                # 模拟长手册中分散在不同页的规则。页号是章节序号，不能当作 DOCX 物理页码。
                pages = [(p, f"{doc['title']}\n{heading}\n{text}")
                         for p, (heading, text) in enumerate(doc["sections"], 1)]
            else:
                pages = parse_document(path)
            for chunk in chunk_pages(pages):
                yield dict(chunk, doc_id=i, title=doc["title"])
        for i, (title, pages) in APPENDIX.items():
            for chunk in chunk_pages(list(enumerate(pages, 1))):
                yield dict(chunk, doc_id=i, title=title)


def evaluate(data, chunks):
    from src.kb import bm25, retriever, store, embedder
    # 强制离线，在首次导入模型库前定位本地缓存。
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    from qdrant_client import QdrantClient, models
    import torch

    torch.set_num_threads(min(torch.get_num_threads(), 6))
    texts = [c["text"] for c in chunks]
    stats = bm25.build_stats(texts)
    docs = {c["doc_id"]: {"id": c["doc_id"], "title": c["title"]} for c in chunks}
    questions = list(dict.fromkeys(retriever._rewrite(c.question) for c in data))
    vectors = embedder.embed_texts(texts)
    queries = dict(zip(questions, embedder.embed_texts(questions), strict=True))
    points = []
    for i, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
        keys, weights = bm25.doc_sparse(chunk["text"], stats)
        points.append(models.PointStruct(id=i, payload=chunk, vector={
            store.DENSE: vector, store.SPARSE: models.SparseVector(indices=keys, values=weights)}))
    db = QdrantClient(":memory:")
    candidates = []

    def observe(*args):
        hits = store.search_hybrid(*args)
        candidates.extend(dict(docId=h.payload["doc_id"], page=h.payload["page"],
                               text=h.payload["text"]) for h in hits)
        return hits

    try:
        with (patch.object(store, "_client", db),
              patch.object(retriever, "search_hybrid", observe),
              patch.object(retriever, "load_stats", return_value=stats),
              patch.object(retriever, "embed_query", queries.__getitem__),
              patch.object(retriever, "rerank", return_value=None),
              patch.object(retriever, "visible_documents") as visibility):
            store.ensure_collection(len(vectors[0]))
            store.upsert_chunks(points)
            for i, case in enumerate(data, 1):
                candidates.clear()
                visibility.return_value = [docs[k] for k in (docs if case.visible is None else case.visible)]
                rows = retriever.search(case.question, "offline", 5)["data"]["results"]
                raw = grade(case, candidates)
                yield {"id": i, **asdict(case), **grade(case, rows),
                       "rrf_ranks": raw["ranks"], "rrf_leaked": raw["leaked"],
                       "rrf_top5": grade(case, candidates[:5])["complete"], "rrf_top24": raw["complete"]}
    finally:
        db.close()


def report(rows, meta):
    lines = ["# 采购知识库离线检索评测", "",
             f"共 {len(rows)} 条，{len({r['question'] for r in rows})} 个不同问题。"
             f"语料 {meta['documents']} 份，{meta['chunks']} 个切片。权限组共用问题，分别改变可见范围。",
             "", "采用本地向量模型、BM25、内存 Qdrant RRF 和生产词法降级分支。没有调用大模型精排或生成答案。",
             "命中要求指定文档的证据片段实际出现。跨文档和多页题必须找齐全部证据。这里只验证召回，无法判定最终回答或推理是否正确。",
             "", "| 有依据问题 | 样本 | 首条证据齐全 | 前五证据齐全 | 部分命中 | 完全漏召 |",
             "|---|---:|---:|---:|---:|---:|"]
    positives = [r for r in rows if r["evidence"]]
    for group in [*dict.fromkeys(r["group"] for r in positives), "合计"]:
        batch = [r for r in positives if group in ("合计", r["group"])]
        full = sum(r["complete"] for r in batch)
        first = sum(all(k == 1 for k in r["ranks"]) for r in batch)
        missing = sum(not any(r["ranks"]) for r in batch)
        lines.append(f"| {group} | {len(batch)} | {first} | {full} | {len(batch)-full-missing} | {missing} |")
    if positives and "rrf_ranks" in positives[0]:
        lines += ["", "## 同一请求的过滤前后对照", "",
                  "| 范围 | 题数 | RRF 前24齐全 | RRF 前5齐全 | 词法降级后前5齐全 |",
                  "|---|---:|---:|---:|---:|"]
        for name, batch in [("全部有依据", positives),
                            ("跨文档或多页", [r for r in positives if r["group"] in ("跨制度","跨领域","多页对照")]),
                            ("制度改写", [r for r in positives if r["group"] in ("改述","边界","场景")])]:
            lines.append(f"| {name} | {len(batch)} | {sum(r['rrf_top24'] for r in batch)} | "
                         f"{sum(r['rrf_top5'] for r in batch)} | {sum(r['complete'] for r in batch)} |")
        lines += ["", "RRF 原始候选未设拒答门槛，和词法降级的命中差异不能直接视为移除过滤的收益。",
                  f"候选阶段出现不可见文档 {sum(bool(r['rrf_leaked']) for r in rows)} 题。"]
    lines += ["", "## 无依据或无权限问题", "",
              "以下只统计返回空集的次数。召回相似条款不等于模型已误答，权限排除后仍可能有其他可见文档与问题相关。", ""]
    negatives = [r for r in rows if not r["evidence"]]
    for group, total in Counter(r["group"] for r in negatives).items():
        lines.append(f"- {group}返回空集 {sum(r['empty'] for r in negatives if r['group']==group)}/{total}")
    controlled = [r for r in rows if r["visible"] is not None]
    lines += [f"- 指定可见范围后返回越权文档的题数 {sum(bool(r['leaked']) for r in controlled)}/{len(controlled)}",
              "", "## 需复核的样本", "", "按原顺序保留全部未找齐证据、无依据但有召回或出现越权的样本。命中格式为 [文档编号, 页码]。", ""]
    for r in rows:
        if r["leaked"] or not (r["complete"] if r["evidence"] else r["empty"]):
            lines.append(f"- {r['id']} {r['group']} {r['question']} 检索 {r['hits']}，证据排名 {r['ranks']}")
    if meta.get("layout") == "sections":
        lines.insert(2, "本组将正文按章节构造独立页面，每页带文档标题，页码代表章节序号。使用同一题集，不增加独立样本数。\n")
    return "\n".join(lines) + "\n"


def main(out, by_section=False):
    from src.kb import config
    data, chunks = list(cases()), list(corpus(by_section))
    meta = {"dataset_sha256": validate(data, chunks), "corpus_sha256": fingerprint(chunks),
            "documents": len({c["doc_id"] for c in chunks}), "chunks": len(chunks),
            "model": config.EMBEDDING_MODEL, "threshold": config.MIN_SCORE, "rerank": "lexical_fallback",
            "expanded": config.QUERY_EXPANSION, "planned": len(data),
            "layout": "sections" if by_section else "docx",
            "titles": {c["doc_id"]: c["title"] for c in chunks}}
    out.mkdir(exist_ok=False, parents=True)
    (out / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf8")
    rows = []
    with (out / "results.jsonl").open("x", encoding="utf8") as f:
        for row in evaluate(data, chunks):
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            rows.append(row)
    summary = report(rows, meta)
    (out / "REPORT.md").write_text(summary, encoding="utf8")
    print(summary.split("## 需复核")[0])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--by-section", action="store_true")
    args = parser.parse_args()
    main(args.out, args.by_section)
