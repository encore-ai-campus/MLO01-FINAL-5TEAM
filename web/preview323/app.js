'use strict'
const $=s=>document.querySelector(s), main=$('main'), dlg=$('dialog')
const icons={search:'M20.5 20.5 16 16 M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0',heart:'M12 21 3.8 13C-2 6 6-1 12 6 18-1 26 6 20.2 13Z',bag:'M4 7H20L21 21H3ZM8 9V6a4 4 0 0 1 8 0v3',moon:'M20.8 14.2A9 9 0 0 1 9.8 3.1 9.1 9.1 0 1 0 20.8 14.2Z',sun:'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0M12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4',menu:'M3 5H21M3 12H21M3 19H21',clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l4 2',right:'m9 5 7 7-7 7',left:'m15 5-7 7 7 7',arrow:'M3 12h18m-7-7 7 7-7 7',plus:'M5 12h14M12 5v14',minus:'M5 12h14',close:'M5 5l14 14m0-14L5 19',spark:'M10 3q0 8 8 9-8 1-8 9-1-8-8-9 7-1 8-9ZM19 2v6m-3-3h6M19 16v5m-2.5-2.5h5'}
const ic=k=>'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+icons[k]+'"/></svg>'
const btn=(act,k,title,cls='')=>'<button class="'+cls+'" data-a="'+act+'" aria-label="'+title+'" title="'+title+'">'+ic(k)+'</button>'
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const groups=['전체 상품','디지털','패션·뷰티','가전·주방','가구·인테리어','라이프']
const get=id=>catalog.find(x=>x.id===id), img=(x,lazy=true)=>'<img '+(lazy?'loading="lazy"':'')+' src="products/'+x.id+'.png" alt="'+x.label+'">'
const price=v=>'$'+Number(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})
const money=x=>'<b class="price">'+price(x)+'</b>'
const picks=[30,1,12,0,34,16,7,32,27,3,37,13,52,55,8,15,59,11,20,31].map(i=>catalog[i])
const heroData=[[11,'THE SNEAKER EDIT','가볍게 내딛는<br>새로운 일상','산뜻한 한 걸음을 위한 스니커즈 컬렉션','스니커즈 보러가기'],[55,'SOUND EDIT','나만의 리듬을<br>찾는 시간','작은 이어버드부터 포근한 오버이어까지','헤드폰 보러가기'],[4,'LIVING EDIT','머물고 싶은<br>나만의 공간','편안한 휴식을 완성하는 라운지의자','의자 보러가기']]
let slide=0,qty=1,timer,mode='home',val='',page=1,order='',lastOrder=[],store={likes:[],recent:[],cart:{},dark:false}
try{Object.assign(store,JSON.parse(localStorage.getItem('loupang_studio_1')))}catch{}
function save(){try{localStorage.setItem('loupang_studio_1',JSON.stringify(store))}catch{}}
function toast(msg){clearTimeout(timer);$('#toast').textContent=msg;$('#toast').className='show';timer=setTimeout(()=>$('#toast').className='',1900)}
const url=(path,v='',n=1,o='')=>'#'+path+'/'+encodeURIComponent(v)+'/'+n+'/'+o
function navigate(link){if(dlg.open)dlg.close();if(location.hash===link)render();else location.hash=link}
const search=(q='',hint='상품명, 카테고리, 상품 ID 검색')=>'<form class="search"><input type="search" name="q" aria-label="상품 검색" maxlength="80" placeholder="'+hint+'" value="'+esc(q)+'"><button aria-label="검색">'+ic('search')+'</button></form>'
function head(){
 document.documentElement.classList.toggle('dark',store.dark)
 const count=Object.values(store.cart).reduce((s,n)=>s+n,0)
 $('header').innerHTML='<div class="wrap"><div class="top"><a href="#home"><img class="logo" src="logo.png" alt="LOUPANG 홈"></a>'+search(mode==='find'?val:'')+'<div class="actions">'+btn('theme',store.dark?'sun':'moon',store.dark?'라이트 모드':'다크 모드')+'<a href="#likes" aria-label="찜한 상품" title="찜한 상품">'+ic('heart')+'</a><a href="#cart" aria-label="장바구니" title="장바구니">'+ic('bag')+(count?'<span class="count">'+count+'</span>':'')+'</a></div></div><nav class="nav"><button class="menu" data-a="menu">'+ic('menu')+'카테고리</button><a class="'+(mode==='home'?'on':'')+'" href="#home">홈</a>'+groups.map((g,i)=>'<a class="'+(mode==='group'&&+val===i?'on':'')+'" href="'+url('group',i)+'">'+g+'</a>').join('')+'<a href="#picks" class="hot">에디터 픽</a><a class="right" href="#recent">'+ic('clock')+'최근 본 상품</a></nav></div>'
}
const like=x=>btn('love:'+x.id,'heart',store.likes.includes(x.id)?'찜 해제':'찜하기','like'+(store.likes.includes(x.id)?' loved':''))
const tile=x=>'<article class="tile"><a href="#product/'+x.id+'"><div class="pic">'+img(x)+'</div><small>'+x.category_display+'</small><h3 title="'+x.label+'">'+x.label+'</h3>'+money(x.price)+'</a>'+like(x)+'</article>'
const grid=xs=>'<div class="grid">'+xs.map(tile).join('')+'</div>'
const empty=s=>'<div class="empty">'+s+'<a class="solid" href="#group/0">전체 상품 보기</a></div>'
const bar=(s,l)=>'<div class="bar"><h2>'+s+'</h2>'+(l?'<a href="'+l+'">전체보기 '+ic('right')+'</a>':'')+'</div>'
function showHero(){
 const [i,k,h,p,c]=heroData[slide],x=catalog[i]
 const hero=$('.hero');hero.className='hero s'+slide
 hero.innerHTML='<div class="visual">'+img(x,false)+'</div><div class="copy"><div class="eyebrow">'+k+'</div><h1>'+h+'</h1><p>'+p+'</p><a class="cta" href="'+url('cat',x.category_display)+'">'+c+ic('arrow')+'</a></div><a class="tag" href="#product/'+x.id+'">'+ic('plus')+x.label+'</a><div class="control">0'+(slide+1)+'<i><u style="width:'+((slide+1)*100/3)+'%"></u></i>03 '+btn('prev','left','이전 기획전')+btn('next','right','다음 기획전')+'</div>'
}
function home(){
 main.innerHTML='<section class="hero"></section><section class="cats">'+[56,30,32,6,15,12,3,34,8].map(i=>catalog[i]).map(x=>'<a href="'+url('cat',x.category_display)+'"><span>'+img(x,false)+'</span>'+x.category_display+'</a>').join('')+'<a href="#group/0"><span><svg viewBox="0 0 24 24" style="width:32px;height:32px;stroke:#24483c;fill:none;stroke-width:1.5"><rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/></svg></span>전체보기</a></section>'+bar('오늘의 에디터 픽','#picks')+grid(picks.slice(0,10))+(store.recent.length?bar('최근 본 상품','#recent')+grid(store.recent.slice(0,5).map(get)):'')+bar('가방 속 데일리 아이템',url('group',2))+grid([16,31,13,17,7].map(i=>catalog[i]))+bar('나만의 홈 오피스',url('group',1))+grid([48,14,36,55,10].map(i=>catalog[i]))
 showHero()
}
function chips(dep){
 return '<div class="chips">'+[...new Set(catalog.filter(x=>!dep||x.dep===dep).map(x=>x.category_display))].map(c=>'<a class="chip '+(val===c?'on':'')+'" href="'+url('cat',c)+'">'+c+'</a>').join('')+'</div>'
}
function list(){
 let items=[],title='',cats=''
 if(mode==='cat'){items=catalog.filter(x=>x.category_display===val);title=val;cats=chips(items[0]?.dep)}
 if(mode==='group'){items=catalog.filter(x=>!+val||x.dep===+val);title=groups[+val];cats=chips(+val)}
 if(mode==='picks'){items=picks.slice();title='오늘의 에디터 픽'}
 if(mode==='likes'){items=store.likes.map(get);title='찜한 상품'}
 if(mode==='recent'){items=store.recent.map(get);title='최근 본 상품'}
 if(mode==='find'){
 const limit=val.match(/\$?([0-9.]+)\s*(?:달러)?\s*(이하|미만|이상)/)
 const terms=val.replace(limit?.[0]||'','').toLowerCase().trim().split(/\s+/)
 items=catalog.filter(x=>terms.every(t=>(x.id+' '+x.label+' '+x.category_display+' '+x.attrs).toLowerCase().includes(t))&&(!limit||(limit[2]==='이상'?+x.price>=+limit[1]:limit[2]==='이하'?+x.price<=+limit[1]:+x.price<+limit[1])))
 title='“'+val+'” 검색 결과'
 }
 if(order)items.sort((a,b)=>(a.price-b.price)*(order==='high'?-1:1))
 const total=Math.max(1,Math.ceil(items.length/20));page=Math.min(total,page)
 let links=''
 for(let n=1;n<=total;n++)if(Math.abs(n-page)<=2||n===1||n===total)links+='<a class="'+(n===page?'on':'')+'" href="'+url(mode,val,n,order)+'">'+n+'</a>';else if(Math.abs(n-page)===3)links+='…'
 main.innerHTML='<div class="bar"><h2>'+esc(title)+' <small>'+items.length+'</small></h2><select aria-label="상품 정렬" id="sort"><option value="">기본순</option><option value="low">낮은 가격순</option><option value="high">높은 가격순</option></select></div>'+cats+(items.length?grid(items.slice((page-1)*20,page*20))+(total>1?'<nav class="pages">'+links+'</nav>':''):empty(mode==='likes'?'하트를 눌러 마음에 드는 상품을 모아보세요.':mode==='recent'?'아직 본 상품이 없어요.':'조건에 맞는 상품이 없어요.'))
 $('#sort').value=order;$('#sort').onchange=e=>navigate(url(mode,val,1,e.target.value))
}
function step(id,n){return '<div class="qty">'+btn('dec:'+id,'minus','수량 줄이기')+n+btn('inc:'+id,'plus','수량 늘리기')+'</div>'}
function detail(){
 const x=get(val);if(!x){main.innerHTML=empty('상품을 찾지 못했어요.');return}
 store.recent=[val,...store.recent.filter(v=>v!==val)].slice(0,30);save()
 main.innerHTML='<div class="crumb"><a href="#home">홈</a>　/　<a href="'+url('group',x.dep)+'">'+groups[x.dep]+'</a>　/　<a href="'+url('cat',x.category_display)+'">'+x.category_display+'</a></div><section class="detail"><div class="pic">'+img(x,false)+like(x)+'</div><div><small>상품번호 '+x.id+'</small><h1>'+x.label+'</h1>'+money(x.price)+'<dl>'+x.attrs.split(', ').map(v=>'<dt>'+v.split(': ')[0]+'</dt><dd>'+v.split(': ')[1]+'</dd>').join('')+'</dl><div class="row">'+step(val,qty)+money(x.price*qty)+'</div><div class="buy"><button class="outline" data-a="add">장바구니 담기</button><button class="solid" data-a="buy">바로 구매</button></div><small>시연용 상품으로 실제 결제 및 배송은 진행되지 않습니다.</small></div></section>'+bar('같은 카테고리의 다른 상품',url('cat',x.category_display))+grid(catalog.filter(v=>v.category_display===x.category_display&&v!==x).slice(0,5))
}
function lines(entries,edit){
 return entries.map(([id,n])=>{let x=get(id);return '<div class="line"><a class="pic" href="#product/'+id+'">'+img(x)+'</a><div class="info"><a href="#product/'+id+'">'+x.label+'</a><p class="dim">'+price(x.price)+'</p></div>'+(edit?step(id,n):n+'개')+money(n*x.price)+(edit?btn('remove:'+id,'close','상품 삭제'):'')+'</div>'}).join('')+'<div class="row total"><h3>합계</h3>'+money(entries.reduce((v,[id,n])=>v+n*get(id).price,0))+'</div>'
}
function cart(){const entries=Object.entries(store.cart);main.innerHTML=bar('장바구니')+(entries.length?lines(entries,true)+'<div class="row"><a href="#group/0">쇼핑 계속하기</a><button class="solid" data-a="checkout">주문하기</button></div>':empty('장바구니가 비어 있어요.'))}
function popup(title,content){dlg.innerHTML='<div class="row"><h2>'+title+'</h2>'+btn('close','close','닫기')+'</div>'+content;dlg.showModal()}
function render(){
 dlg.close()
 let [key,v,n,o]=location.hash.slice(1).split('/');mode=key||'home';val=decodeURIComponent(v||'');page=Math.max(1,parseInt(n)||1);order=o||'';qty=1
 head()
 if(mode==='home')home();else if(mode==='product')detail();else if(mode==='cart')cart();else if(mode==='done')main.innerHTML=bar('시연 주문 완료')+'<p class="dim">실제 결제 및 배송이 없는 로컬 주문입니다.</p>'+lines(lastOrder,false)+'<a href="#home" class="solid">홈으로</a>';else list()
 window.scrollTo(0,0)
}
document.addEventListener('submit',e=>{e.preventDefault();const q=e.target.elements.q.value.trim();navigate(q?url('find',q):url('group',0))})
document.addEventListener('click',e=>{
 const el=e.target.closest('[data-a]');if(!el){if(e.target===dlg||e.target.closest('a'))dlg.close();return}
 const [a,id]=el.dataset.a.split(':')
 if(a==='theme')window.switchShopTheme(e)
 if(a==='menu')popup('카테고리',groups.slice(1).map((g,i)=>'<h3><a href="'+url('group',i+1)+'">'+g+ic('right')+'</a></h3>'+chips(i+1)).join(''))
 if(a==='help')window.openShoppingChat()
 if(a==='close')dlg.close()
 if(a==='prev'||a==='next'){slide=(slide+(a==='prev'?2:1))%3;showHero()}
 if(a==='love'){const liked=store.likes.includes(id);store.likes=liked?store.likes.filter(v=>v!==id):[id,...store.likes];toast(liked?'찜을 해제했어요':'찜한 상품에 추가했어요');if(mode==='likes')list();else document.querySelectorAll('[data-a="love:'+id+'"]').forEach(b=>b.outerHTML=like(get(id)))}
 if(a==='inc'||a==='dec'){const change=n=>Math.min(99,Math.max(1,n+(a==='inc'?1:-1)));if(mode==='product'){qty=change(qty);detail()}else{store.cart[id]=change(store.cart[id]);head();cart()}}
 if(a==='add'){store.cart[val]=Math.min(99,(store.cart[val]||0)+qty);head();toast('장바구니에 담았어요')}
 if(a==='remove'){delete store.cart[id];cart();head()}
 if(a==='buy'||a==='checkout'){lastOrder=a==='buy'?[[val,qty]]:Object.entries(store.cart);popup('주문 확인',lines(lastOrder,false)+'<p class="dim">실제 결제 및 배송 없이 주문을 체험합니다.</p><br><button class="solid" data-a="confirm">시연 주문 확정</button>')}
 if(a==='confirm'){if(mode==='cart')store.cart={};navigate('#done')}
 save()
})
$('aside').innerHTML='<button class="float" aria-label="쇼핑 도우미" data-a="help">'+ic('spark')+'<span>쇼핑 도우미</span></button>'
window.addEventListener('hashchange',render);render()
