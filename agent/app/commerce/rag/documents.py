"""读取 Markdown 元数据并按完整条款切分，定义可追溯证据结构。"""
import re
from dataclasses import dataclass
from pathlib import Path
import yaml
from .chunking import context_prefix, split_text, token_counter

@dataclass
class Passage:
    product_id: str  # 复用已有 BM25 排序器的稳定 ID 协议。
    title: str
    section: str
    text: str
    category: str
    versions: list[str]
    source: str
    clause_id: str

    def searchable_text(self):
        return f"{context_prefix(self.title, self.section)} {self.text}"

    def index_payload(self):
        return {"passage_id": self.product_id, "category": self.category, "versions": self.versions}

    def evidence(self):
        return {
            "id": self.product_id,
            "clause_id": self.clause_id,
            "title": self.title,
            "section": self.section,
            "content": self.text,
            "versions": self.versions,
            "source": self.source,
        }

def _sections(body):
    """只有代码围栏以外的二级标题才分节。第一个标题前的正文单独保留。"""
    heading, lines, fence = "", [], ""
    for line in body.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        match = None if fence else re.match(r"^ {0,3}##[ \t]+(.+?)\s*$", line)
        if match:
            yield heading, "\n".join(lines).strip()
            heading, lines = match[1], []
        else:
            lines.append(line)
    yield heading, "\n".join(lines).strip()


def load_passages(directory: Path, tokenizer_file: Path | None = None):
    if not directory.is_dir():
        raise ValueError(f"知识目录不存在，不能作为空目录同步：{directory}")
    passages = []
    count_tokens = token_counter(tokenizer_file)
    for path in sorted(directory.glob("*.md")):
        raw = path.read_text(encoding="utf-8-sig")
        meta = {"title": path.stem, "category": "ALL", "versions": ["shop-v1"]}
        body = raw
        if raw.startswith("---\n"):
            front = re.match(r"\A---\n(.*?)^---[ \t]*(?:\n|$)", raw, re.M | re.S)
            if not front:
                raise ValueError(f"{path.name} 的 YAML 文件头未闭合")
            meta.update(yaml.safe_load(front[1]) or {})
            body = raw[front.end():]
        # 可用 {#cancel} 显式固定编号，改标题时引用仍有效。普通标题直接作键，
        # 无论在其前面插入多少其他条款，已有编号都不变。保留 ~ 作为子块分隔符。
        seen = set()
        for header, content in _sections(body):
            if not content:
                continue
            anchor = re.search(r"\s+\{#([\w.-]+)\}$", header)
            section = header[:anchor.start()].rstrip() if anchor else header
            key = anchor[1] if anchor else (section.replace("~", "%7E").replace(":", "%3A") or "@intro")
            if key in seen:
                raise ValueError(f"{path.name} 有重复条款 {key}，请在标题后添加不同的 {{#编号}}")
            seen.add(key)
            clause = f"{path.stem}:{key}"
            prefix = context_prefix(meta["title"], section)
            for part, text in enumerate(split_text(content, prefix, count_tokens), 1):
                point = clause if part == 1 else f"{clause}~{part}"
                passages.append(Passage(point, meta["title"], section, text, meta["category"],
                                        meta["versions"], path.name, clause))
    return passages
