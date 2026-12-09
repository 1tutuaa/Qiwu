"""BGE 中文检索编码器。目录正文与查询使用同一模型，查询加检索指令，CLS 输出做 L2 归一化。"""
import asyncio
from functools import lru_cache
from pathlib import Path

import numpy as np


class LocalEncoder:
    def __init__(self, directory):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("[PAD]"), pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(directory / "model_quantized.onnx"), options,
                                            providers=["CPUExecutionProvider"])

    def _encode(self, texts):
        batch = self.tokenizer.encode_batch(texts)
        fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        inputs = {item.name: np.asarray([getattr(row, fields[item.name]) for row in batch], dtype=np.int64)
                  for item in self.session.get_inputs()}
        hidden = self.session.run(None, inputs)[0]
        pooled = hidden[:, 0, :]
        return (pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)).tolist()

    async def encode(self, texts, *, query=False):
        if query:
            texts = ["为这个句子生成表示以用于检索相关文章：" + text for text in texts]
        return await asyncio.to_thread(self._encode, texts)


@lru_cache(maxsize=1)
def load_encoder(directory: Path, model_key: str):
    # 两个集合共享编码器；文件被替换时 model_key 会变化，避免缓存返回旧模型。
    return LocalEncoder(directory)
