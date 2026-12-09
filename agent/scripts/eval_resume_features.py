"""独立的小规模真实模型契约评测。评分规则与输入先固化，逐例保留 SSE；不修改交易。"""
import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import time
import uuid

import httpx


async def run(output):
    target = Path(output)
    if target.exists():
        raise SystemExit('报告已存在，请换新文件')
    root = Path(__file__).resolve().parents[1]
    fixture = root / 'eval/resume-features/v1/cases.json'
    cases = json.loads(fixture.read_text(encoding='utf-8'))
    report = {
        'scope': '8 independent single-turn live-model contract probes; not a capacity or generalization benchmark',
        'cases_sha256': hashlib.sha256(fixture.read_bytes()).hexdigest(),
        'policy_sha256': hashlib.sha256((root/'knowledge/commerce/platform.md').read_bytes()).hexdigest(),
        'billed_currency_cost': None, 'results': [], 'passed': False,
    }
    target.parent.mkdir(parents=True, exist_ok=True)

    def save():
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')

    save()
    async with httpx.AsyncClient(timeout=190) as client:
        auth = (await client.post('http://127.0.0.1:5174/api/auth/login', json={
            'username': os.environ['SHOP_SMOKE_USERNAME'], 'password': os.environ['SHOP_SMOKE_PASSWORD']
        })).json()
        assert auth['code'] == 'OK'
        headers = {'Authorization': 'Bearer '+auth['data']['token']}

        async def java(path):
            response = await client.get('http://127.0.0.1:5174'+path, headers=headers)
            response.raise_for_status()
            value = response.json()
            assert value['code'] == 'OK', value.get('code')
            return value['data']

        before = await java('/api/shop/orders')
        try:
            for case in cases:
                row = {'id': case['id'], 'query': case['query'], 'passed': False, 'events': []}
                report['results'].append(row)
                started = time.monotonic()
                try:
                    event = None
                    async with client.stream('POST', 'http://127.0.0.1:8011/shop-agent/chat/stream',
                            headers=headers, json={'session_id': 'resume-eval-'+uuid.uuid4().hex,
                            'message': case['query']}) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if line.startswith('event: '):
                                event = line[7:]
                            elif line.startswith('data: '):
                                row['events'].append({'event': event, 'data': json.loads(line[6:])})
                    row['seconds'] = round(time.monotonic()-started, 3)
                    assert row['events'] and row['events'][-1]['event'] == 'done', 'SSE 未完成'
                    result = row['events'][-1]['data']
                    assert not result.get('pending_actions'), '只读场景不应准备交易确认卡'
                    assert result.get('text'), '缺少解释'
                    products = [p for m in result.get('messages', []) for p in m.get('products', [])]
                    for product in products:
                        actual = await java('/api/shop/products/'+product['skuId'])
                        assert int(product['priceCents']) == int(actual['priceCents']), '推荐参考价与 Java 不一致'
                    if case.get('require_sku'):
                        assert any(p['skuId'] == case['require_sku'] for p in products), '未核验准确 SKU'
                    if case.get('require_products'):
                        assert products, '未返回商品'
                    if case.get('no_products'):
                        assert not products, '无结果或待澄清场景返回了商品'
                    if 'max_price_cents' in case:
                        assert all(int(p['priceCents']) <= case['max_price_cents'] for p in products), '商品超出硬预算'
                    if case.get('source'):
                        assert any(s.get('id') == case['source'] for s in result.get('sources', [])), '缺少适用规则出处'
                    if case.get('contains_any'):
                        assert any(word in result['text'] for word in case['contains_any']), '缺少相关解释'
                    row['text'] = result['text']
                    row['usage'] = result.get('usage', {})
                    row['passed'] = True
                except Exception as error:
                    row['seconds'] = round(time.monotonic()-started, 3)
                    row['failure'] = str(error)
                save()
            assert await java('/api/shop/orders') == before, '只读评测改变了业务订单'
        finally:
            await client.post('http://127.0.0.1:5174/api/auth/logout', headers=headers, json={})
        values = sorted(r['seconds'] for r in report['results'])
        usage = [e['data'].get('usage', {}) for r in report['results'] for e in r['events'] if e['event']=='done']
        passed = sum(r['passed'] for r in report['results'])
        report['summary'] = {
            'passed': passed, 'total': len(cases), 'success_rate': passed/len(cases),
            'p50_seconds': values[math.ceil(len(values)*.5)-1],
            'p95_seconds': values[math.ceil(len(values)*.95)-1],
            'charged_tokens': sum(u.get('charged_tokens', 0) for u in usage),
            'model_calls': sum(u.get('model_calls', 0) for u in usage),
            'estimated_calls': sum(u.get('estimated_calls', 0) for u in usage),
            'cost_note': '用量按服务端预算账本记录；货币成本待供应商账单。P95 为 8 个样本的最近秩，不能外推。',
        }
        report['passed'] = passed == len(cases)
        save()
        print(json.dumps(report['summary'], ensure_ascii=False))
        assert report['passed'], '存在失败场景，见逐例证据'


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    asyncio.run(run(parser.parse_args().output))
