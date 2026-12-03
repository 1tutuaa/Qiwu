"""校验当前本机 Langfuse 连接并写入一条无业务数据的探针。"""
import sys
from app.commerce.config import Config
from app.commerce.governance.tracing import configured_client


def main():
    config = Config.load()
    if not config.langfuse_configured:
        print("请先在 .env 填写 LANGFUSE_PUBLIC_KEY、LANGFUSE_SECRET_KEY、LANGFUSE_BASE_URL。")
        return 2
    client = configured_client(config)
    try:
        if client is None or not client.auth_check():
            print("Langfuse 认证未通过，请核对项目密钥和所在区域的服务地址。")
            return 1
        with client.start_as_current_observation(name="qiwu.connection-check",
                                                  input={"probe": True}) as span:
            span.update(output={"connected": True})
        client.flush()
        print("PASS：Langfuse 认证通过，已提交 qiwu.connection-check 探针，请在 Traces 查看。")
        return 0
    except Exception as error:
        print(f"Langfuse 连接校验失败（{type(error).__name__}），请核对网络和项目配置。")
        return 1


if __name__ == "__main__":
    sys.exit(main())
