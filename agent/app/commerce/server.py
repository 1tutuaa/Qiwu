"""ASGI 启动入口：uvicorn app.commerce.server:app；应用装配见 bootstrap.py。"""
from .bootstrap import create_app
#1.agent部分的入口起点
app = create_app()
