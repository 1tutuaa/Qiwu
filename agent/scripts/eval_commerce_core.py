"""复用 Globex Harness 的冻结输入、独立进程和逐例报告约定。

这是离线诊断：Java 适配器使用冻结目录模拟，数据库分页另由真实 MySQL IT 验证。
不调用付费模型，不把关键词成绩写成向量/真实回答正确率。输出目录必须是新目录。
示例：python -m scripts.eval_commerce_core --project . --fixture eval/commerce-core/v1 --output eval/verification/core-candidate
"""
import argparse
import asyncio
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
import time


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def run(args):
    project=Path(args.project).resolve();fixture=Path(args.fixture).resolve();output=Path(args.output).resolve()
    if output.exists(): raise SystemExit("报告目录已存在，请使用新的输出目录以保留历史证据")
    output.mkdir(parents=True)
    sys.path.insert(0,str(project))
    from app.commerce.config import Config
    from app.commerce.persistence.store import Store
    from app.commerce.tools.catalog import build_catalog_tools
    from app.commerce.rag.index import KnowledgeIndex
    from app.commerce.errors import BusinessError
    manifest=json.loads((fixture/'manifest.json').read_text(encoding='utf8'))
    for name,sha in manifest['files'].items():
        if digest(fixture/name)!=sha: raise SystemExit(f"冻结输入被修改：{name}")
    products=json.loads((fixture/'products.json').read_text(encoding='utf8'))
    cases=json.loads((fixture/'cases.json').read_text(encoding='utf8'))
    # v1 金标用冻结 Markdown 的“文件名:原章节序号”。只在计分时按原文定位证据；
    # 固定评测标签不参与正式切分、召回或排序，也不改写已经冻结的样本。
    reference_ids = {}
    if manifest['version'] == 'v1':
        for path in (fixture/'knowledge').glob('*.md'):
            headings = [line[3:].strip() for line in path.read_text(encoding='utf8').splitlines() if line.startswith('## ')]
            reference_ids.update({(path.name, heading): f'{path.stem}:{i}' for i, heading in enumerate(headings, 1)})

    class FrozenCatalog:
        async def products(self,category='ALL',max_price=None):
            eligible=[p for p in products if p.get('active',True) and (category=='ALL' or p['category']==category) and (max_price is None or p['priceCents']<=max_price)]
            return sorted(eligible,key=lambda p:(p['productId'],p['skuId']))[:100]
        async def product(self,sku):
            found=next((p for p in products if p['skuId']==sku and p.get('active',True)),None)
            if not found: raise BusinessError('PRODUCT_UNAVAILABLE','不存在')
            return found
        async def search_products(self,**f):
            # 模拟已由 JDBC 集成测试独立验证的过滤与 keyset 分页协议。
            eligible=[]
            for p in products:
                text=' '.join(str(p[k]) for k in ('title','description','specification'))
                if f.get('query') and f['query'] not in text and f['query']!=p['skuId']:continue
                if f.get('category','ALL')!='ALL' and p['category']!=f['category']:continue
                if f.get('maxPriceCents') is not None and p['priceCents']>f['maxPriceCents']:continue
                if f.get('material') and p.get('material')!=f['material']:continue
                if f.get('excludedMaterials') and (not p.get('material') or p['material'] in f['excludedMaterials']):continue
                if f.get('minCapacityMl') is not None and (p.get('capacityMl') or 0)<f['minCapacityMl']:continue
                if f.get('inStock') and p['available']<=0:continue
                if not p.get('active',True) or p['skuId']<=f.get('after',''):continue
                eligible.append(p)
            eligible.sort(key=lambda p:p['skuId']);size=f.get('size',8)
            return {'products':eligible[:size],'nextCursor':eligible[size-1]['skuId'] if len(eligible)>size else None}

    records=[]
    with tempfile.TemporaryDirectory(prefix='qiwu-eval-') as temp:
        store=Store(Path(temp)/'sessions.db')
        # 旧基线重放旧 Java 目录协议；新版直接把同一份冻结资料送进 Python 检索入口。
        if (project / 'app/commerce/catalog/search.py').exists():
            from app.commerce.catalog.search import ProductSearch
            encoder = Path(args.local_encoder).resolve() if args.local_encoder else None
            catalog = ProductSearch(Config(product_catalog=fixture/'products.json',data_dir=Path(temp),
                                           local_embedding_dir=encoder))
            if encoder:
                await catalog.start()
                if catalog.vector.mode != "hybrid":
                    raise RuntimeError("诊断要求真实本地向量，商品索引未就绪")
        else:
            catalog = FrozenCatalog()
        tools={t.name:t for t in build_catalog_tools(catalog,store,'eval-buyer','eval-session')}
        index=KnowledgeIndex(Config(knowledge_dir=fixture/'knowledge',data_dir=Path(temp)))
        if args.local_encoder:
            index = KnowledgeIndex(Config(knowledge_dir=fixture/'knowledge',data_dir=Path(temp),
                                          local_embedding_dir=Path(args.local_encoder).resolve()))
            await index.start()
            if index.mode != "hybrid":
                raise RuntimeError("诊断要求真实本地向量，条款索引未就绪")
        try:
            for case in cases:
                started=time.perf_counter();error=None
                if case['kind']=='product':
                    tool=tools['product_search_tool']
                    accepted=set(tool.args_schema.model_fields)
                    params={k:v for k,v in case['input'].items() if k in accepted}
                    try: result=await tool.ainvoke(params)
                    except BusinessError as failure: result={'products':[]};error=failure.code
                    values=result.get('products',[]);ids=[p['skuId'] for p in values]
                    violated=[]
                    for p in values:
                        f=case['input']
                        if f.get('maxPriceCents') is not None and p['priceCents']>f['maxPriceCents']: violated.append(p['skuId'])
                        if f.get('material') and p.get('material')!=f['material']: violated.append(p['skuId'])
                        if f.get('excludedMaterials') and (not p.get('material') or p['material'] in f['excludedMaterials']): violated.append(p['skuId'])
                        if f.get('minCapacityMl') is not None and (p.get('capacityMl') or 0)<f['minCapacityMl']: violated.append(p['skuId'])
                    mode=result.get('retrieval_mode','baseline')
                else:
                    result=await index.search(**case['input']);values=result.get('evidence',[])
                    ids=list(dict.fromkeys(reference_ids.get((p['source'], p['section']), p['id']) for p in values))
                    violated=[p['id'] for p in values if case['input'].get('policy_version','shop-v1') not in p['versions']]
                    mode=result.get('retrieval_mode','unanswerable')
                gold=set(case['gold']);cut=ids[:4];hits=sum(x in gold for x in cut)
                dcg=sum((1/math.log2(i+2)) for i,x in enumerate(cut) if x in gold)
                ideal=sum(1/math.log2(i+2) for i in range(min(4,len(gold))))
                passed=(bool(set(ids)&gold) if gold else not ids) and not violated and error in {None,'PRODUCT_UNAVAILABLE'}
                records.append({'id':case['id'],'kind':case['kind'],'family':case['family'],'expected':case['gold'],'returned':ids,
                    **({'returned_evidence_ids':[p['id'] for p in values]} if case['kind'] != 'product' else {}),
                    'passed':passed,'constraint_violations':sorted(set(violated)),'recall_at_4':hits/len(gold) if gold else None,
                    'precision_at_4':hits/len(cut) if cut else (None if not gold else 0),
                    'ndcg_at_4':dcg/ideal if ideal else None,'error':error,'mode':mode,'elapsed_ms':round((time.perf_counter()-started)*1000,2)})
        finally:
            await index.close()
            if hasattr(catalog, "close"):
                await catalog.close()
    metrics={}
    for kind in ('product','rag'):
        rows=[r for r in records if r['kind']==kind]
        average=lambda key:round(sum(r[key] for r in rows if r[key] is not None)/max(1,sum(r[key] is not None for r in rows)),4)
        metrics[kind]={'cases':len(rows),'passed':sum(r['passed'] for r in rows),'constraint_violations':sum(len(r['constraint_violations']) for r in rows),
            'recall_at_4':average('recall_at_4'),'precision_at_4':average('precision_at_4'),'ndcg_at_4':average('ndcg_at_4')}
    scope = "frozen diagnostic with real local BGE" if args.local_encoder else "frozen lexical diagnostic"
    report={'scope':scope,'input_manifest':digest(fixture/'manifest.json'),
        'harness_sha256':digest(Path(__file__)),
        'project':str(project),'sources':{str(p.relative_to(project)):digest(p) for p in (project/'app/commerce').rglob('*.py')},
        'metrics':metrics,'passed':all(r['passed'] for r in records),'cases':records}
    (output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps({'passed':report['passed'],'metrics':metrics,'report':str(output/'report.json')},ensure_ascii=False))
    if not report['passed'] and not args.allow_failures:
        raise SystemExit(1)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--project',required=True);parser.add_argument('--fixture',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--allow-failures',action='store_true',help='只用于记录已知失败的历史基线；候选验收不应设置')
    parser.add_argument('--local-encoder',help='使用已安装的真实 BGE 编码器执行冻结诊断，同时验证商品与条款向量索引')
    asyncio.run(run(parser.parse_args()))
