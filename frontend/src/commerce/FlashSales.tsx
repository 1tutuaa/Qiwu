import {useEffect,useState} from "react";
import {shop,money} from "./client";
export type Activity={id:string;title:string;skuId:string;priceCents:number;remaining:number;status:string;endsAt:string};
export type Ticket={id:string;activityId:string;status:string;orderId?:string;failureCode:string};
type Work={activity:string;key:string;address:string;ticket?:Ticket};
export default function FlashSales({user,done}:{user:string|number;done:()=>void}) {
  const storage=`shop_flash_${user}`;
  const [activities,setActivities]=useState<Activity[]>([]),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const [work,setWork]=useState<Work|null>(()=>{try{return JSON.parse(localStorage.getItem(storage)||"null");}catch{return null;}});
  const [address,setAddress]=useState(work?.address||"");
  const pending=!!work&&(!work.ticket||!['SUCCESS','FAILED'].includes(work.ticket.status));
  function save(value:Work|null){setWork(value);if(value)localStorage.setItem(storage,JSON.stringify(value));else localStorage.removeItem(storage);}
  useEffect(()=>{void shop.flashActivities().then(setActivities).catch(e=>setError(e.message));},[]);
  useEffect(()=>{
    if(!work?.ticket||["SUCCESS","FAILED"].includes(work.ticket.status))return;
    const timer=setInterval(()=>{void shop.flashResult(work.ticket!.id).then(ticket=>save({...work,ticket})).catch(e=>setError(e.message));},1200);
    return()=>clearInterval(timer);
  },[work?.ticket?.id,work?.ticket?.status]);
  async function submit(activity:string){
    if(busy)return;setBusy(true);setError("");
    const draft=work?.activity===activity&&!work.ticket?work:{activity,key:crypto.randomUUID(),address:address.trim()};
    save(draft);
    try{const ticket=await shop.flashSubmit(activity,draft.address,draft.key);save({...draft,ticket});}
    catch(e){setError(e instanceof Error?e.message:"结果待确认，请沿用原申请重试");}finally{setBusy(false);}
  }
  const status:Record<string,string>={REGISTERED:"申请已保存，等待处理",QUEUED:"已进入队列，正在创建订单",SUCCESS:"抢购成功，请到订单页付款",FAILED:"本次申请未成功"};
  const reasons:Record<string,string>={MANUAL_REJECTED:"人工核查后已退回抢购名额",FLASH_SOLD_OUT:"活动名额已用完",FLASH_BUYER_LIMIT:"每人每场活动限购一件",ACTIVITY_NOT_OPEN:"活动不在开放时间内",PRODUCT_UNAVAILABLE:"活动商品已下架",FLASH_NOT_READY:"活动暂不可用，请稍后再试"};
  return <section><div className="section-title"><div><span className="kicker">LIMITED EDITION</span><h1>限量活动</h1></div></div>
    <p>每人每场活动限购一件。提交申请后等待结果，成功创建的订单仍需在订单页确认付款。取消或退款后不重置该场限购次数。</p>
    <label>收货地址<input className="search" value={address} disabled={busy||pending} onChange={e=>setAddress(e.target.value)} placeholder="填写本地演示地址" maxLength={240}/></label>
    {error&&<p role="alert" className="inline-error">{error}</p>}
    {work&&!work.ticket&&<p>上次申请结果待确认，请在原活动点击“重试原申请”。</p>}
    {activities.map(a=><article className="order-card" key={a.id}><h2>{a.title}</h2><p>活动价 {money(Number(a.priceCents),a.skuId)} · 活动剩余 {a.remaining} 件（以提交结果为准）</p>
      <p>截止时间：{new Date(a.endsAt).toLocaleString()}</p><button className="primary" disabled={busy||!address.trim()||(a.status!=="OPEN"&&!(work?.activity===a.id&&!work.ticket))||(pending&&(work?.activity!==a.id||!!work.ticket))}
      onClick={()=>void submit(a.id)}>{busy?"提交中…":work?.activity===a.id&&!work.ticket?"重试原申请":"提交抢购申请"}</button></article>)}
    {!activities.length&&<p>当前没有开放的活动。</p>}
    {work?.ticket&&<div className="payment-confirm"><b>{status[work.ticket.status]||work.ticket.status}</b><p>{reasons[work.ticket.failureCode]||""}</p>
      {work.ticket.orderId&&<button className="primary" onClick={done}>前往我的订单</button>}
      {work.ticket.status==='FAILED'&&<button className="secondary" onClick={()=>save(null)}>重新选择活动</button>}</div>}
  </section>;
}
