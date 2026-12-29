(() => {
  let transition;
  window.switchShopTheme = event => {
    if (transition) return;
    const button = event.target.closest('button');
    const rect = button.getBoundingClientRect();
    const x = rect.left + rect.width/2, y = rect.top + rect.height/2;
    const apply = () => {
      store.dark = !store.dark;
      document.documentElement.classList.toggle('dark', store.dark);
      const text = store.dark ? '라이트 모드' : '다크 모드';
      button.innerHTML = ic(store.dark?'sun':'moon');
      button.title = text;
      button.setAttribute('aria-label',text);
      save();
    };
    if (!document.startViewTransition || matchMedia('(prefers-reduced-motion: reduce)').matches) return apply();
    const radius = Math.hypot(Math.max(x,innerWidth-x),Math.max(y,innerHeight-y));
    const root = document.documentElement;
    root.style.setProperty('--origin', x+'px '+y+'px');
    root.style.setProperty('--reach', radius+'px');
    transition = document.startViewTransition(apply);
    transition.finished.finally(() => {transition=null});
  };
  const panel=document.createElement('section');
  panel.id='shopping-chat';
  panel.hidden=true;
  panel.setAttribute('aria-label','쇼핑 도우미');
  panel.innerHTML='<div class="ch-top"><b>'+ic('spark')+'쇼핑 도우미</b><button class="ch-new">새 대화</button><button class="ch-close" aria-label="대화 닫기">'+ic('close')+'</button></div>'+
    '<div class="ch-log" role="log" aria-live="polite"></div><div class="ch-tips"></div>'+
    '<form class="ch-input"><input maxlength="350" autocomplete="off" aria-label="상품 질문" placeholder="원하는 상품을 알려 주세요"><button aria-label="보내기">↑</button></form>';
  document.body.append(panel);
  const find=s=>panel.querySelector(s);
  const log=find('.ch-log'), input=find('input'), tips=find('.ch-tips'), form=find('form');
  const launch=$('.float');
  launch.setAttribute('aria-controls',panel.id);
  let session=sessionStorage.getItem('chat323')||crypto.randomUUID(), busy=false;
  sessionStorage.setItem('chat323',session);
  function track(){
    const view=location.hash.match(/^#product\/(\d+)$/)?.[1];
    if(view)post('',false,view).catch(()=>{});
  }
  window.addEventListener('hashchange',track);
  queueMicrotask(track);
  function node(parent,tag,cls,text){
    const n=document.createElement(tag);
    n.className=cls;
    n.textContent=text||'';
    parent.append(n);
    return n;
  }
  function choices(values){
    tips.replaceChildren();
    for (const v of values) node(tips,'button','ch-hint',v).onclick=()=>ask(v);
  }
  function welcome(){
    log.replaceChildren();
    const b=node(log,'div','ch-hello');
    node(b,'small','','LOUPANG  /  SHOPPING GUIDE');
    node(b,'h2','','어떤 상품을 찾으세요?');
    node(b,'p','','상품 종류, 원하는 기능, 달러 예산을 알려 주세요. 조건에 맞는 상품을 찾아드릴게요.');
    choices(['방수 운동화 100달러 이하','여행 추천','가방 낮은 가격순']);
  }
  function hide(){
    panel.hidden=true; launch.style.display=''; launch.setAttribute('aria-expanded','false');
    launch.focus({preventScroll:true});
  }
  window.openShoppingChat=()=>{
    panel.hidden=false; launch.style.display='none';launch.setAttribute('aria-expanded','true');
    input.focus({preventScroll:true});
  };
  find('.ch-close').onclick=hide;
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!panel.hidden)hide()});
  async function post(question,reset=false,view=null){
    if(window.Deskroom && document.body.dataset.context){
      if(view)return; // The store already records product views.
      const {getCsrfToken,requestJson,behavior,queueScopeCurrent}=window.Deskroom;
      const pending=!reset && (!queueScopeCurrent() || (await behavior.queueState()).pending>0);
      const mark=performance.getEntriesByName('rec.home.reflection').at(-1);
      const position=mark?.detail?.status==='applied'?mark.detail.position:null;
      return requestJson('/api/chat/',{
        method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':getCsrfToken(),
        'X-Recommendation-Context':document.body.dataset.context,
        'X-Action-Checkpoint':JSON.stringify({pending,last_action_position:position})},
        body:JSON.stringify(reset?{reset:true}:{question})
      },5000);
    }
    const response=await fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({session,question,reset,view}),signal:AbortSignal.timeout(5000)});
    if(!response.ok)throw Error();
    return response.json();
  }
  find('.ch-new').onclick=async()=>{
    if(busy)return;
    await post('',true);
    session=crypto.randomUUID();sessionStorage.setItem('chat323',session);input.value='';welcome();input.focus();
  };
  async function ask(q){
    if(busy||!q.trim())return;
    busy=true;input.value='';form.querySelector('button').disabled=true;
    node(log,'div','ch-question',q.trim());
    const answer=node(log,'div','ch-answer','상품을 찾고 있어요…');
    log.scrollTop=log.scrollHeight;
    try{
      const response=await post(q.trim());
      answer.textContent='';
      node(answer,'small','ch-mode',({model:'모델 해석',fallback:'로컬 검색으로 전환',local:'로컬 검색',clarify:'조건 확인'})[response.mode]);
      if(response.relaxed)node(answer,'strong','','모든 조건에 맞는 상품은 없어요. 아래는 가격 조건만 제외한 결과예요.');
      node(answer,'strong','',response.message);
      if(response.labels.length)node(answer,'p','',response.labels.join('  ·  '));
      const list=node(answer,'div','ch-list');
      for(const [index,id] of response.ids.entries()){
        const item=get(id);if(!item)continue;
        const link=node(list,'a','ch-product');
        link.href='#product/'+item.id;link.onclick=hide;
        const picture=node(link,'img','');picture.loading='lazy';picture.alt='';picture.src='products/'+item.id+'.png';
        const info=node(link,'div','');node(info,'span','',(index+1)+'. '+[item.brand,item.label].filter(Boolean).join(' · '));node(info,'b','',price(item.price));
        node(info,'small','ch-reason',response.reasons?.[id]);
        node(link,'span','','›');
      }
      if(response.ids.length)choices(['그중에 싼 순','가격은 상관없어','비싼 순']);
    }catch{answer.textContent='연결이 지연됐어요. 잠시 후 다시 질문해 주세요.'}
    finally{
      busy=false;form.querySelector('button').disabled=false;
      log.scrollTop=answer.getBoundingClientRect().top-log.getBoundingClientRect().top+log.scrollTop-64;
    }
  }
  form.addEventListener('submit',e=>{e.preventDefault();e.stopPropagation();ask(input.value)});
  welcome();
})();
