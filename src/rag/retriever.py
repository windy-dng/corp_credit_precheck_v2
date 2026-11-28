"""材料检索：分块 → BM25（jieba 分词）+ 向量检索 → RRF 融合。

向量侧两种后端（config.RAG_EMBED）：
- "bge"（默认）：BAAI/bge-small-zh-v1.5 稠密向量（sentence-transformers，CPU 可跑，512 维，余弦相似度）。
  模型不可用（未安装/离线且无缓存）时自动退回 tfidf，并在 index.vector_backend 上标明，不静默。
- "tfidf"：字符 bigram TF-IDF 稀疏向量（纯 Python，零外部模型依赖，离线可复现）。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

import jieba
from rank_bm25 import BM25Okapi

from src.config import RAG_EMBED, RAG_EMBED_MODEL, RAG_RRF_K

jieba.setLogLevel(60)
DOMAIN_WORDS = ["对外担保", "受限资产", "重大诉讼", "前五大客户", "营业收入", "净利润", "利润总额", "资产总计",
                "负债合计", "所有者权益合计", "经营活动产生的现金流量净额", "借款用途", "还款来源", "担保方式",
                "保证人", "被担保人", "担保金额", "营业期限", "法定代表人", "统一社会信用代码", "审计意见",
                "研发费用", "关联交易", "存货跌价", "政府补助", "税收优惠", "前期差错更正", "授权日期", "注册资本",
                "资产负债率", "经营范围", "股东会决议", "征信"]
for w in DOMAIN_WORDS:
    jieba.add_word(w, freq=200000)

STOP = set("的 了 是 在 和 与 及 或 吗 呢 吧 啊 多少 什么 哪些 哪个 如何 怎么 怎样 是否 有没有 有 无 请问 一下 公司 该 这家 企业 年 年度 情况 "
           "哪家 哪天 时候 什么时候 何时 到 哪天 截至 目前 现在 有哪些 主要 具体 分别 多久 怎么样 "
           "为 为何 给 我 告诉 金额 多 大 几 谁 是谁 哪里 哪 一 个 万元 元 % ， 。 ？ ? 、 （ ） ( ) ： :".split())
BANNER_RX = re.compile(r"【样例材料 sample.*?】")
# 表头碎片（「销售量比」「上年增减」「（%）」「单位：元」）不是小节标题，不能据此切块
TABLE_FRAG_RX = re.compile(r"量比|增减|^[（(]%[）)]$|单位|币种|^项目$|上年|本期|上期|期初|期末")
# 表头行：含 ≥2 个列名且没有金额；记下来作为后续数据块的上下文（表头和数据行常被切进不同块）
TABLE_HDR_RX = re.compile(r"生产量|销售量|库存量|期初余额|期末余额|本期合计|存款限额|存款利率|发生额|占年度|营业收入|营业成本|"
                          r"毛利率|采购额|销售额|本期发生额|上期发生额")
AMOUNT_IN_LINE_RX = re.compile(r"\d[\d,]*\.\d+|\d{1,3}(,\d{3})+")


def tokenize(text: str) -> list[str]:
    toks = []
    for t in jieba.lcut_for_search(text.lower()):
        t = t.strip()
        if not t or t in STOP or re.fullmatch(r"[\W_]+", t):
            continue
        toks.append(t)
    return toks


def bigrams(text: str) -> list[str]:
    s = re.sub(r"\s+", "", text.lower())
    return [s[i:i + 2] for i in range(len(s) - 1)]


@dataclass
class Chunk:
    chunk_id: str
    material_id: int
    filename: str
    doc_type: str
    page: int
    text: str
    year: int | None = None   # 财报所属年度（用于年份偏好/过滤）


def chunk_pages(material_id: int, filename: str, doc_type: str, pages: list[tuple[int, str]],
                max_chars: int = 220, year: int | None = None) -> list[Chunk]:
    """按页、按行聚合分块；表格行附带表名/首行标题，避免孤立数字失去语境。"""
    chunks: list[Chunk] = []
    title = filename.rsplit(".", 1)[0]
    for page_no, text in pages:
        text = BANNER_RX.sub("", text)
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        if not lines:
            continue
        section = lines[0]
        buf: list[str] = []
        idx = 0
        table_hdr = ""

        def flush():
            nonlocal buf, idx
            if buf:
                body = "\n".join(buf)
                ctx = f"｜表头：{table_hdr}" if table_hdr and table_hdr not in body else ""
                chunks.append(Chunk(f"m{material_id}-p{page_no}-c{idx}", material_id, filename, doc_type, page_no,
                                    f"[{title}｜{section}{ctx}]\n{body}", year))
                idx += 1
                buf = []

        for line in lines:
            is_title = (len(line) <= 14 and not line.startswith("|") and "：" not in line and ":" not in line
                        and not re.match(r"^\d+\.", line) and not re.search(r"\d", line)
                        and not TABLE_FRAG_RX.search(line))
            if is_title and not len(TABLE_HDR_RX.findall(line)) >= 2:
                table_hdr = ""
            if is_title and buf:
                # 短标题行（如「利润表」「现金流量表（摘要）」）切换小节
                flush()
                section = line
            elif is_title:
                section = line
            if sum(len(x) for x in buf) + len(line) > max_chars:
                flush()
            buf.append(line)
            if len(TABLE_HDR_RX.findall(line)) >= 2 and not AMOUNT_IN_LINE_RX.search(line):
                table_hdr = re.sub(r"\s+", " ", line)[:80]
        flush()
    return chunks


_EMBEDDER = None
BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


def get_embedder():
    """惰性加载 BGE；失败返回 None（调用方退回 tfidf）。"""
    global _EMBEDDER
    if _EMBEDDER is None:
        try:
            from sentence_transformers import SentenceTransformer
            try:   # 先只用本地缓存（离线可用、启动不联网）；没有缓存再走 HF_ENDPOINT 下载
                _EMBEDDER = SentenceTransformer(RAG_EMBED_MODEL, device="cpu", local_files_only=True)
            except Exception:  # noqa: BLE001
                _EMBEDDER = SentenceTransformer(RAG_EMBED_MODEL, device="cpu")
        except Exception as e:  # noqa: BLE001 — 任何加载失败都退回 tfidf
            print(f"[retriever] BGE 不可用，退回 tfidf：{type(e).__name__}: {e}")
            _EMBEDDER = False
    return _EMBEDDER or None


class HybridIndex:
    def __init__(self, chunks: list[Chunk], backend: str | None = None):
        self.chunks = chunks
        backend = backend or RAG_EMBED
        self.dense = None
        if backend == "bge" and chunks:
            emb = get_embedder()
            if emb is not None:
                import numpy as np
                self._np = np
                self.dense = np.asarray(emb.encode([c.text for c in chunks], normalize_embeddings=True,
                                                   batch_size=32, show_progress_bar=False))
        self.vector_backend = "bge" if self.dense is not None else "tfidf"
        self.tok = [tokenize(c.text) for c in chunks]
        self.bm25 = BM25Okapi([t or ["_"] for t in self.tok]) if chunks else None
        # TF-IDF over char bigrams
        self.df: Counter = Counter()
        bg = [Counter(bigrams(c.text)) for c in chunks]
        for b in bg:
            self.df.update(b.keys())
        n = max(len(chunks), 1)
        self.idf = {t: math.log((n + 1) / (df + 1)) + 1 for t, df in self.df.items()}
        self.vecs = [self._norm({t: tf * self.idf[t] for t, tf in b.items()}) for b in bg]

    @staticmethod
    def _norm(v: dict) -> dict:
        s = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {k: x / s for k, x in v.items()}

    def bm25_search(self, query: str, k: int) -> list[tuple[int, float]]:
        if not self.bm25:
            return []
        scores = self.bm25.get_scores(tokenize(query) or ["_"])
        order = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
        return [(i, float(scores[i])) for i in order]

    def vector_search(self, query: str, k: int) -> list[tuple[int, float]]:
        if self.dense is not None:
            qe = get_embedder().encode([BGE_QUERY_PREFIX + query], normalize_embeddings=True,
                                       show_progress_bar=False)[0]
            sims = self.dense @ qe
            order = self._np.argsort(-sims)[:k]
            return [(int(i), float(sims[i])) for i in order]
        qv = self._norm({t: tf * self.idf.get(t, 0.0) for t, tf in Counter(bigrams(query)).items()})
        sims = [sum(qv.get(t, 0.0) * w for t, w in v.items()) for v in self.vecs]
        order = sorted(range(len(sims)), key=lambda i: -sims[i])[:k]
        return [(i, float(sims[i])) for i in order]

    def search(self, query: str, k: int = 4, mode: str = "hybrid", pool: int = 20):
        """返回 [(chunk_idx, fused_score, bm25_score, vec_score)]"""
        b = self.bm25_search(query, pool)
        v = self.vector_search(query, pool)
        bmap, vmap = dict(b), dict(v)
        if mode == "bm25":
            ranked = [i for i, _ in b]
        elif mode == "vector":
            ranked = [i for i, _ in v]
        else:
            fused: dict[int, float] = {}
            for lst in (b, v):
                for rank, (i, _) in enumerate(lst):
                    fused[i] = fused.get(i, 0.0) + 1.0 / (RAG_RRF_K + rank + 1)
            ranked = sorted(fused, key=lambda i: -fused[i])
            # 两路各自的第 1 名必进 top-k：BGE 与 BM25 排序分歧大时，RRF 会把 BM25 遥遥领先的块挤出前 k
            must = list(dict.fromkeys(x[0][0] for x in (b, v) if x))
            top = must + [i for i in ranked if i not in must][:max(k - len(must), 0)]
            ranked = sorted(top, key=lambda i: -fused[i])
        out = []
        for i in ranked[:k]:
            out.append((i, 0.0, bmap.get(i, 0.0), vmap.get(i, 0.0)))
        return out
