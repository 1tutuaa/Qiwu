"""下载一次本机检索编码器；固定 revision 与权重指纹。应用启动不自动下载模型。"""
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
import httpx
from app.commerce.config import Config

REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
BASE = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{REVISION}/"
FILES = {
    "onnx/model_quantized.onnx": ("sha256", "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"),
    "tokenizer.json": ("git_blob", "cdb3043fc938fc918c06e66cf704c2ba58f88747"),
}


def verified(data, kind, expected):
    if kind == "git_blob":
        return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() == expected
    return hashlib.sha256(data).hexdigest() == expected


def install():
    config = Config.load()
    directory = config.local_embedding_dir or config.data_dir / "models" / "bge-small-zh-v1.5"
    directory.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=90) as client:
        for name, (kind, digest) in FILES.items():
            target = directory / Path(name).name
            if target.exists() and verified(target.read_bytes(), kind, digest):
                continue
            response = client.get(BASE + name)
            response.raise_for_status()
            if not verified(response.content, kind, digest):
                raise ValueError(f"模型文件校验失败：{name}")
            with NamedTemporaryFile(dir=directory, delete=False) as handle:
                handle.write(response.content)
            Path(handle.name).replace(target)
    print("Verified local BGE encoder", REVISION)


if __name__ == "__main__":
    install()
