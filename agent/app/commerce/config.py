"""配置边界：模型配置、Java 地址、商城会话数据与知识库目录。"""

from dataclasses import dataclass, field
from pathlib import Path
import os
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Config:
    java_url: str = "http://127.0.0.1:8090"
    model: str = ""
    key: str = field(default="", repr=False)
    base_url: str = "https://api.openai.com/v1"
    bailian_key: str = field(default="", repr=False)
    bailian_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    bailian_model: str = "deepseek-v4.1-flash-1017"
    embedding_model: str = ""
    embedding_key: str = field(default="", repr=False)
    embedding_url: str = "https://api.openai.com/v1"
    data_dir: Path = ROOT / "data" / "commerce"
    knowledge_dir: Path = ROOT / "knowledge" / "commerce"
    queue_timeout: float = 10.0
    queue_limit: int = 12
    # Redis URL 可包含密码，用 repr=False 防止打印配置时泄露。
    redis_url: str = field(default="redis://127.0.0.1:6380/0", repr=False)
    redis_timeout: float = 0.5
    chat_rate_limit_enabled: bool = False
    chat_rate_window_seconds: int = 60
    chat_rate_limit: int = 10
    token_budget: int = 200_000
    input_token_limit: int = 45000
    product_catalog: Path = ROOT / "knowledge" / "catalog" / "products.json"
    local_embedding_dir: Path | None = None
    # 相对于 BM25=1 的向量 RRF 权重；通过开发题选择，验证题不参与调参。
    # natural-v1 的 10 道开发题预先选定；BM25 权重固定为 1。
    product_vector_weight: float = 1.5
    # Config() 留空便于隔离测试；正式启动 Config.load() 默认连接独立服务。
    qdrant_url: str = ""
    qdrant_api_key: str = field(default="", repr=False)
    # 同一服务上的生产、开发、评测必须用不同前缀，避免同步各自目录时互相删点。
    qdrant_prefix: str = "shop"
    reranker_url: str = ""
    reranker_model: str = ""
    reranker_key: str = field(default="", repr=False)
    reranker_protocol: str = "flat"
    # 填入密钥后启用外部搜索；密钥不参与 repr，也不进入模型上下文。
    tavily_api_key: str = field(default="", repr=False)
    tavily_mcp_url: str = "https://mcp.tavily.com/mcp/"
    tavily_timeout: float = 15.0

    langfuse_public_key: str = field(default="", repr=False)
    langfuse_secret_key: str = field(default="", repr=False)
    langfuse_base_url: str = ""
    langfuse_environment: str = "development"
    langfuse_release: str = "working-tree"

    @property
    def langfuse_configured(self):
        return bool(self.langfuse_public_key and self.langfuse_secret_key and self.langfuse_base_url)

    @property
    def chat_configured(self):
        return bool((self.bailian_key and self.bailian_model) or (self.key and self.model))

    @classmethod
    def load(cls):
        values = {**dotenv_values(ROOT / ".env"), **os.environ}

        def value(name, default=""):
            return values.get(name) or default

        rate_enabled = value("SHOP_CHAT_RATE_LIMIT_ENABLED", "false").strip().lower()
        if rate_enabled not in {"true", "false"}:
            raise ValueError("SHOP_CHAT_RATE_LIMIT_ENABLED 只能填写 true 或 false")

        return cls(
            redis_url=value("SHOP_REDIS_URL", cls.redis_url),
            redis_timeout=float(value("SHOP_REDIS_TIMEOUT", str(cls.redis_timeout))),
            chat_rate_limit_enabled=rate_enabled == "true",
            chat_rate_window_seconds=int(value("SHOP_CHAT_RATE_WINDOW_SECONDS", "60")),
            chat_rate_limit=int(value("SHOP_CHAT_RATE_LIMIT", "10")),
            tavily_api_key=value("TAVILY_API_KEY"),
            tavily_mcp_url=value("TAVILY_MCP_URL", cls.tavily_mcp_url),
            tavily_timeout=float(value("TAVILY_TIMEOUT", str(cls.tavily_timeout))),
            langfuse_public_key=value("LANGFUSE_PUBLIC_KEY"),
            langfuse_secret_key=value("LANGFUSE_SECRET_KEY"),
            langfuse_base_url=value("LANGFUSE_BASE_URL"),
            langfuse_environment=value("LANGFUSE_TRACING_ENVIRONMENT", "development"),
            langfuse_release=value("LANGFUSE_RELEASE", "working-tree"),
            java_url=value("SHOP_JAVA_URL", "http://127.0.0.1:8090"),
            model=value("SHOP_LLM_MODEL", value("LLM_MODEL")),
            key=value("LLM_API_KEY"),
            base_url=value("LLM_BASE_URL", "https://api.openai.com/v1"),
            bailian_key=value("DASHSCOPE_API_KEY"),
            bailian_url=value("DASHSCOPE_BASE_URL", cls.bailian_url),
            bailian_model=value("DASHSCOPE_MODEL", cls.bailian_model),
            embedding_model=value("EMBEDDING_MODEL"),
            embedding_key=value("EMBEDDING_API_KEY", value("LLM_API_KEY")),
            embedding_url=value(
                "EMBEDDING_BASE_URL", value("LLM_BASE_URL", "https://api.openai.com/v1")
            ),
            data_dir=Path(value("SHOP_DATA_DIR", str(ROOT / "data" / "commerce"))),
            queue_timeout=float(value("SHOP_QUEUE_TIMEOUT", "10")),
            queue_limit=int(value("SHOP_QUEUE_LIMIT", "12")),
            token_budget=int(value("SHOP_TOKEN_BUDGET", str(cls.token_budget))),
            input_token_limit=int(value("SHOP_INPUT_TOKEN_LIMIT", "45000")),
            product_catalog=Path(value("SHOP_PRODUCT_CATALOG", str(cls.product_catalog))),
            local_embedding_dir=Path(value("SHOP_LOCAL_EMBEDDING_DIR")) if value("SHOP_LOCAL_EMBEDDING_DIR") else None,
            product_vector_weight=float(value("SHOP_PRODUCT_VECTOR_WEIGHT", str(cls.product_vector_weight))),
            qdrant_url="" if value("SHOP_QDRANT_URL") == "local" else value("SHOP_QDRANT_URL", "http://127.0.0.1:6333"),
            qdrant_api_key=value("SHOP_QDRANT_API_KEY"),
            qdrant_prefix=value("SHOP_QDRANT_PREFIX", "shop"),
            reranker_url=value("RERANKER_BASE_URL"),
            reranker_model=value("RERANKER_MODEL"),
            reranker_key=value("RERANKER_API_KEY"),
            reranker_protocol=value("RERANKER_PROTOCOL", "flat"),
        )
