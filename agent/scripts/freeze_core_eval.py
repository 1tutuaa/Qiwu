"""创建商城离线诊断输入；既有版本不得覆盖，改输入须新增版本目录。"""
from pathlib import Path
import hashlib
import json
import shutil

ROOT=Path(__file__).resolve().parents[1]

def freeze():
    target=ROOT/'eval/commerce-core/v1'
    if target.exists(): raise SystemExit('冻结版本已存在，禁止覆盖')
    target.mkdir(parents=True)
    shutil.copytree(ROOT/'knowledge/commerce',target/'knowledge')
    (target/'knowledge/legacy.md').write_text('---\ntitle: 旧版规则测试样本\ncategory: ALL\nversions: [shop-v0]\n---\n## 旧版报价\n旧版报价有效期三十分钟，版本已经停用。\n',encoding='utf8')
    def product(sku,pid,title,spec,price,category='KITCHEN',material='',capacity=None,stock=10,active=True):
        return {'skuId':sku,'productId':pid,'title':title,'description':title+' '+spec,'specification':spec,'priceCents':price,
                'category':category,'material':material,'capacityMl':capacity,'available':stock,'active':active}
    products=[product('SKU1001W','P1001','小满迷你电饭煲','奶油白 1.6L',23900,capacity=1600),
              product('SKU1001G','P1001','小满迷你电饭煲','薄荷绿 1.6L',24900,capacity=1600),
              product('SKU1002','P1002','晨间电热水壶','砂岩白 1.5L',12900,material='不锈钢',capacity=1500),
              product('SKU1003','P1003','方格桌面收纳盒','透明三件套',5900,category='STORAGE'),
              product('SKU1004','P1004','云朵护眼台灯','暖白 USB',16900,category='LIVING'),
              product('SKU1005','P1005','日常陶瓷餐具','燕麦色三件套',8900,material='陶瓷'),
              product('SKU1006','P1006','轻居纯棉毛巾','米白两条装',3900,category='LIVING',material='纯棉')]
    products += [product(f'SKUPAD{i:03}',f'P2000{i:03}','目录占位商品',str(i),1000) for i in range(101)]
    products += [product('SKU9999','Z9999','鲜榨榨汁机','玻璃 1L',19900,material='玻璃',capacity=1000),
                 product('SKU9980','Z9980','塑料旅行杯','500ml',2900,material='塑料',capacity=500),
                 product('SKU9981','Z9981','售罄马克杯','陶瓷',1900,material='陶瓷',stock=0),
                 product('SKU9982','Z9982','下架测试商品','测试',1900,active=False)]
    cases=[]
    def add(kind,name,family,params,gold):cases.append({'id':name,'kind':kind,'family':family,'input':params,'gold':gold})
    for args in [
        ('rice','keyword',{'query':'电饭煲'},['SKU1001W','SKU1001G']),
        ('rice-budget-pass','budget',{'query':'电饭煲','maxPriceCents':24000},['SKU1001W']),
        ('rice-budget-empty','budget',{'query':'电饭煲','maxPriceCents':20000},[]),
        ('late-name','candidate-limit',{'query':'榨汁机'},['SKU9999']),
        ('late-exact','exact',{'query':'SKU9999'},['SKU9999']),
        ('early-exact','exact',{'query':'SKU1005'},['SKU1005']),
        ('missing-exact','exact',{'query':'SKU404404'},[]),
        ('exact-budget-conflict','budget',{'query':'SKU1005','maxPriceCents':1000},[]),
        ('material-pass','material',{'query':'餐具','material':'陶瓷'},['SKU1005']),
        ('material-fail','material',{'query':'餐具','material':'不锈钢'},[]),
        ('exclude-plastic','material',{'query':'旅行杯','excludedMaterials':['塑料']},[]),
        ('unknown-material','material',{'query':'收纳盒','excludedMaterials':['塑料']},[]),
        ('capacity-pass','capacity',{'query':'水壶','minCapacityMl':1500},['SKU1002']),
        ('capacity-fail','capacity',{'query':'水壶','minCapacityMl':2000},[]),
        ('sold-out','availability',{'query':'售罄马克杯'},[]),
        ('inactive','availability',{'query':'SKU9982'},[]),
        ('category-pass','category',{'query':'毛巾','category':'LIVING'},['SKU1006']),
        ('category-empty','category',{'query':'毛巾','category':'KITCHEN'},[]),
        ('no-product','empty',{'query':'火星传送门'},[])]:add('product',*args)
    for args in [
        ('quote','payment',{'query':'报价有效期五分钟'},['platform:1']),
        ('pay','payment',{'query':'余额不足付款'},['platform:2']),
        ('cancel','cancel',{'query':'取消订单释放预占库存'},['platform:3']),
        ('retry','retry',{'query':'响应丢失重试原请求号'},['platform:4']),
        ('rice-guide','category',{'query':'一至两人小容量电饭煲','category':'KITCHEN'},['kitchen:1']),
        ('kettle-guide','category',{'query':'水壶不锈钢内胆','category':'KITCHEN'},['kitchen:2']),
        ('towel','category',{'query':'毛巾清洗晾干','category':'LIVING'},['living:2']),
        ('storage','category',{'query':'桌面收纳抽屉尺寸','category':'STORAGE'},['storage:1']),
        ('unknown-version','version',{'query':'报价有效期','policy_version':'shop-v9'},[]),
        ('unrelated','empty',{'query':'火星移民签证'},[])]:add('rag',*args)
    for name,value in [('products.json',products),('cases.json',cases)]:
        (target/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    files={str(p.relative_to(target)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(target.rglob('*')) if p.is_file()}
    (target/'manifest.json').write_text(json.dumps({'version':'v1','scope':'diagnostic','catalog':'synthetic fixture; not live stock',
        'case_count':len(cases),'files':files},ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(f'Frozen {len(cases)} diagnostic cases at {target}')

if __name__=='__main__':freeze()
