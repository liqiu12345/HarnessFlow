"""可配置 Embedding：默认 local-hash（无外部 API 也能跑完整 RAG）。"""

from __future__ import annotations  # 推迟注解

import hashlib  # 确定性哈希
import math  # 向量归一化
import struct  # 字节→整数
from typing import List  # 向量类型

from core.config import settings  # rag_embedding_model

DIM = 64  # 本地哈希向量维度（够用且轻量）


def _hash_embed(text: str, dim: int = DIM) -> List[float]:
    """把文本变成固定维单位向量（可复现，便于测试）。"""
    vec = [0.0] * dim  # 零向量起步
    tokens = (text or "").lower().split()  # 粗分词
    if not tokens:
        tokens = ["_empty_"]  # 空文本也要有方向
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()  # 32 字节摘要
        for i in range(0, min(len(digest), dim * 4), 4):
            idx = struct.unpack_from(">I", digest, i)[0] % dim  # 映射到维度
            sign = 1.0 if digest[i] % 2 == 0 else -1.0  # 随机符号
            vec[idx] += sign  # 累加
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0  # L2 范数
    return [v / norm for v in vec]  # 单位化


def embed_texts(texts: List[str], model: str | None = None) -> List[List[float]]:
    """批量 embedding；未知模型名一律降级 local-hash。"""
    model_name = (model or settings.rag_embedding_model or "local-hash").lower()
    if model_name in ("local-hash", "hash", "local"):
        return [_hash_embed(t) for t in texts]
    # 未接真实模型时的安全降级
    return [_hash_embed(t) for t in texts]


def embed_query(text: str, model: str | None = None) -> List[float]:
    """单条查询向量。"""
    return embed_texts([text], model=model)[0]


def cosine(a: List[float], b: List[float]) -> float:
    """余弦相似度（维度取较短一侧）。"""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    return sum(a[i] * b[i] for i in range(n))
