"""文本分块：按字符窗口 + overlap（完整版 RAG 基建）。"""

from __future__ import annotations  # 推迟注解

from typing import List  # 返回块列表

from core.config import settings  # 默认 chunk_size / overlap


def chunk_text(
    text: str,
    *,
    chunk_size: int | None = None,  # 可覆盖全局配置
    overlap: int | None = None,  # 可覆盖全局配置
) -> List[str]:
    """把长文本切成重叠块，便于检索与引用。"""
    content = (text or "").strip()  # 去首尾空白
    if not content:
        return []  # 空输入无块
    size = chunk_size or settings.rag_chunk_size  # 窗口大小
    ov = overlap if overlap is not None else settings.rag_chunk_overlap  # 重叠
    size = max(100, int(size))  # 下限保护
    ov = max(0, min(ov, size // 2))  # 重叠不超过半窗

    chunks: List[str] = []  # 输出
    start = 0  # 当前窗口起点
    n = len(content)  # 总长
    while start < n:
        end = min(n, start + size)  # 初步终点
        # 尽量在段落/句号边界切开，减少半句截断
        if end < n:
            window = content[start:end]  # 当前窗文本
            br = max(window.rfind("\n\n"), window.rfind("\n"), window.rfind("。"))
            if br > size * 0.4:  # 断点不能太靠前
                end = start + br + 1  # 调整终点到断点后
        piece = content[start:end].strip()  # 取块
        if piece:
            chunks.append(piece)  # 非空才收
        if end >= n:
            break  # 已到文末
        start = max(end - ov, start + 1)  # 下窗：回退 overlap，且至少前进 1
    return chunks
