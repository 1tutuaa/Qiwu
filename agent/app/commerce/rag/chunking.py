"""先保留完整条款，再为超过编码窗口的正文选取有重叠的子块。"""
import re
import logging
from pathlib import Path

from tokenizers import Tokenizer

MAX_TOKENS = 512
MAX_CHARS = 512
OVERLAP_CHARS = 50


def token_counter(tokenizer_file: Path | None):
    if tokenizer_file and tokenizer_file.is_file():
        try:
            tokenizer = Tokenizer.from_file(str(tokenizer_file))
            # 单独计数，不能用推理时已经启用截断和补齐的 tokenizer。
            tokenizer.no_truncation()
            tokenizer.no_padding()
            return lambda text: len(tokenizer.encode(text).ids)
        except Exception as error:
            # 词表损坏也应保住 BM25 的正文；真正的编码器故障由向量索引记录。
            logging.getLogger(__name__).warning("无法加载切分词表，使用保守窗口：%s", type(error).__name__)
    # 未安装本地词表时，以 UTF-8 字节数预留保守窗口，切分不依赖远端服务可用。
    return lambda text: len(text.encode("utf-8")) + 2


def context_prefix(title, section):
    # 证据保留完整标题。异常长的标题只缩短嵌入前缀，确保每块都有空间容纳正文。
    labels = [label.encode("utf-8")[:144].decode("utf-8", errors="ignore") for label in (title, section)]
    return " ".join(label for label in labels if label)


def split_text(text, prefix, count_tokens):
    """按 512 字符/50 字符重叠切块，并按实际“标题 + 正文”校验 token 上限。"""
    start = 0
    while start < len(text):
        end = min(start + MAX_CHARS, len(text))
        if count_tokens(prefix + " " + text[start:end]) > MAX_TOKENS:
            lo, hi = start, end
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if count_tokens(prefix + " " + text[start:mid]) <= MAX_TOKENS:
                    lo = mid
                else:
                    hi = mid
            end = lo
        if end == start:
            raise ValueError("条款标题占满编码窗口，无法嵌入正文")
        if end < len(text):
            # 在后半窗优先找段落边界，再找句末；超长单句才按硬窗口拆开。
            tail_start = start + (end - start) // 2
            tail = text[tail_start:end]
            for pattern in (r"\n\s*\n", r"[。！？.!?；;]\s*|\n"):
                boundaries = list(re.finditer(pattern, tail))
                if boundaries:
                    cut = tail_start + boundaries[-1].end()
                    if count_tokens(prefix + " " + text[start:cut]) <= MAX_TOKENS:
                        end = cut
                    break
        piece = text[start:end]
        if piece.strip():
            yield piece
        if end == len(text):
            break
        start = end - min(OVERLAP_CHARS, (end - start) // 2)
