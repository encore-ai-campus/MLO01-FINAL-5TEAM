(() => {
  const enabled=!!document.querySelector('meta[name="photo-search"]');
  const desk = window.Deskroom;
  if (!desk || !document.body.dataset.context || document.body.dataset.replayRunId) return;
  const launch = document.createElement('button');
  const poses={hello:'01-hello',search:'02-search',camera:'03-camera',done:'04-recommend',empty:'05-empty'};
  function mascot(pose){
    const img=new Image();
    img.alt='';img.className='ch-cat';img.dataset.pose=pose;
    img.src='/static/mascot/'+poses[pose]+'.png';
    return img;
  }
  launch.type='button'; launch.id='chat-launch'; launch.textContent='쇼핑 도우미';
  launch.setAttribute('aria-expanded','false');
  launch.prepend(mascot('hello'));
  document.body.append(launch);
  const price = value => Number(value).toLocaleString('en-US',{style:'currency',currency:'USD'});
  const panel=document.createElement('section');
  panel.id='shopping-chat';
  panel.hidden=true;
  panel.setAttribute('aria-label','쇼핑 도우미');
  panel.innerHTML='<div class="ch-top"><b>쇼핑 도우미</b><button class="ch-new">새 대화</button><button class="ch-close" aria-label="대화 닫기">닫기</button></div>'+
    '<div class="ch-log" role="log" aria-live="polite"></div><div class="ch-tips"></div>'+
    '<form class="ch-input"><input maxlength="350" autocomplete="off" aria-label="상품 질문" placeholder="원하는 상품을 알려 주세요"><button aria-label="보내기">↑</button></form>';
  document.body.append(panel);
  const find=s=>panel.querySelector(s);
  const log=find('.ch-log'), input=find('input'), tips=find('.ch-tips'), form=find('form');
  let busy=false, photoId=null;
  const mode=node(panel,'div','ch-photo-mode');
  mode.hidden=true;
  panel.insertBefore(mode,form);
  const caption=node(mode,'span','','사진 조건');
  caption.setAttribute('role','status');
  const leave=node(mode,'button','','사진 검색 종료 ×');
  leave.type='button';
  function exitPhoto(){
    photoId=null;mode.hidden=true;choices([]);
    input.placeholder='원하는 상품을 알려 주세요';
  }
  leave.onclick=()=>{
    if(busy)return;
    exitPhoto();node(log,'p','','사진 검색을 종료했어요.');log.scrollTop=log.scrollHeight;input.focus();
  };
  launch.setAttribute('aria-controls',panel.id);
  launch.onclick=()=>window.openShoppingChat();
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
    exitPhoto();log.replaceChildren();
    const b=node(log,'div','ch-hello');
    b.append(mascot('hello'));
    node(b,'small','','LOUPANG  /  SHOPPING GUIDE');
    node(b,'h2','','어떤 상품을 찾으세요?');
    node(b,'p','','상품 종류와 원하는 기능, 예산을 알려 주세요.');
    if(enabled){
    const choose=node(b,'button','ch-choose','사진으로 비슷한 상품 찾기');
    choose.prepend(mascot('camera'));
    choose.type='button';choose.onclick=()=>camera.click();
    node(b,'p','ch-note','JPG · PNG · WebP / 최대 5MB · 선택하면 바로 검색해요.');
    }
    choices(['방수 운동화 100달러 이하','여행 추천','가방 낮은 가격순']);
  }
  function hide(){
    panel.hidden=true; launch.style.display=''; launch.setAttribute('aria-expanded','false');
    launch.focus({preventScroll:true});
  }
  window.openShoppingChat=()=>{
    if(!log.hasChildNodes())welcome();
    panel.hidden=false; launch.style.display='none';launch.setAttribute('aria-expanded','true');
    input.focus({preventScroll:true});
  };
  find('.ch-close').textContent='×';
  find('.ch-close').onclick=hide;
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!panel.hidden)hide()});
  async function post(question,reset=false,photo=null){
    const {getCsrfToken,requestJson,queueScopeCurrent}=desk;
    if(!queueScopeCurrent()) throw Error();
    const refine=!reset&&!photo&&photoId;
    const deadline=performance.now()+((photo||refine)?10000:4900);
    let timer, point;
    try {
      point=reset ? {pending:false,last_action_position:null} : await Promise.race([
        desk.chatCheckpoint?.(),
        new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error()),deadline-performance.now())})
      ]);
    } finally { clearTimeout(timer); }
    if(!point || point.pending) throw Object.assign(Error(), {status:409});
    const remaining=Math.floor(deadline-performance.now());
    if(remaining<=0)throw Error();
    return requestJson((photo||refine) ? '/api/chat/photo/' : '/api/chat/',{
      method:'POST',headers:{'Content-Type':photo ? photo.type : 'application/json','X-CSRFToken':getCsrfToken(),
        'X-Recommendation-Context':document.body.dataset.context,
        'X-Action-Checkpoint':JSON.stringify({pending:false,last_action_position:point.last_action_position})},
      body:photo || JSON.stringify(reset?{reset:true}:refine?{photo_id:photoId,question}:{question})
    },remaining);
  }
  find('.ch-new').onclick=async()=>{
    if(busy)return;
    busy=true;
    try { await post('',true);input.value='';welcome();input.focus(); }
    catch { node(log,'p','','대화를 초기화하지 못했어요. 다시 시도해 주세요.'); }
    finally { busy=false; }
  };
  const picker=node(panel,'input','ch-file');
  picker.type='file';picker.accept='image/jpeg,image/png,image/webp';picker.hidden=true;
  const camera=node(form,'button','ch-camera');
  camera.type='button'; camera.setAttribute('aria-label','사진으로 검색');
  camera.title='사진으로 검색 · JPG, PNG, WebP 최대 5MB';
  camera.innerHTML='<svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M3 6h4l2-3h6l2 3h4a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1Z"/><circle cx="12" cy="13" r="4"/></svg>';
  if(enabled)form.prepend(camera);
  camera.onclick=()=>{if(!busy)picker.click()};
  picker.onchange=()=>{
    const photo=picker.files[0];picker.value='';
    if(photo&&!busy)ask('',photo);
  };
  async function ask(q,photo=null){
    if(busy||(!photo&&!q.trim()))return;
    if(photo && (!picker.accept.split(',').includes(photo.type)||photo.size>5242880)){
      node(log,'p','', '5MB 이하 JPG, PNG, WebP 사진을 선택해 주세요.');
      log.scrollTop=log.scrollHeight;return;
    }
    busy=true;if(!photo)input.value='';camera.disabled=form.querySelector('[aria-label=보내기]').disabled=true;
    const question=node(log,'div','ch-question',photo?'사진으로 검색':q.trim());
    log.querySelector('.ch-hello')?.remove();
    const answer=node(log,'div','ch-answer ch-wait');
    const byImage=photo||photoId;
    answer.append(mascot(byImage?'camera':'search'));
    node(answer,'strong','',byImage?'사진과 비슷한 상품을 찾고 있어요':'조건에 맞는 상품을 찾고 있어요');
    node(answer,'span','ch-dots','•••');
    log.scrollTop=log.scrollHeight;
    try{
      const response=await post(q.trim(),false,photo);
      if(photo){
        const preview=node(question,'img','ch-preview');
        preview.alt='검색한 사진';
        const url=URL.createObjectURL(photo);
        preview.onload=preview.onerror=()=>URL.revokeObjectURL(url);
        preview.src=url;
      }
      if(response.mode==='photo'){
        photoId=response.photo_id;
        mode.hidden=false;
        const active=response.labels;
        caption.textContent=[response.category||'상품',...active].join(' · ');
        input.placeholder=active.length?'예: 파란 포인트로 좁혀줘':'예: 검정 바탕에 파란 포인트';
        response.message=response.ids.length?'비슷한 상품 '+response.ids.length+'개를 찾았어요.':'조건에 맞는 상품이 없어요. 색상이나 가격을 바꿔 보세요.';
        const hasColor=active.some(label=>label.startsWith('주색 '));
        const hasAccent=active.some(label=>label.startsWith('보조색 '));
        const hasPrice=response.labels.some(label=>label.includes('원 '));
        const actions=[hasColor?'주색 해제':'검은색',hasPrice?'가격 해제':'10만원 이하'];
        if(hasAccent)actions.unshift('보조색 해제');
        if(hasColor && hasPrice && !hasAccent)actions.push('조건 초기화');
        choices(actions);
        node(tips,'button','ch-hint','다른 사진 검색').onclick=()=>camera.click();
      }
      answer.textContent='';
      answer.classList.remove('ch-wait');
      const intro=node(answer,'div','ch-result');
      intro.append(mascot(!response.ids.length||response.relaxed?'empty':response.mode==='photo'?'camera':'done'));
      const text=node(intro,'div','');
      node(text,'small','ch-mode',!response.ids.length?'조건을 다시 확인해 주세요':response.relaxed?'가격 조건을 넓혀봤어요':response.mode==='photo'?'사진 검색 결과':'추천 상품 '+response.ids.length+'개');
      if(response.relaxed)node(answer,'strong','','모든 조건에 맞는 상품은 없어요. 아래는 가격 조건만 제외한 결과예요.');
      node(text,'strong','',response.message);
      if(response.labels.length)node(answer,'p','',response.labels.join('  ·  '));
      const list=node(answer,'div','ch-list');
      for(const [index,id] of response.ids.entries()){
        const item=response.products[index];if(!item)continue;
        if(response.mode==='photo'){
          const card=node(list,'a','ch-product');
          card.href='/store/products/'+encodeURIComponent(item.id)+'/';card.onclick=hide;
          const img=node(card,'img','');
          img.alt='';img.src='/api/chat/photo/'+encodeURIComponent(item.id)+'/';
          const details=node(card,'div','');
          node(details,'span','',(index+1)+'. '+item.label);
          node(details,'b','',item.won.toLocaleString('ko-KR')+'원');
          node(details,'small','ch-reason',response.reasons?.[id]);
          node(card,'span','','›');
          continue;
        }
        const link=node(list,'a','ch-product');
        link.href='/store/products/'+encodeURIComponent(item.id)+'/';link.onclick=hide;
        window.shopDisplay?.picture(link,item.id);
        const info=node(link,'div','');node(info,'span','',(index+1)+'. '+[item.brand,item.label].filter(Boolean).join(' · '));node(info,'b','',window.shopDisplay && item.price != null ? window.shopDisplay.won(item.price) : price(item.price));
        node(info,'small','ch-reason',response.reasons?.[id]);
        node(link,'span','','›');
      }
      if(response.mode!=='photo'&&response.ids.length)choices(['그중에 싼 순','가격은 상관없어','비싼 순']);
    }catch(error){
      answer.classList.remove('ch-wait');
      if(!photo&&!photoId&&[400,422].includes(error.status)){
        answer.textContent='질문을 350자 이내로 다시 입력해 주세요.';
        if(!input.value)input.value=q;
        return;
      }
      if(error.status===410){exitPhoto();answer.textContent='사진 검색이 만료됐어요. 사진을 다시 선택해 주세요.';return;}
      if(error.status===422){answer.textContent='주색·보조색과 가격을 확인해 주세요. 예: 검정 바탕에 파란 포인트';return;}
      answer.textContent=({400:'사진을 읽을 수 없어요. 다른 사진을 선택해 주세요.',403:'화면을 새로고침하고 다시 시도해 주세요.',413:'5MB 이하 사진을 선택해 주세요.',415:'JPG, PNG, WebP 사진만 가능해요.',429:'다른 사진을 분석 중이에요. 잠시 후 다시 시도해 주세요.'})[error.status] || (error.status===409?'행동을 반영하고 있어요. 잠시 후 다시 질문해 주세요.':'연결이 지연됐어요. 잠시 후 다시 질문해 주세요.');}
    finally{
      if(!answer.querySelector('.ch-cat'))answer.prepend(mascot('empty'));
      busy=false;camera.disabled=form.querySelector('[aria-label=보내기]').disabled=false;
      log.scrollTop=answer.getBoundingClientRect().top-log.getBoundingClientRect().top+log.scrollTop-(photo?105:64);
    }
  }
  form.addEventListener('submit',e=>{e.preventDefault();e.stopPropagation();ask(input.value)});
})();
