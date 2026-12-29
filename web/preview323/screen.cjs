const {chromium}=require('playwright'),fs=require('fs');
(async()=>{
 const b=await chromium.launch({channel:'chrome',headless:true});
 const page=await b.newPage({viewport:{width:1440,height:950}});
 const errors=[],results=[];
 page.on('pageerror',e=>errors.push(e.message));
 try{
 await page.goto('http://127.0.0.1:18326/',{waitUntil:'domcontentloaded'});
 await page.locator('.float').click();
 async function ask(q,min,max){
   let t=Date.now();
   const r=page.waitForResponse(r=>r.url().endsWith('/api/chat')&&r.request().postDataJSON().question===q);
   await page.locator('.ch-input input').fill(q);await page.locator('.ch-input input').press('Enter');
   const data=await (await r).json();
   await page.waitForFunction(()=>!document.querySelector('.ch-input button').disabled);
   const list=page.locator('.ch-answer').last();
   const count=await list.locator('.ch-product').count();
   const row={q,count,mode:data.mode,message:data.message,elapsed:Date.now()-t,relaxed:data.relaxed,ids:data.ids};
   console.log(q,count,data.mode,row.elapsed);
   if(count!==data.ids.length||count<min||count>max||row.elapsed>=5000)throw Error(JSON.stringify(row));
   if(count && await list.locator('.ch-reason').count()!=count)throw Error('reason');
   results.push(row);return row;
 }
 await ask('여행 추천',12,12);
 const a=await ask('물에 강한 운동화',10,10);
 await page.waitForTimeout(350);
 await page.screenshot({path:process.env.CHAT_LOG_DIR+'/screen.png'});
 const b1=await ask('그중에 싼 순',10,10);
 if(b1.ids.some(id=>!a.ids.includes(id)))throw Error('scope');
 if(new Set(b1.ids).size!==10)throw Error('duplicates');
 await ask('1번과 2번 비교',2,2);
 await ask('삼성 냉장고 1000달러 이하',1,10);
 await ask('삼성 말고 LG로',1,10);
 await ask('가격은 상관없어',1,10);
 const cheap=await ask('가방 1달러 이하',1,10);
 if(!cheap.relaxed)throw Error('relax');
 await ask('1번과 2번보다 싼 거',0,0);
 await ask('100 이상 50 이하',0,0);
 await ask('방수 냉장고',0,0);
 await ask('미지의 브랜드',0,0);
 await ask('우주여행용품 말고',0,0);
 await ask('우주용품 추천',0,0);
 await page.locator('.ch-new').click();
 await page.waitForFunction(()=>!document.querySelector('.ch-answer'));
 await ask('그중에 싼 순',0,0);
 await page.evaluate(()=>sessionStorage.setItem('chat323','0'.repeat(36)));
 await page.reload({waitUntil:'domcontentloaded'});
 await page.locator('.float').click();
 const missing=await ask('아까 본 것보다 싼 거',0,0);
 if(!missing.message.includes('가격 정보'))throw Error(missing.message);
 if(errors.length)throw Error(errors.join(', '));
 fs.writeFileSync(process.env.CHAT_LOG_DIR+'/screen.json', JSON.stringify({results,errors},null,2));
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
