// Independent integer-only 40/20/40 scorer.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { loadFixture, parseStrict } from './fixture.ts';
import { quantizeWeights } from './pay.ts';
import { verifyEmaFixture } from './ema_proof.ts';
import { canonicalJson } from './canonical.ts';
const Q=1000000n;
// Above-the-line streak deposit (decided Dec 19, 2026). From the start day
// recorded in the fixture (pointsAnyDepositStreakFromDay) on, a seat whose
// lifetime contributions, including pre-switch SN82 NOAH, reach 10% of
// lifetime earnings keeps its streak with any deposit that day greater than
// zero, instead of 1 NOAH. Below that line V2.3 is unchanged. No field keeps
// every day on V2.3.
const min=(a:bigint,b:bigint)=>a<b?a:b;
const max=(a:bigint,b:bigint)=>a>b?a:b;
// Ordinary maturity curve, and the policy /8 missed-day cut: the most qualified
// days whose maturity is at most 80% of the maturity before the day, else 0.
const ordinaryMaturity=(q:bigint)=>10000n+990000n*min(max(q-1n,0n),89n)**2n/7921n;
const cutQualified=(m:bigint)=>{const target=m*8n/10n;for(let q=90n;q>=0n;q--)if(ordinaryMaturity(q)<=target)return q;return 0n;};
function receipts(rows:any,ema=false):any[]{
 const names=['receipt_id','coldkey','origin_hotkey','destination_hotkey','block','block_hash','day','event_ordinal','extrinsic_index','token_netuid','amount_rao','status','reason','credit_rao','reference_proof'].sort().join(',');
 const reasons=['reference-subnet-absent','reference-token-incarnation-differs','native-reference-price-zero','foreign-reference-price-zero'];
 const seen=new Set<string>();
 if(!Array.isArray(rows))throw new Error('receipt dispositions must be a list');
 for(const r of rows){
  if(r===null||typeof r!=='object'||Array.isArray(r)||Object.keys(r).sort().join(',')!==names)throw new Error('unexpected receipt fields');
  for(const k of ['block','day','event_ordinal','extrinsic_index','token_netuid'])if(!Number.isSafeInteger(r[k])||r[k]<0)throw new Error('invalid receipt integer');
  for(const k of ['coldkey','origin_hotkey','destination_hotkey'])if(typeof r[k]!=='string'||! /^[1-9A-HJ-NP-Za-km-z]{47,49}$/.test(r[k]))throw new Error('invalid receipt identity');
  if(typeof r.block_hash!=='string'||! /^0x[0-9a-f]{64}$/.test(r.block_hash)||typeof r.receipt_id!=='string'||!new RegExp('^0x[0-9a-f]{64}/'+r.block_hash+'/'+r.event_ordinal+'$').test(r.receipt_id)||seen.has(r.receipt_id))throw new Error('invalid or duplicate receipt');
  seen.add(r.receipt_id);
  for(const k of ['amount_rao','credit_rao'])if(typeof r[k]!=='string'||! /^(0|[1-9][0-9]*)$/.test(r[k]))throw new Error('invalid receipt amount');
  if(BigInt(r.amount_rao)<=0n)throw new Error('empty receipt');
  if(r.status==='accepted'){if(r.reason!=='daily-reference'&&!(ema&&r.reason==='ema-spot-reference'))throw new Error('invalid accepted disposition');}
  else if(r.status==='unsupported'){if(!reasons.includes(r.reason)||r.credit_rao!=='0')throw new Error('invalid unsupported disposition');}
  else throw new Error('pending receipt cannot settle');
  const p=r.reference_proof;
  if(p===null||typeof p!=='object'||Array.isArray(p)||Object.keys(p).sort().join(',')!=='path,sha256'||typeof p.sha256!=='string'||! /^[0-9a-f]{64}$/.test(p.sha256)||p.path!=='points-reference-proofs/'+p.sha256+'.json')throw new Error('invalid proof pin');
 }
 return rows;
}
function reconcileReceipts(input:any, rows:any[]):void{
 const hotkeys=input.pointsHotkeys;
 if(hotkeys===null||typeof hotkeys!=='object'||Array.isArray(hotkeys))throw new Error('missing hotkey map');
 const expected=input.miners.filter((m:any)=>m.uid!==null).map((m:any)=>String(m.uid)).sort();
 if(!expected.every((k:string)=>Object.hasOwn(hotkeys,k))||Object.keys(hotkeys).some(k=>! /^(0|[1-9][0-9]*)$/.test(k)||!Number.isSafeInteger(Number(k)))||Object.values(hotkeys).some(v=>typeof v!=='string'||! /^[1-9A-HJ-NP-Za-km-z]{47,49}$/.test(v))||new Set(Object.values(hotkeys)).size!==Object.keys(hotkeys).length)throw new Error('hotkey roster differs');
 const owners=input.pointsOwners;
 if(owners===null||typeof owners!=='object'||Array.isArray(owners)||Object.keys(owners).sort().join(',')!==Object.keys(hotkeys).sort().join(',')||Object.values(owners).some(v=>typeof v!=='string'||! /^[1-9A-HJ-NP-Za-km-z]{47,49}$/.test(v)))throw new Error('owner roster differs');
 const active=new Map<string,number>(),vacated=new Map<string,number>();
 input.miners.forEach((m:any,i:number)=>{
  if(m.uid===null){if(vacated.has(m.coldkey))throw new Error('ambiguous vacated row');vacated.set(m.coldkey,i);}
  else {const h=hotkeys[String(m.uid)];if(owners[String(m.uid)]!==m.coldkey)throw new Error('fixture owner differs');if(typeof h!=='string'||! /^[1-9A-HJ-NP-Za-km-z]{47,49}$/.test(h))throw new Error('invalid hotkey');active.set(JSON.stringify([m.coldkey,h]),i);}
 });
 const cutoff=input.pointsMigration?.cutoffDay??Number(input.evalDay),totals=new Map<string,bigint>();
 for(const r of rows){
  let index=active.get(JSON.stringify([r.coldkey,r.origin_hotkey]));
  if(index===undefined){if(Object.entries(hotkeys).some(([uid,h])=>h===r.origin_hotkey&&owners[uid]===r.coldkey))throw new Error('excluded current receipt');index=vacated.get(r.coldkey);}
  if(index===undefined||r.day<=cutoff||r.day>Number(input.evalDay)||!Object.hasOwn(input.miners[index].days,String(r.day)))throw new Error('receipt has no prospective row');
  const key = JSON.stringify([index,r.day]); totals.set(key,(totals.get(key)??0n)+BigInt(r.credit_rao));
 }
 input.miners.forEach((m:any,i:number)=>{for(const [day,value] of Object.entries(m.days) as [string,any][]){
  if(Number(day)>cutoff&&BigInt(value.foreignDepositNoahEquivRao)!==(totals.get(JSON.stringify([i,Number(day)]))??0n))throw new Error('foreign total differs from dispositions');
 }});
}
// Coldkey-swap lineage (twin of noah/points/swap_lineage.py): the fixture is
// already folded into current coldkeys; check the stated fold independently.
// A coldkey may return to a lineage (reverse swap) or own its own rows outside
// its tenures, but one coldkey's tenures never overlap.
function swapLineage(input:any):void{
 const L=input.pointsColdkeyLineage;
 if(!Array.isArray(L)||L.length===0)throw new Error('coldkey lineage must be a non-empty list');
 const addr=/^[1-9A-HJ-NP-Za-km-z]{47,49}$/;
 const whole=(v:any)=>Number.isSafeInteger(v)&&v>=0;
 const keys=(x:any,names:string[])=>x!==null&&typeof x==='object'&&!Array.isArray(x)&&Object.keys(x).sort().join(',')===[...names].sort().join(',');
 const tenures=new Map<string,[number,number][]>(),order:string[]=[];
 for(const e of L){
  if(!keys(e,['coldkey','members']))throw new Error('invalid coldkey lineage entry');
  if(typeof e.coldkey!=='string'||!addr.test(e.coldkey))throw new Error('invalid coldkey lineage identity');
  if(!Array.isArray(e.members)||e.members.length<2)throw new Error('coldkey lineage needs at least two members');
  order.push(e.coldkey);
  let previous:[string,any]|null=null;
  e.members.forEach((m:any,i:number)=>{
   if(!keys(m,['coldkey','fromBlock','untilBlock']))throw new Error('invalid coldkey lineage member');
   if(typeof m.coldkey!=='string'||!addr.test(m.coldkey))throw new Error('invalid coldkey lineage member');
   if(previous!==null&&(m.coldkey===previous[0]||m.fromBlock!==previous[1]))throw new Error('coldkey lineage tenures are not contiguous');
   if(!whole(m.fromBlock))throw new Error('invalid coldkey lineage tenure');
   if(i===e.members.length-1){if(m.untilBlock!==null||m.coldkey!==e.coldkey)throw new Error('coldkey lineage must end at its current coldkey');}
   else if(!whole(m.untilBlock)||m.untilBlock<=m.fromBlock)throw new Error('invalid coldkey lineage tenure');
   const spans=tenures.get(m.coldkey)??[];spans.push([m.fromBlock,m.untilBlock===null?2**53:m.untilBlock]);tenures.set(m.coldkey,spans);
   previous=[m.coldkey,m.untilBlock];
  });
 }
 const sorted=[...order].sort((a,b)=>a<b?-1:a>b?1:0);
 if(order.some((c,i)=>c!==sorted[i])||new Set(order).size!==order.length)throw new Error('coldkey lineages must be sorted by current coldkey');
 for(const spans of tenures.values()){
  spans.sort((a,b)=>a[0]-b[0]||a[1]-b[1]);
  for(let i=1;i<spans.length;i++)if(spans[i][0]<spans[i-1][1])throw new Error('coldkey lineage tenures overlap');
 }
}
export function evaluatePoints(text:string){
 const input=parseStrict(text) as Record<string, any>;
 if(Object.hasOwn(input,'pointsColdkeyLineage'))swapLineage(input);
 const ordinary=Object.hasOwn(input,'pointsRules');
 if(ordinary&&input.schema!=='noah-points-fixture/3')throw new Error('ordinary onboarding requires points fixture schema /3');
 const switchDay=Object.hasOwn(input,'pointsNoahCreditSwitchDay')?input.pointsNoahCreditSwitchDay:null;
 if(switchDay!==null&&(!ordinary||!Number.isSafeInteger(switchDay)||switchDay<0))throw new Error('invalid NOAH credit switch day');
 const obligationDay=Object.hasOwn(input,'pointsObligationSwitchDay')?input.pointsObligationSwitchDay:null;
 const hasDirect=Object.hasOwn(input,'pointsPredecessorMode'),direct=hasDirect&&input.pointsPredecessorMode==='points-204040-v5';
 if(hasDirect&&(!direct||obligationDay===null||switchDay!==obligationDay))throw new Error('invalid direct predecessor');
 if(obligationDay!==null&&(!ordinary||switchDay===null||!Number.isSafeInteger(obligationDay)||obligationDay<0||(!direct&&obligationDay<=switchDay)))throw new Error('invalid obligation switch day');
 const maintenanceDay=Object.hasOwn(input,'pointsMaintenanceDepositDay')?input.pointsMaintenanceDepositDay:null;
 if(maintenanceDay!==null&&(obligationDay===null||!Number.isSafeInteger(maintenanceDay)||maintenanceDay<0||maintenanceDay<=obligationDay))throw new Error('invalid maintenance deposit day');
 // Policy /8 always names every live seat's current registration day.
 if(Object.hasOwn(input,'pointsCurrentRegistrationDays')!==(maintenanceDay!==null))throw new Error('maintenance deposit requires current registration days');
 if(Object.hasOwn(input,'pointsForecastCommits')!==(maintenanceDay!==null))throw new Error('maintenance deposit requires forecast commits');
 const anyDepositFromDay:bigint|null=Object.hasOwn(input,'pointsAnyDepositStreakFromDay')?input.pointsAnyDepositStreakFromDay:null;
 if(anyDepositFromDay!==null&&(!Number.isSafeInteger(anyDepositFromDay)||anyDepositFromDay<0))throw new Error('invalid any-deposit streak start day');
 if(anyDepositFromDay!==null&&maintenanceDay===null)throw new Error('any-deposit streak requires the maintenance deposit');
 const rules={base:20,contribution:40,target:50,bonusAt:75,maturityStart:1,maturityDays:90,maturityCurve:2,consistency:40,consistencyDays:30,consistencyCurve:2,debtKeep:50,debtZero:2};
 if(ordinary&&canonicalJson(input.pointsRules)!==canonicalJson(rules))throw new Error('unsupported ordinary onboarding rules');
 const excluded=ordinary?input.pointsExcludedUids:[];
 if(!Array.isArray(excluded)||excluded.some((u:any)=>!Number.isSafeInteger(u)||u<0)||new Set(excluded).size!==excluded.length||excluded.some((u:number,i:number)=>i>0&&u<=excluded[i-1]))throw new Error('invalid owner exclusions');
 if(!ordinary&&Object.hasOwn(input,'pointsExcludedUids'))throw new Error('owner exclusions require ordinary onboarding');
 const clean={...input};delete clean.pointsRules;delete clean.pointsExcludedUids;delete clean.pointsNoahCreditSwitchDay;delete clean.pointsObligationSwitchDay;delete clean.pointsPredecessorMode;delete clean.pointsMaintenanceDepositDay;delete clean.pointsCurrentRegistrationDays;delete clean.pointsForecastCommits;delete clean.pointsMigration;delete clean.pointsReceipts;delete clean.pointsHotkeys;delete clean.pointsOwners;delete clean.pointsColdkeyLineage;delete clean.pointsAnyDepositStreakFromDay;
 const ema=input.schema==='noah-points-fixture/3';
 const amended=ema||input.schema==='noah-points-fixture/2';
 if(!ema&&['pointsPricing','pointsPricingBoundary'].some(k=>Object.hasOwn(input,k)))throw new Error('old policy cannot carry EMA pricing');
 delete clean.pointsPricing;delete clean.pointsPricingBoundary;
 if(!amended&&['pointsReceipts','pointsHotkeys','pointsOwners'].some(k=>Object.hasOwn(input,k)))throw new Error('old policy cannot carry amended dispositions');
 const dispositions=amended?receipts(input.pointsReceipts,ema):null;
 if(ema)verifyEmaFixture(input,dispositions!);
 if(amended)clean.schema='noah-points-fixture/1';
 if(amended)reconcileReceipts(input,dispositions!);
 const f=loadFixture(JSON.stringify(clean),(amended||input.schema==='noah-points-fixture/1')?'noah-points-fixture/1':'noah-fixture/6',true);
 if(f.dials.targetFp!==500000000n||f.dials.ongoingHoldRao!==0n)throw new Error('points candidate requires 50% and no holding gate');
 if(f.evalDay>BigInt(Number.MAX_SAFE_INTEGER))throw new Error('unsafe day');
 const migration=input.pointsMigration;
 const balances=new Map<number,bigint>();let cutoff=-2n;
 if(migration!==undefined){
  const keys=(x:unknown,names:string[])=>typeof x==='object'&&x!==null&&!Array.isArray(x)&&Object.keys(x).sort().join(',')===names.sort().join(',');
  if((!amended&&input.schema!=='noah-points-fixture/1')||!keys(migration,['policySha256','cutoffDay','balances'])||!Number.isSafeInteger(migration.cutoffDay)||migration.cutoffDay<0||BigInt(migration.cutoffDay)>f.evalDay||typeof migration.policySha256!=='string'||! /^[0-9a-f]{64}$/.test(migration.policySha256)||!Array.isArray(migration.balances))throw new Error('invalid points migration');
  cutoff=BigInt(migration.cutoffDay);
  for(const row of migration.balances){
   if(!keys(row,['uid','coldkey','balanceRao'])||!Number.isSafeInteger(row.uid)||balances.has(row.uid)||typeof row.balanceRao!=='string'||! /^(0|-?[1-9][0-9]*)$/.test(row.balanceRao))throw new Error('invalid points migration row');
   const miner=f.miners.find(m=>m.uid===row.uid);
   if(!miner||row.coldkey!==miner.coldkey||miner.firstActivityDay>cutoff)throw new Error('points migration identity differs');
   balances.set(row.uid,BigInt(row.balanceRao));
  }
 }
 const registered=new Map<number,bigint>();
 if(maintenanceDay!==null){
  // Exactly the live uids, each a nonnegative day no later than the scored day.
  const days=input.pointsCurrentRegistrationDays,live=f.miners.filter(m=>m.uid!==null).map(m=>String(m.uid));
  if(days===null||typeof days!=='object'||Array.isArray(days))throw new Error('invalid current registration days');
  const keys=Object.keys(days);
  if(keys.length!==live.length||!live.every(uid=>Object.hasOwn(days,uid))||Object.values(days).some((d:any)=>!Number.isSafeInteger(d)||d<0||BigInt(d)>f.evalDay))throw new Error('invalid current registration days');
  for(const [uid,d] of Object.entries(days) as [string,number][])registered.set(Number(uid),BigInt(d));
 }
 // Policy /8: per live uid, one entry per day from the maintenance day through
 // the scored day: 1 on-time commit, 0 none, null no round (null for every seat).
 const forecast=new Map<number,(number|null)[]>();
 if(maintenanceDay!==null){
  const commits=input.pointsForecastCommits,live=f.miners.filter(m=>m.uid!==null).map(m=>String(m.uid));
  const length=f.evalDay-BigInt(maintenanceDay)+1n;
  if(commits===null||typeof commits!=='object'||Array.isArray(commits)||length<1n)throw new Error('invalid forecast commits');
  const keys=Object.keys(commits),rows=Object.values(commits) as any[];
  if(keys.length!==live.length||!live.every(uid=>Object.hasOwn(commits,uid))||rows.some(r=>!Array.isArray(r)||BigInt(r.length)!==length||r.some((d:any)=>d!==null&&d!==0&&d!==1)))throw new Error('invalid forecast commits');
  if(new Set(rows.map(r=>r.map((d:any)=>d===null?'n':'v').join(''))).size>1)throw new Error('invalid forecast commits');
  for(const [uid,r] of Object.entries(commits) as [string,(number|null)[]][])forecast.set(Number(uid),r);
 }
 const scores=new Map<number,bigint>();
 const miners=f.miners.filter(m=>m.uid!==null).map(m=>{
  let earned=0n,contributed=0n,balance=0n,streak=0n,qualified=0n,missed=0n,points=0n,last=0n,bonus=0n,consistency=0n,maturity=0n;
  if(ordinary){points=200000n;last=points;maturity=10000n;}
  let noahBefore=0n,adjusted=false;
  const switchAt=switchDay===null?null:BigInt(switchDay);
  const obligationAt=obligationDay===null?null:BigInt(obligationDay);
  const maintenanceAt=maintenanceDay===null?null:BigInt(maintenanceDay);
  // Policy /8: a current registration on or after the maintenance day starts
  // history there from the initial state. Nothing earlier counts, including a
  // migrated balance, and the previous day's earnings create no obligation.
  const registeredAt=registered.get(m.uid!)??null;
  const restart=maintenanceAt!==null&&registeredAt!==null&&registeredAt>=maintenanceAt?registeredAt:null;
  const start=restart!==null&&restart>m.firstActivityDay?restart:m.firstActivityDay;
  const commits=forecast.get(m.uid!)??null;
  for(let day=start;day<=f.evalDay;day++){
   if(restart===null&&day===cutoff+1n&&balances.has(m.uid!))balance=balances.get(m.uid!)!;
   const before=m.days.get(day-1n),today=m.days.get(day)!;
   const pay=before&&day!==restart?before.paidRao+before.payUnlockedRao:0n;
   let credit=today.noahDepositRao+today.foreignDepositNoahEquivRao;
   if(switchAt!==null&&day>=switchAt){
    if(!adjusted){if(noahBefore>contributed)throw new Error('NOAH lifetime exceeds recorded deposits');contributed-=noahBefore;adjusted=true;}
    credit=today.foreignDepositNoahEquivRao;
   }else noahBefore+=today.noahDepositRao;
   const v2_2=obligationAt!==null&&day>=obligationAt,bps=v2_2?1000n:5000n;
   const need=pay*bps/10000n,oldBalance=balance,oldMaturity=maturity;
   // Policy /8 daily requirement: every day from the maintenance day on, except the current registration day.
   const required=commits!==null&&day>=maintenanceAt!&&day!==restart;
   earned+=pay;contributed+=credit;balance+=credit-need;
   if(balance<0n){missed++;streak=0n;points=missed===1n?last/2n:0n;bonus=0n;consistency=0n;if(required){qualified=cutQualified(oldMaturity);maturity=ordinaryMaturity(qualified);}continue;}
   missed=0n;
   if(need>0n||(qualified===0n&&oldBalance<0n&&earned>0n))qualified++;
   // Maintenance deposit (policy /8): at 10% lifetime contribution, including
   // pre-switch SN82 NOAH, a 1 NOAH-equivalent deposit keeps the streak.
   const anyDeposit=anyDepositFromDay!==null&&maintenanceAt!==null&&day>=maintenanceAt&&day>=BigInt(anyDepositFromDay);
   const aboveLine=maintenanceAt!==null&&day>=maintenanceAt&&earned>0n&&10n*(contributed+noahBefore)>=earned;
   const maintained=aboveLine&&(anyDeposit?credit>0n:credit>=1000000000n);
   if(oldBalance<0n)streak=need>0n&&credit>=need?1n:0n;else if(need>0n)streak=credit>=need||maintained?streak+1n:0n;
   if(required){
    // A real deposit that day: 1 NOAH-equivalent when nothing is due, the full
    // obligation on a catch-up day, otherwise the V2.3 streak test. Prepaid never counts.
    const depositMet=need===0n?(anyDeposit&&aboveLine?credit>0n:credit>=1000000000n):oldBalance<0n?credit>=need:credit>=need||maintained;
    if(commits![Number(day-maintenanceAt!)]===0||!depositMet)qualified=cutQualified(oldMaturity);
   }
   bonus=earned>0n?min(20n*Q,max(0n,80n*Q*contributed/earned-40n*Q)):0n;
   consistency=40n*Q*min(streak,30n)**2n/900n;
   maturity=qualified===0n?0n:100000n+900000n*min(qualified-1n,29n)/29n;
   if(ordinary){const slope=v2_2?800n:160n,floor=80n;bonus=earned>0n?min(40n*Q,max(0n,slope*Q*contributed/earned-floor*Q)):0n;maturity=ordinaryMaturity(qualified);}
   points=((ordinary?20n:40n)*Q+bonus+consistency)*maturity/Q;last=points;
  }
  if(restart===null&&f.evalDay===cutoff&&balances.has(m.uid!))balance=balances.get(m.uid!)!;
  const zeroPay=f.zeroPayUids.has(m.uid!);
  if(excluded.includes(m.uid)||zeroPay){points=0n;last=0n;}
  scores.set(m.uid!,points);
  return {uid:m.uid!,coldkey:m.coldkey,scoreFp:points*1000n,baseFp:points*1000n,payWeightFp:points*1000n,pciFp:earned>0n?contributed*1000000000n/earned:0n,doorOpen:!zeroPay,state:{earned,contributed,balance,streak,qualified,missed,points,last_compliant:last,contribution:bonus,consistency,baseline:(ordinary?20n:40n)*Q,maturity}};
 }).sort((a,b)=>a.uid-b.uid);
 return {schema:ema?'noah-points-output/3':amended?'noah-points-output/2':'noah-points-output/1',...(amended?{receiptDispositions:dispositions}:{}),...(ema?{pricingReferences:input.pointsPricing,pricingBoundary:input.pointsPricingBoundary}:{}),policy:maintenanceDay!==null&&f.evalDay>=BigInt(maintenanceDay)?'noah-points-204040-90d-no-pool/8':obligationDay!==null&&f.evalDay>=BigInt(obligationDay)?'noah-points-204040-90d-no-pool/7':switchDay!==null&&f.evalDay>=BigInt(switchDay)?'noah-points-204040-90d-no-pool/6':ordinary?'noah-points-204040-90d-no-pool/5':ema?'noah-points-402040-30d/4':amended?'noah-points-402040-30d/3':'noah-points-402040-30d/2',fixture:f.name,evalDay:Number(f.evalDay),miners,weightsU16:Object.fromEntries(quantizeWeights(scores).weights)};
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href){
 try{process.stdout.write(canonicalJson(evaluatePoints(readFileSync(process.argv[2],'utf8'))));}
 catch(e){console.error(String(e));process.exitCode=1;}
}
