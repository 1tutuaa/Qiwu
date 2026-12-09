"""本机真实 HTTP 故障验证：服务端提交成功后截断响应、限流、独立回执恢复和小规模延迟诊断。

仅使用合成待付款订单，finally 取消释放库存；不修改账户余额或清空全局数据。
本脚本的延迟样本不是容量/QPS 结论。模型冒烟与 MQ/扫描验证使用各自入口。
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import httpx
from app.commerce.integrations.java import JavaGateway
from app.commerce.errors import BusinessError


async def run(output, base):
    from urllib.parse import urlsplit
    endpoint = urlsplit(base)
    if (endpoint.scheme != 'http' or endpoint.hostname not in {'localhost','127.0.0.1','::1'}
            or endpoint.username or endpoint.password or endpoint.path or endpoint.query or endpoint.fragment):
        raise ValueError('演示登录凭证只允许发到本机 Java 根地址')
    output=Path(output)
    if output.exists():raise SystemExit('报告已存在，请换新文件保留证据')
    output.parent.mkdir(parents=True,exist_ok=True)
    report={'scope':'local real HTTP; synthetic unpaid order; latency diagnostic','passed':False,'checks':[]}
    created=None;gateway=None;server=None
    def save():output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    async with httpx.AsyncClient(timeout=20) as client:
        auth=(await client.post(base+'/api/auth/login',json={'username':os.environ['SHOP_SMOKE_USERNAME'],'password':os.environ['SHOP_SMOKE_PASSWORD']})).json()
        assert auth['code']=='OK'
        token='Bearer '+auth['data']['token'];headers={'Authorization':token}
        async def get(path):
            response=await client.get(base+path,headers=headers);response.raise_for_status()
            value=response.json();assert value['code']=='OK',value.get('code');return value['data']
        sku='SKUHK-P000003983-PARKNSHOP'
        async def available():
            # 这里验的是订单提交后的实际库存，按 SKU 搜索会直接读取 MySQL。
            products = await get('/api/shop/products?query=' + sku)
            return next(p['available'] for p in products if p['skuId'] == sku)
        before = await available()
        quote=(await client.post(base+'/api/shop/quotes',headers=headers,json={'items':[{'skuId':sku,'quantity':1}],'address':'六项补强验收测试市示例路1号'})).json()['data']
        class DropOnce(BaseHTTPRequestHandler):
            dropped=False
            def log_message(self,*args):pass
            def do_GET(self):self.forward()
            def do_POST(self):self.forward()
            def forward(self):
                body=self.rfile.read(int(self.headers.get('Content-Length','0')))
                forwarded={k:v for k,v in self.headers.items() if k.lower() in {'authorization','content-type','x-request-id'}}
                with httpx.Client(timeout=15) as upstream:
                    response=upstream.request(self.command,base+self.path,content=body,headers=forwarded)
                if self.command=='POST' and self.path=='/api/shop/orders' and response.json().get('code')=='OK' and not type(self).dropped:
                    type(self).dropped=True
                    report['committed_order_id']=response.json()['data']['orderId'];save()
                    # 已收到真实 Java 成功回执，但故意不向客户端发送任何响应字节。
                    self.connection.shutdown(socket.SHUT_RDWR);self.connection.close();return
                self.send_response(response.status_code);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(response.content)));self.end_headers();self.wfile.write(response.content)
        server=ThreadingHTTPServer(('127.0.0.1',0),DropOnce);threading.Thread(target=server.serve_forever,daemon=True).start()
        gateway=JavaGateway(f'http://127.0.0.1:{server.server_port}',token)
        try:
            try:await gateway.place(quote);raise AssertionError('故障没有注入')
            except BusinessError as failure:assert failure.code=='RESULT_UNKNOWN'
            original=await gateway.place(quote);created=original['orderId']
            assert created==report['committed_order_id']
            assert await available() == before - 1
            report['checks'].append({'name':'commit_reply_lost_and_read_recovery','passed':True,'order_id':created});save()
            # 无效报价也经过准入，但绝不创建订单/预占；短突发用来验证真实 Redis 限流响应。
            responses=await asyncio.gather(*[client.post(base+'/api/shop/quotes',headers=headers,json={'items':[],'address':'合成限流测试地址'}) for _ in range(40)])
            limited=[r for r in responses if r.status_code==429]
            assert limited and all(r.headers.get('Retry-After') for r in limited)
            assert (await gateway.place(quote))['orderId']==created
            report['checks'].append({'name':'429_and_independent_receipt_recovery','passed':True,'limited':len(limited),'attempts':len(responses)});save()
            latencies=[];sem=asyncio.Semaphore(8)
            async def sample():
                async with sem:
                    started=time.perf_counter();await get('/api/shop/product-search?query=收纳&size=8');latencies.append((time.perf_counter()-started)*1000)
            await asyncio.gather(*[sample() for _ in range(40)])
            values=sorted(latencies)
            report['latency']={'samples':len(values),'concurrency':8,'p50_ms':round(values[19],2),'p95_ms':round(values[37],2),'max_ms':round(values[-1],2),'capacity_claim':False}
            for attempt in range(30):
                try:await gateway.cancel(created);break
                except BusinessError as failure:
                    if failure.code not in {'RATE_LIMITED','RESULT_UNKNOWN'}:raise
                    await asyncio.sleep(.5)
            assert (await get('/api/shop/orders/'+str(created)))['status']=='CANCELLED'
            assert await available() == before
            report['checks'].append({'name':'cancel_releases_once','passed':True});report['passed']=True
        except BaseException as failure:
            report['error_type']=type(failure).__name__;raise
        finally:
            created=created or report.get('committed_order_id')
            if created:
                # 清理也沿用同一订单；短暂限流时等待补充，不创建补偿订单。
                for attempt in range(30):
                    response=await client.post(base+f'/api/shop/orders/{created}/cancel',headers=headers,json={})
                    if response.status_code==200 and response.json().get('code')=='OK':break
                    await asyncio.sleep(.5)
            if gateway:await gateway.close()
            if server:server.shutdown();server.server_close()
            await client.post(base+'/api/auth/logout',headers=headers,json={})
            save()
    print(json.dumps({'passed':report['passed'],'checks':report['checks'],'latency':report.get('latency')},ensure_ascii=False))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True);parser.add_argument('--base',default='http://127.0.0.1:8080')
    args=parser.parse_args();asyncio.run(run(args.output,args.base))

