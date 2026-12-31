"use strict";

// 상품 표시용 분류만 사용하며 추천 순서와 원본 상품 데이터는 건드리지 않는다.
(() => {
  const colors = {
    samsung: 213, apple: 239, xiaomi: 25, oppo: 160, huawei: 353, meizu: 194,
    lg: 342, sony: 218, philips: 197, bosch: 167, casio: 227, acer: 98,
  };

  function hash(text) {
    let n = 0;
    for (const ch of text) n = (31 * n + ch.codePointAt(0)) >>> 0;
    return n;
  }

  // 200 × 200 벡터 도안. 상품명은 도안 선택에만 사용하고 SVG에는 넣지 않는다.
  // 같은 상품이 한 화면에 반복될 수 있어 카드마다 도료와 패턴의 ID를 분리한다.
  let drawingNumber = 0;

  function drawVector(category, brand, seed, title, heroAngle) {
    const ns = "lp-v" + (++drawingNumber) + "-";
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 200 200");
    svg.setAttribute("focusable", "false");
    const model = document.createElement("span");
    model.className = "lp-model lp-illustration";
    model.append(svg);
    const has = pattern => pattern.test(title);
    const pick = values => values[seed % values.length];
    const ink = "#151b26", chalk = "#f6f5ef";
    const materials = new Map();
    let defs = "", art = "";
    function paint(name, contents) {
      const url = "url(#" + ns + name + ")";
      materials.set(url, contents.replace("@id", ns + name));
      return url;
    }
    function gradient(name, stops, dx=1, dy=0) {
      const colors = stops.split(" ");
      const body = colors.map((color,i) => `<stop offset="${i/(colors.length-1)}" stop-color="${color}"/>`).join("");
      return paint(name,`<linearGradient id="@id" x2="${dx}" y2="${dy}">${body}</linearGradient>`);
    }
    function pattern(name, size, body) {
      return paint(name,`<pattern id="@id" width="${size}" height="${size}" patternUnits="userSpaceOnUse">${body}</pattern>`);
    }
    function group(transform, draw) {
      art += '<g transform="' + transform + '">';
      draw();
      art += "</g>";
    }
    function mirror(draw) {
      draw();
      group("translate(200 0) scale(-1 1)",draw);
    }
    function path(d, fill, stroke="none", w=1, opacity=1, dash="none") {
      art += `<path d="${d}" fill="${fill}" stroke="${stroke}" stroke-width="${w}" opacity="${opacity}" stroke-dasharray="${dash}"/>`;
    }
    const seam = (d, color="#fff", width=.9, opacity=.48, dash="none") => path(d,"none",color,width,opacity,dash);
    function rect(x,y,w,h,r,fill,stroke="none",width=1) {
      art += `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${fill}" stroke="${stroke}" stroke-width="${width}"/>`;
    }
    function oval(x,y,w,h,fill,stroke="none",width=1) {
      art += `<ellipse cx="${x}" cy="${y}" rx="${w}" ry="${h}" fill="${fill}" stroke="${stroke}" stroke-width="${width}"/>`;
    }
    const steel = gradient("steel","#414951 #b6bfc7 #fbfcff #a1aab6 #59616b #c9ced6");
    const gold = gradient("brass","#835124 #ffe3a2 #b67732 #fff4bd #956329",1,.35);
    const black = gradient("black","#11131a #454955 #292e36 #0d1016");
    const pearl = gradient("pearl","#fff #edf1f2 #d6dbe1 #b5bdc5",.45,1);
    const sheen = gradient("sheen","#ffffff03 #ffffff46 #ffffff08 #00000032 #ffffff16",1,.26);
    const roll = gradient("fold","#00000004 #00000040 #ffffff22 #00000003",0,1);
    const weave = pattern("weave",3,'<path d="M0 3L3 0" stroke="#fff" stroke-width=".6" opacity=".2"/><path d="M0 0L3 3" stroke="#000" stroke-width=".4" opacity=".22"/>');
    const wood = gradient("oak","#5e3322 #ab6a40 #ca915d #975731 #603924",.12,1);
    const grain = pattern("grain",14,'<path d="M0 2Q6 4 14 2M0 11Q9 9 14 11M0 8H14" stroke="#502c1e" fill="none" opacity=".25"/>');
    const accent = gradient("accent","var(--shine) var(--pigment) var(--shade)",.6,1);
    const textile = gradient("cloth",pick(["#d6cabe #b3a391 #79685d","#839899 #576d70 #314449","#c8a48d #965e41 #522c21","#9fa5af #757d8a #454855"]),.15,1);


    // 동일한 재질과 광원을 공유한다. 작은 반복 무늬는 패턴이나 단일 경로로 그린다.
    const white="#fff", dark="#090e16", smoke="#27313e", cyan="#71ecfa", red="#ef5540";
    const enamel=gradient("enamel","#fefefe #f5f6f9 #dee1e6 #bbc4cd #939ea8",.1,1);
    const satin=gradient("satin","#5e6a79 #eef5fd #a5b0bf #edf1f7 #646e7d",.25,1);
    const rubber=gradient("rubber","#0d121c #343c46 #1d242e #0c1117",.25,1);
    const lacquer=gradient("lacquer","var(--shade) var(--pigment) var(--shine) var(--pigment) var(--shade)",1,.13);
    const casing=has(/화이트|실버/)?pearl:has(/블랙|게이밍|프로/)?black:accent;
    const glass=gradient("smokedGlass","#7294ab #eefbff #96b4c7 #4b647c #cce6f0",.8,1);
    const mesh=pattern("speakerMesh",4,'<path fill="#303947" d="M0 0H4V4H0Z"/><circle cx="2" cy="2.4" r="1.5" fill="#5e6874"/><circle cx="2" cy="2" r="1.48" fill="#070b11"/>');
    const ribs=pattern("ribs",3,'<path stroke="#070d18" stroke-opacity=".57" d="M1 0V3"/><path stroke="#fff" stroke-opacity=".25" d="M2 0V3"/>');
    const radial=(name,stops,x=.45,y=.4)=>paint(name,`<radialGradient id="@id" cx="${x}" cy="${y}" r=".68">${stops.split(" ").map((c,i,a)=>`<stop offset="${i/(a.length-1)}" stop-color="${c}"/>`).join("")}</radialGradient>`);
    const lens=radial("optic","#020712 #111525 #22516b #101624 #07101a #90b3cd #152939");
    const disc=radial("disc","#111a26 #07111d #38414c #111620 #39404c #090d12");
    const repeat=(n,fn)=>{for(let i=0;i<n;i++)fn(i);};
    const at=(x,y,draw,angle=0,scale=1)=>group(`translate(${x} ${y}) rotate(${angle}) scale(${scale})`,draw);
    const rotate=(angle,draw)=>group(`rotate(${angle} 100 100)`,draw);
    const orbit=(n,x,y,fn)=>repeat(n,i=>group(`rotate(${i*360/n} ${x} ${y})`,()=>fn(i)));
    const dot=(x,y,r,fill,stroke="none",w=1)=>oval(x,y,r,r,fill,stroke,w);
    // 가로·세로 직선은 SVG 경계 상자의 한 변이 0이어서 그라데이션이 사라진다.
    // 이런 부품은 선 끝의 반지름까지 포함한 둥근 사각형으로 그린다.
    function bar(d,fill,width=2){
      const line=materials.has(fill) && /^M([-\d.]+) ([-\d.]+)([hvHV])([-\d.]+)$/.exec(d);
      if(!line)return seam(d,fill,width,1);
      const x=Number(line[1]),y=Number(line[2]),axis=line[3],end=Number(line[4]);
      const dx=axis==="h"?end:axis==="H"?end-x:0;
      const dy=axis==="v"?end:axis==="V"?end-y:0;
      const r=width/2;
      rect(x+Math.min(0,dx)-r,y+Math.min(0,dy)-r,Math.abs(dx)+width,Math.abs(dy)+width,r,fill);
    }
    function shell(x,y,w,h,r,fill,edge="#11192788"){
      rect(x,y,w,h,r,fill,edge,.9);
      rect(x+.9,y+.9,w-1.8,h-1.8,r,sheen);
      seam(`M${x+r} ${y+1.6}h${w-2*r}`,white,1,.68);
      seam(`M${x+r} ${y+h-1.5}h${w-r*2}`,dark,1.4,.35);
    }
    function dial(x,y,r,face=black){
      dot(x,y+1,r+1,dark);dot(x,y,r,satin);dot(x,y,r*.79,face,ink,.65);
      seam(`M${x} ${y-r*.6}v${r*.31}`,white,1.4,1);
    }
    function vent(x,y,w,n,step=4){
      let d="";repeat(n,i=>{d+=`M${x} ${y+i*step}h${w}`;});
      group("translate(0 1)",()=>seam(d,white,step*.54,.4));seam(d,dark,step*.54,.86);
    }
    function keys(x,y,cols,rows,dx,dy,fill=black){
      repeat(cols*rows,i=>rect(x+i%cols*dx,y+Math.floor(i/cols)*dy,dx-1.5,dy-1.5,1.6,fill,"#fff4",.65));
    }
    function readout(x,y,w,h){
      rect(x,y,w,h,2,dark,"#778495",.8);
      repeat(4,i=>rect(x+w*(.17+.18*i),y+h*.27,w*.1,h*.45,.7,"none",cyan,.8));
      path(`M${x} ${y}h${w*.6}l${-h*.5} ${h}H${x}Z`,"#ffffff1c");
    }
    function optic(x,y,r){
      dot(x,y,r,black,dark,1.6);dot(x,y,r*.89,disc,satin,1.4);
      dot(x,y,r*.72,lens,ink);dot(x,y,r*.31,"#030818");
      oval(x-r*.23,y-r*.36,r*.25,r*.11,"#c2f8ffc2");dot(x+r*.32,y+r*.3,r*.09,"#759ceb");
    }
    function foot(x,y,w=13){rect(x,y,w,6,2,rubber);rect(x+1,y+2,w-2,1,0,"#687280");}
    function fastener(x,y,r=2.5){dot(x,y,r,satin,ink,.7);bar(`M${x-r*.45} ${y+r*.45}l${r*.9} ${-r*.9}`,ink,.85);}
    function gloss(d){path(d,"#ffffff24");}
    function sparkle(x,y,k=1){
      at(x,y,()=>path("M0 -11Q1 -1 9 0Q1 1 0 11Q-1 1 -9 0Q-1 -1 0 -11",white),10,k);
    }

    function jewelry(){
      const alloy=pick([gold,steel,gradient("rose","#78371e #ed9976 #fff0de #e38b68 #9a4429")]);
      const kind=brand==="lucente"?1:brand==="sokolov"?2:seed%3;
      const jewel=pick(["#668cce","#23a896","#af5175","#786aae","#92bccf"]);
      function stone(x,y,r){
        at(x,y,()=>{
          dot(0,0,32,alloy,"#774832",.5);
          dot(0,0,28,pearl);
          orbit(8,0,0,i=>{
            path("M0 -29L11 -25L6 -14L-7 -14Z",i%2?white:jewel);
            path("M11 -25L21 -20L6 -14Z",i%2?jewel:"#53667f");
            path("M-6 -15L0 0L6 -15Z",i%3?"#eaf8ff":"#8397ae");
          });
          orbit(4,0,0,()=>dot(0,-29,3.1,alloy));
          sparkle(-16,-21,1.35);
        },12,r/32);
      }
      if(kind===0)rotate(-23,()=>{
        oval(100,115,54,61,"none","#663e27",16);
        oval(100,115,54,61,"none",alloy,14);
        oval(100,114,49,57,"none","#fff8",2);
        mirror(()=>{
          path("M41 106Q40 53 66 35L92 54Q61 62 58 105Z",alloy);
          for(let i=0;i<7;i++)dot(49+i*i*.43,96-7*i,3.4,pearl,"#645647",.7);
        });
        stone(100,49,39);sparkle(142,153);
      });
      if(kind===1)mirror(()=>{
        oval(58,46,16,26,"none","#88593e",7);oval(58,45,16,26,"none",alloy,5.5);
        stone(58,68,12);oval(58,87,5,9,"none",alloy,4);
        path("M58 89C49 104 22 128 26 149C33 186 83 186 90 149C94 128 67 104 58 89Z","none",alloy,7);
        stone(58,141,24);sparkle(34,118);
      });
      if(kind===2){
        mirror(()=>{
          const chain="M20 22Q38 73 100 115";
          bar(chain,alloy,5);seam(chain,white,2,.92,"2 4");
          for(let i=0;i<3;i++)dot(65+10*i,86+i*8,4,pearl,alloy,1.5);
        });
        oval(100,114,7,12,"none",alloy,5);
        dot(100,151,33,alloy);dot(100,151,29,ink);
        orbit(20,100,151,()=>dot(100,122,3,pearl,alloy,.8));
        stone(100,151,25);sparkle(125,132);
      }
    }

    function rim(x,y,r){
      at(x,y,()=>{
        dot(0,0,60,steel,ink,1.7);dot(0,0,55,black,pearl,1.8);dot(0,0,44,disc);
        dot(0,0,37,"none","#84909b",6);dot(0,0,32,"none","#555c67",1.6);
        path("M-36 -19Q-24 -41 -12 -35L-12 -22L-26 -8Z",red);
        orbit(5+seed%4,0,0,()=>{
          path("M-7 -5L-14 -53L-7 -54L1 -25L8 -54L13 -52L7 -5Z",satin,ink,1);
          seam("M-10 -52L-3 -19L2 -12",white,1.2,.92);
        });
        dot(0,0,16,steel,ink);orbit(5,0,0,()=>dot(0,-12,2.5,black));
        dot(0,0,7,black,white,.6);path("M-4 2L0 -4L4 2L0 0Z",satin);
      },seed%24,r/60);
    }
    function tire(){
      const alloy=category==="자동차 휠";
      const band=gradient("band",alloy?"#4f5865 #f6f8fe #a3adb7 #495361":"#0a101b #39424d #151c25 #060912",.2,1);
      rotate(-13,()=>{
        oval(81,100,63,83,band,ink);
        path("M80 17H118V183H80Q18 183 18 100T80 17",band);
        if(!alloy){
          for(let j=0;j<3;j++){
            const x=83+j*12;
            seam(`M${x} 18C${x-82} 18 ${x-82} 182 ${x} 182`,dark,3,.9);
            for(let i=-10;i<=10;i++){
              const a=i*.133,px=x-62*Math.cos(a),py=100+82*Math.sin(a);
              const d=`M${px} ${py}l5 ${j===1?-3:3}l6 -1`;
              seam(d,ink,3.3,1);seam(d,"#697383",.75,.82);
            }
          }
        }else for(const x of [83,108])seam(`M${x} 18C${x-84} 18 ${x-84} 182 ${x} 182`,pearl,3,1);
        group("translate(117 100) scale(.8 1)",()=>{
          dot(0,0,83,alloy?satin:disc,ink);
          if(!alloy){
            dot(0,0,79,"none","#56606c",1);dot(0,0,66,"none","#0a0f17",2);
            orbit(36,0,0,i=>seam("M-2 -76L1 -71",i%3?"#616a78":"#060910",2,.7));
            dot(0,0,59,"none","#525866",1);
          }
          rim(0,0,alloy?80:56);
        });
      });
    }

    function watch(){
      const smart=brand==="apple"||brand==="xiaomi", digital=has(/디지털/)||brand==="casio"&&!has(/가죽|메탈|드레스|쿼츠/);
      const link=has(/메탈|실버|골드|오토매틱/),frame=has(/골드/)?gold:steel;
      const band=link?frame:has(/가죽/)?wood:smart?pick([pearl,black,lacquer]):rubber;
      rotate(12,()=>{
        shell(69,8,62,184,13,band);
        if(link)for(const y of [10,23,36,152,165,178]){
          shell(67,y,66,12,2,satin);shell(85,y,30,13,2,frame);
        }else{
          seam("M74 15V184M126 15V184",white,1.4,.55,"3 3");
          repeat(3,i=>dot(100,163+i*10,2.8,dark,"#fff6",.9));
        }
        rect(152,88,13,22,4,frame,ink);vent(157,91,7,5,4);
        if(smart||digital){
          shell(42,37,116,126,smart?31:21,smart?frame:rubber);
          rect(47,42,106,116,smart?27:16,dark,steel,1.5);
          if(digital){
            shell(53,68,94,62,7,gradient("lcd","#809590 #dae8d0 #a7b3a1",.2,1));
            vent(61,77,24,2,3);keys(116,75,5,1,5,7);
            art+='<text x="100" y="114" text-anchor="middle" font-family="monospace" font-weight="bold" font-size="29" fill="#152221">10:08</text>';
            for(const x of [65,135])for(const y of [56,144])fastener(x,y,4);
            rect(81,140,38,5,2,accent);
          }else{
            for(const [r,c,t] of [[39,"#fd3756",196],[28,"#beef48",124],[17,cyan,65]]){
              dot(100,101,r,"none",c+"40",9);
              group("rotate(-90 100 101)",()=>{art+=`<circle cx="100" cy="101" r="${r}" stroke="${c}" stroke-width="9" fill="none" stroke-dasharray="${t} 300"/>`;});
            }
          }
          gloss("M51 71Q51 45 76 45H137L53 129Z");
        }else{
          dot(100,100,65,frame,ink);dot(100,100,60,black);dot(100,100,55,has(/미니멀|드레스/)?satin:disc,frame,2);
          orbit(60,100,100,i=>bar(i%5?"M100 48V51":"M100 48V58",i%5?white:gold,i%5?.8:3.6));
          if(!has(/미니멀/))for(const x of [78,122]){
            dot(x,106,13,black,satin,1.2);dot(x,106,10,"none","#848a90",.9);bar(`M${x} 106l4 -8`,red,1.4);
          }
          bar("M79 80L100 100L132 77",ink,7);bar("M79 80L100 100L132 77",pearl,4.2);
          bar("M92 87L124 139",red,1.7);dot(100,100,4,gold);
          gloss("M53 75Q80 28 133 56L53 119Q44 98 53 75");
        }
      });
    }

    function wallpaper(x,y,w,h,r,landscape=false){
      defs+=`<clipPath id="${ns}screen"><rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}"/></clipPath>`;
      art+=`<g clip-path="url(#${ns}screen)">`;
      group(`translate(${x} ${y}) scale(${w/200} ${h/200})`,()=>{
        if(landscape){
          const day=pick(["#334466 #f29c79 #ffd9a0 #ffefd2","#07486a #44bdd0 #94ece5 #fff8cc","#211955 #8d6db3 #f397a0 #ffd294"]);
          rect(0,0,200,200,0,gradient("sky",day,.1,1));
          dot(137,72,20,"#fff6ce");
          path("M0 125V98L37 73L46 77L67 51L108 97L126 93L163 114L200 65V135Z","#384675");
          path("M42 89L67 51L89 76L68 65L74 83L61 69Z","#ffe6da");
          path("M0 125V85L80 117L103 109L120 111L176 86L200 90V142Z","#183750");
          rect(0,124,200,76,0,gradient("water","#f6c0a3 #49809a #14283e",0,1));
          repeat(12,i=>seam(`M${123+i%4*4} ${126+i*3}h${29-i*1.7}`,white,1,.64));
          path("M0 123L87 158L40 165L87 185L200 137V200H0Z","#0b1c34");
          for(const x of [6,14,19,178,187,195]){
            const y=x<30?129:156;
            path(`M${x} ${y}l5 -${22+x%20}l5 ${22+x%20}Z`,"#081830");
          }
        }else{
          rect(0,0,200,200,0,gradient("screenBase","var(--shade) var(--pigment) var(--shine)",.2,1));
          path("M-10 -5H200C207 79 48 48 83 133Q-13 102 -10 -5",gradient("silk","var(--shine) #fff var(--pigment) var(--shade)",1,.7));
          path("M202 15C199 93 -60 62 -5 215H211Z",gradient("ribbon","var(--shade) var(--pigment) var(--shine) #f8feff",.6,1));
          path("M201 55Q189 159 0 201H205Z",gradient("folded","var(--shine) var(--shade) var(--pigment)",.25,1));
          seam("M202 15C199 93 -60 62 -5 215",white,1.2,.65);
        }
        gloss("M0 0H90L20 200H0Z");
      });
      art+="</g>";
    }
    function mobile(){
      const tablet=category==="태블릿",cover=category==="휴대폰 케이스",fold=has(/폴더블/),apple=brand==="apple";
      const w=tablet?125:fold?151:brand==="samsung"?80:86,x=100-w/2,r=tablet?10:apple?19:brand==="samsung"?7:13;
      rotate(heroAngle ?? (seed%2?11:-10),()=>{
        rect(x-2,45,6,26,2,steel);rect(x+w,55,5,32,2,steel);
        shell(x,14,w+3,174,r,steel);
        rect(x,12,w,174,r,cover?lacquer:dark,satin,1.5);
        if(cover){
          shell(x+7,19,34,33,9,accent);
          for(const [u,v] of [[10,11],[25,11],[10,24]])dot(x+7+u,19+v,6,ink,steel);
          dot(100,106,28,"none","#fffe",5);bar("M100 142V153",white,5);
          seam(`M${x+4} 56V158`,white,2,.47);
          return;
        }
        if(heroAngle && !fold){
          const light=gradient("phoneLight","var(--light) #f2fbff var(--light)",.75,1);
          const deep=gradient("phoneDeep","var(--light) var(--glass) var(--shade) var(--light)",.75,1);
          rect(x+4,16,w-8,166,r-3,deep);
          defs+=`<clipPath id="${ns}face"><rect x="${x+4}" y="16" width="${w-8}" height="166" rx="${r-3}"/></clipPath>`;
          art+=`<g clip-path="url(#${ns}face)">`;
          oval(49,12,77,80,light);
          oval(155,180,74,81,gradient("phoneWave","#e9f8ff var(--light) var(--glass)",.9,.4));
          art+="</g>";
        }else wallpaper(x+4,16,w-8,166,r-3);
        if(fold)rect(96,16,8,166,0,gradient("crease","#0000 #20365077 #fffb #0000"));
        if(apple&&!tablet)rect(86,20,28,7,4,dark);
        optic(apple&&!tablet?108:fold?161:/oppo|huawei/.test(brand)?x+13:100,23,2.7);
        rect(85,176,30,1.8,1,white);
        if(tablet&&(brand==="samsung"||has(/펜/))){
          rect(169,39,6,117,3,steel);path("M169 155H175L172 164Z",black);
          rect(169,60,5,14,2,ink);
        }
      });
    }
    function display(){
      const laptop=category==="노트북",tv=category==="TV",portrait=has(/피벗/);
      const w=portrait?89:laptop?160:181,x=(200-w)/2,y=portrait?14:laptop?31:tv?38:28,h=portrait?136:laptop?101:105;
      if(laptop){
        path("M20 130H180L195 159Q195 167 187 167H13Q5 167 5 159Z",steel,smoke);
        path("M20 130H180L195 159H5Z",satin);
        group("translate(31 134) skewX(-16) scale(1 .4)",()=>keys(0,0,16,5,9,7,rubber));
        rect(78,149,44,8,2,pearl,"#878f99",.8);
        rect(84,159,32,3,1,black);dot(178,162,1.4,cyan);
        if(brand==="lenovo")dot(99,142,2,red);
      }else if(tv&&!has(/벽걸이/)&&brand!=="lg"){
        mirror(()=>path("M36 137H48L25 162H14Z",black,smoke));
      }else if(!has(/벽걸이/)){
        shell(87,122,26,44,4,steel);path("M72 158H128L151 172H49Z",satin,ink);
        rect(49,172,102,3,1,black);
      }
      shell(x,y,w,h,4,black);
      wallpaper(x+3,y+3,w-6,h-9,2,!has(/게이밍|고주사율/));
      rect(94,y+h-4,12,1.5,1,steel);dot(x+w-8,y+h-3,1,cyan);
      if(laptop)dot(100,y+1.7,1.3,lens);
    }
    function fan(x,y,r){
      at(x,y,()=>{
        dot(0,0,32,dark,satin,1.8);
        orbit(8,0,0,()=>path("M0 0Q-23 -13 -8 -29Q6 -31 11 -24Q-3 -20 0 0",satin));
        dot(0,0,10,disc,steel);dot(0,0,5,accent);
        dot(0,0,29,"none",cyan,1.5);
      },0,r/32);
    }
    function computer(){
      if(category==="게임기"){
        rotate(6,()=>{
          oval(100,172,63,10,black);
          path("M53 17H142L132 168H61Z",rubber);
          mirror(()=>{
            path("M43 13L85 26Q73 82 83 170H54Q60 67 43 13Z",pearl,smoke);
            bar("M85 28Q74 90 83 165",cyan,2);
          });
          vent(95,107,10,6);rect(132,112,3,42,1,dark);
        });
        at(62,151,gamepad,-9,.57);
      }else if(has(/미니|컴팩트/)){
        shell(22,69,156,77,18,steel);shell(22,49,156,72,19,satin);
        rect(41,127,39,6,2,black);keys(104,126,3,1,12,8);
        dot(155,131,3,cyan);path("M86 83L100 72L115 83L100 94Z",black);
      }else{
        foot(44,177);foot(141,165);
        path("M36 30L94 14H159L165 165L100 179H36Z",black,ink);
        shell(35,29,69,150,4,rubber);rect(40,53,59,119,2,mesh);
        rect(43,38,26,4,1,dark);keys(75,37,3,1,6,7,steel);
        for(const y of [84,141])fan(69,y,25);
        path("M109 35L157 22V158L109 171Z",disc,satin);
        fan(134,66,18);vent(116,110,34,7);
        bar("M112 98L151 87",cyan,2);
        gloss("M110 34L156 22L110 146Z");
        for(const y of [39,164])fastener(113,y);
      }
    }
    function cone(x,y,r){
      at(x,y,()=>{
        dot(0,0,60,black,ink,2);dot(0,0,56,disc,satin,2);
        dot(0,0,46,"none",rubber,7);dot(0,0,40,disc,ink,1.5);dot(0,0,19,black,smoke);
        orbit(8,0,0,()=>fastener(0,-57,2));
      },0,r/60);
    }
    function audio(){
      if(category==="헤드폰"){
        const finish=brand==="apple"?satin:has(/화이트/)?pearl:has(/게이밍/)?black:casing;
        rotate(-9,()=>{
          const arch="M27 115V86C27 -3 173 -3 173 86V115";
          bar(arch,rubber,16);bar(arch,finish,10);seam("M32 69C53 -2 148 1 170 71",white,1.6,.7);
          bar("M43 56C64 19 136 19 157 56",rubber,10);
          mirror(()=>{
            shell(19,74,16,37,4,steel);rect(18,77,18,12,2,rubber);vent(23,94,8,3,3);
            at(41,134,()=>{
              shell(3,-33,25,74,12,rubber);rect(5,-31,21,70,11,weave);
              shell(-22,-39,35,82,16,finish);oval(-10,1,15,31,black,steel,1.4);
              oval(-10,1,12,27,brand==="apple"?satin:mesh);
              oval(-10,1,7,11,finish,ink);bar("M-3 -33V-23",white,1.5);
              dot(-8,36,1.7,cyan);
            },-13);
          });
          if(has(/통화|게이밍/)){bar("M35 157Q35 179 78 178",black,4);shell(67,173,21,9,4,black);}
        });
      }else if(category==="휴대폰 액세서리"){
        shell(32,95,136,79,30,pearl);oval(100,104,65,16,satin);
        mirror(()=>at(69,66,()=>{
          shell(-8,0,16,49,7,pearl);oval(0,-10,23,20,enamel);
          oval(-9,-12,10,13,mesh,steel);dot(4,-17,3,black);
          bar("M-6 40H6",steel,4);
        },-13));
        seam("M33 115Q100 133 167 115",ink,1.4);dot(100,137,3,"#52c09b");
      }else if(category==="마이크"){
        rotate(24,()=>{
          path("M74 84L86 176Q100 182 114 176L126 84Z",black,ink);
          shell(90,171,20,15,3,steel);rect(90,112,20,30,5,ink,steel);dial(100,122,6);
          rect(65,15,70,85,35,rubber);rect(66,16,68,82,34,mesh);
          rect(63,56,74,6,3,steel);rect(75,91,50,7,2,steel);
        });
      }else if(category==="차량용 스피커"){
        cone(100,100,83);cone(100,100,31);
      }else if(category==="휴대용 스피커"){
        rotate(-14,()=>{
          shell(14,54,172,92,32,casing);rect(26,55,148,90,27,mesh);
          oval(166,100,20,44,black,steel);oval(166,100,15,34,disc);
          rect(58,82,40,35,4,accent);bar("M68 104V95M76 109V90M84 104V95",white,3);
          bar("M43 68H50M59 68H66M62 65V71",white);
        });
      }else{
        foot(39,177);foot(143,177);shell(29,19,143,161,7,has(/우드/)?wood:black);
        shell(30,19,131,157,6,has(/화이트/)?pearl:rubber);cone(95,99,61);
        vent(47,163,82,2);dot(144,30,2,cyan);
      }
    }

    function gamepad(){
      path("M-48 -39Q-75 -40 -82 13T-52 45L-29 19H29L52 45Q90 68 82 13T48 -39Q0 -31 -48 -39Z",pearl,ink,1.6);
      path("M-35 -33H35L23 -10H-23Z",rubber);
      for(const x of [-22,22]){dot(x,9,16,black);dot(x,9,11,disc,satin);}
      path("M-53 -24H-43V-14H-33V-4H-43V6H-53V-4H-63V-14H-53Z",black);
      orbit(4,48,-9,i=>dot(48,-22,5,[cyan,red,"#54ba85","#edbd50"][i],ink));
      dot(0,-1,4,black);
    }
    function gaming(){
      if(category==="게임 컨트롤러")return at(100,100,gamepad,-12);
      rotate(10,()=>{
        shell(39,15,119,172,7,black);shell(37,13,115,170,5,accent);
        rect(43,20,103,154,2,dark);wallpaper(44,32,101,116,0,true);
        path("M44 148L89 64L118 128L145 95V148Z",ink);
        path("M93 83L63 127L85 123L78 145L116 98L96 104Z",gold);
        bar("M55 26H89M54 158H112M54 165H90",pearl,3);
        rect(125,151,15,15,1,pearl);vent(128,155,9,3,3);
      });
    }
    function phones(){
      if(category==="유선 전화기"){
        rotate(-8,()=>{
          shell(28,39,150,132,16,black);shell(25,30,150,132,16,casing);
          shell(85,42,78,41,4,black);readout(90,47,68,27);
          keys(91,94,3,4,19,14,pearl);rect(151,96,11,41,3,rubber);dot(156,144,5,red);
          if(has(/레트로/)){dot(120,117,36,steel);orbit(10,120,117,()=>dot(120,90,6,disc));dot(120,117,16,pearl);}
          bar("M46 140Q27 192 18 143V94",rubber,6);seam("M46 140Q27 192 18 143V94",satin,4,.65,"1 3");
          path("M29 44Q40 27 72 43Q55 100 76 147Q49 163 28 142Q12 95 29 44",black,ink);
          for(const y of [27,116]){shell(21,y,56,43,13,rubber);vent(36,y+12,22,5);}
          seam("M27 67Q22 94 32 116",white,2);
        });
      }else if(category==="차량 경보기"){
        rotate(16,()=>{
          dot(100,33,22,"none",steel,7);shell(52,43,96,137,22,steel);shell(56,48,88,127,19,black);
          wallpaper(63,58,74,54,8);keys(65,121,3,1,24,20,steel);
          shell(74,147,52,16,7,red);bar("M94 155H106",white,2);
        });
      }else{
        const dash=category==="카오디오";
        if(!dash){shell(72,36,56,43,12,black);vent(83,44,34,5);}
        shell(11,59,178,91,10,steel);shell(12,58,176,85,9,rubber);
        dial(44,101,24);dot(44,101,19,"none",cyan,2);rect(78,76,97,39,3,dark);
        repeat(14,i=>{const h=6+(i*17+seed)%26;rect(83+i*6.4,111-h,4,h,1,i<10?cyan:red);});
        keys(79,121,7,1,14,12,satin);rect(24,65,150,4,2,dark);
      }
    }
    function photo(){
      const cam=category==="디지털 카메라",video=category==="캠코더";
      if(cam)path("M70 66L83 39H128L141 66Z",rubber,ink);
      if(video){shell(31,34,119,31,12,black);rect(124,37,34,18,5,mesh);}
      if(!cam&&!video){oval(97,38,33,10,disc);shell(87,40,20,34,3,steel);}
      shell(18,60,164,95,12,black);shell(28,48,32,16,4,steel);rect(28,49,32,12,3,ribs);
      shell(16,69,45,89,13,rubber);rect(17,70,43,86,12,weave);
      rect(77,65,49,7,2,satin);dot(162,75,4,red);
      optic(114,112,cam?58:46);vent(25,124,25,4);
      if(video){shell(10,92,72,61,5,black);wallpaper(14,96,63,50,3,true);}
    }
    function peripheral(){
      if(category==="마우스")return rotate(22,()=>{
        const d="M100 16Q151 16 155 100T100 184Q45 184 45 100T100 16";
        path(d,rubber,ink);path("M100 16Q148 16 149 95Q100 141 51 95Q52 16 100 16",casing);
        path("M51 99Q100 144 149 99Q154 178 100 178Q46 178 51 99",black);
        bar("M100 17V115",ink);shell(91,42,18,41,8,black);rect(94,47,12,28,5,satin);vent(95,51,10,6);
        seam("M52 98Q100 140 148 98",cyan,2,1);path("M87 137L100 147L113 137L100 157Z",satin);
      });
      if(category==="프린터"){
        shell(44,22,111,86,4,pearl);vent(61,33,75,5,6);
        path("M17 85L34 62H165L183 85Z",satin);shell(16,80,168,66,9,casing);
        rect(30,107,140,32,5,dark);readout(126,86,39,14);dot(31,94,5,cyan);
        path("M50 117H150L165 177H35Z",pearl,smoke);
        group("translate(52 124) skewX(-5)",()=>wallpaper(0,0,97,43,0,true));
        return;
      }
      rotate(-9,()=>{
        const piano=category==="디지털 피아노";
        shell(9,56,182,90,7,rubber);shell(9,51,182,91,7,black);
        if(piano){
          for(const x of [16,148])rect(x,59,36,24,4,mesh);
          readout(80,58,40,14);keys(64,76,10,1,8,6,steel);
          repeat(25,i=>{rect(14+i*6.9,87,6.8,49,1,pearl,smoke,.55);});
          repeat(24,i=>{if(![2,6].includes(i%7))rect(19+i*6.9,87,4.4,29,.5,black);});
        }else{
          keys(15,60,15,5,11.5,12);keys(15,121,15,1,11.5,13,satin);
          shell(52,120,70,13,2,rubber);bar("M19 137H179",cyan,1.4);
        }
      });
    }

    function circuits(){
      const pcb=gradient("board","#123c46 #165b59 #091e2b",.4,1);
      rotate(-12,()=>{
        if(category==="메모리 카드"){
          path("M44 27Q44 18 52 18H121L156 54V176H44Z",rubber,ink);
          path("M50 27H116L131 44V60H50Z",black);
          keys(54,25,7,1,10,31,gold);
          shell(49,65,102,105,4,accent);rect(49,67,102,25,1,pearl);
          vent(60,75,54,3);rect(58,138,70,11,2,pearl);bar("M58 157H103",white);
          return;
        }
        const ram=category==="메모리 모듈",cpu=category==="CPU";
        const x=ram?10:cpu?33:35,y=ram?66:cpu?33:22,w=200-x*2,h=200-y*2;
        shell(x,y,w,h,4,pcb);
        for(const u of [x+7,x+w-7])for(const v of [y+7,y+h-7])dot(u,v,3,dark,gold);
        repeat(11,i=>{
          seam(`M${x+14+i*5} ${y+4}v${h*.55-i*1.6}l14 14h${w*.42}`,gold,.8,.6);
        });
        if(ram){
          keys(21,79,8,1,20,35,black);keys(19,123,36,1,4.6,11,gold);rect(96,123,6,13,1,dark);
          rect(59,83,74,26,2,pearl);vent(65,90,57,4,3);
        }else if(cpu){
          orbit(4,100,100,()=>keys(51,36,20,1,5,10,gold));
          shell(48,48,104,104,5,satin);shell(55,55,90,90,7,steel);
          path("M78 104L100 78L122 104L100 122Z",black);vent(77,130,46,2);
        }else{
          keys(42,35,2,6,10,13,steel);shell(68,46,53,52,3,satin);rect(74,52,41,40,1,black);
          keys(130,32,4,1,6,73,ink);keys(66,27,6,1,9,10,black);
          for(const v of [109,125,140,158])shell(53,v,v===125?54:78,7,1,v===140?pearl:black);
          dot(146,126,11,steel,ink);rect(136,146,19,21,2,mesh);keys(46,170,23,1,4,5,gold);
        }
      });
    }
    function storage(){
      rotate(-10,()=>{
        switch(category){
          case "외장 저장장치":
            shell(71,15,58,54,3,steel);keys(80,26,2,1,21,12);
            shell(59,55,82,128,14,black);shell(64,62,72,78,9,lacquer);vent(77,116,46,3);
            dot(100,161,13,steel);dot(100,161,8,dark);dot(99,75,2,cyan);break;
          case "하드디스크":
            shell(39,18,122,164,7,satin);shell(44,23,112,154,4,black);
            dot(100,84,52,satin);dot(100,84,47,"none","#fff8",1);dot(100,84,13,steel,ink);
            orbit(6,100,84,()=>dot(100,75,1.8,dark));
            path("M135 167L93 121L92 106L153 148Z",steel,ink);dial(138,154,14);
            vent(52,145,37,5);for(const x of [46,154])for(const y of [25,175])fastener(x,y);break;
          case "파워 서플라이":
            shell(22,40,156,120,5,black);fan(82,99,54);
            for(const r of [15,24,33,42,50])dot(82,99,r,"none",ink,2);
            bar("M45 62L119 136M45 136L119 62",ink,3);
            rect(140,51,28,97,3,mesh);shell(143,65,22,34,2,black);keys(147,71,2,3,8,8,steel);
            rect(146,116,16,21,2,red);break;
          case "공유기":
            for(const x of [34,76,124,166]){shell(x-4,24,8,91,4,black);rect(x-5,88,10,26,2,steel);}
            path("M30 99H170L190 143H10Z",pearl,smoke);shell(10,142,180,25,6,satin);
            vent(55,110,90,5);repeat(6,i=>dot(30+i*12,154,2.5,i===5?red:cyan,ink));break;
          case "케이블·충전기":
            for(const r of [41,49,57])dot(124,110,r,"none",satin,8);
            bar("M175 90Q184 48 138 45",pearl,8);shell(103,35,40,19,4,pearl);
            rect(88,38,19,13,2,steel);keys(90,40,2,1,7,6);
            for(const x of [39,74])shell(x,41,8,48,3,steel);
            shell(17,75,88,96,15,pearl);shell(17,133,88,38,13,enamel);
            rect(39,147,43,10,5,ink);bar("M46 152H75",satin);break;
        }
      });
    }

    function cosmetics(){
      const blush=gradient("blush","#9a3d48 #ffdabb #dc7966 #9d3644",.6,1);
      const crystal=gradient("crystal","#f6fbff99 #ffffffdc #efdfe950 #8a789456 #fff8 #6d536a80");
      function label(y){
        shell(65,y,70,42,2,gradient("paper","#fffef6 #e0d2bd",.2,1),gold);
        rect(68,y+3,64,36,1,"none","#b89868",.7);
        path(`M100 ${y+6}l7 7 -7 6 -7 -6Z`,gold);
        bar(`M78 ${y+24}h44`,ink,3);bar(`M88 ${y+31}h24`,"#ab7a4b",1.2);
      }
      if(category==="향수"){
        const round=/dior|lanvin|dkny/.test(brand)||!brand&&seed%3===0;
        const metal=/montale|creed/.test(brand);
        const liquid=gradient("liquid",pick(["#6d302e #ffb376 #ffe3ae #ffac62 #84372b","#6d3e55 #ffa5b9 #ffdce0 #ee90aa #845478","#2c565b #99e4cf #e9f6d1 #72baae #23615c","#54415d #e3b2f6 #efe3ff #b79dd6 #704288"]));
        const outline=round?"M84 57C6 67 10 163 68 177Q100 184 132 177C190 163 194 67 116 57Z":
          "M81 55L46 65Q36 68 36 84V162Q36 180 51 180H149Q164 180 164 162V84Q164 68 154 65L119 55Z";
        rect(83,31,34,32,4,steel);shell(74,44,52,16,3,gold);
        if(round)oval(100,29,26,19,satin,gold,2);
        else{shell(68,13,64,32,4,metal?gold:black);rect(69,16,62,25,2,ribs);}
        path(outline,metal?lacquer:crystal,"#73586d",1.2);
        if(!metal){
          if(round)oval(100,121,59,51,liquid,white,1.5);
          else shell(45,78,110,91,10,liquid,white);
          path(outline,crystal);path(outline,sheen);
        }
        seam(round?"M48 87Q21 132 61 157":"M43 151V82Q43 73 56 72",white,4,.85);
        seam("M70 171Q100 177 130 171",white,2.8,.86);label(99);sparkle(121,50);
      }else if(category==="메이크업"){
        rotate(11,()=>{
          if(seed%2){
            shell(20,33,160,136,10,black);shell(26,39,148,47,5,gold);rect(30,43,140,39,4,glass);
            gloss("M41 80L71 44H116L84 80Z");
            const shades=["#f7d1ae","#a36152","#d18974","#a63945","#f2c19a","#da9277","#653634","#b88266"];
            repeat(8,i=>{const x=47+i%4*35,y=i<4?109:144;dot(x,y,16,shades[i],gold,2);dot(x,y,14,weave);});
          }else{
            shell(39,95,53,83,4,black);shell(44,63,43,45,2,gold);
            path("M48 64V34Q52 26 78 16Q83 16 83 25V64Z",blush,"#9d3445");
            path("M49 34Q82 6 82 21Q70 36 49 34","#e17079");
            shell(108,49,55,129,5,black);rect(108,154,55,8,0,gold);
            rect(39,110,53,4,0,gold);sparkle(87,70);
          }
        });
      }else{
        const pump=category==="헤어케어";
        if(pump){rect(90,27,20,37,3,steel);shell(73,41,54,23,4,black);path("M62 20Q76 12 137 18L140 28H76L59 33Z",black);}
        const w=pump?94:139;
        shell(100-w/2,56,w,124,20,pump?lacquer:rubber);
        if(!pump){shell(43,28,114,34,7,black);rect(45,32,110,26,4,ribs);}
        rect(100-w/2,85,w,66,2,pump?satin:accent);label(96);
        bar("M78 159H122",gold,2);
      }
    }
    function styler(){
      rotate(21,()=>{
        if(category==="바리캉"){
          path("M60 41H140Q137 103 124 161Q100 198 76 161Z",black,ink);
          shell(53,29,94,20,4,steel);keys(56,17,18,1,5,22,satin);
          shell(79,54,42,107,19,satin);rect(87,68,26,57,11,rubber);
          dial(100,83,9);vent(93,102,14,4);dot(100,142,3,cyan);
        }else if(brand==="dyson"){
          shell(81,73,38,112,12,steel);rect(82,151,36,25,5,mesh);
          dot(100,59,46,black,steel,3);dot(100,59,29,"#b8cbd2","#c42079",7);
          dot(100,59,24,glass,ink,1.7);dial(100,115,6);dot(100,134,3,red);
        }else if(/philips|rowenta/.test(brand)){
          shell(83,76,34,99,14,lacquer);shell(75,15,50,85,17,mesh);
          for(const x of [66,122])vent(x,28,12,13,5);
          rect(76,90,48,9,2,gold);shell(91,110,18,41,8,black);dial(100,121,6);bar("M100 175V189",black,7);
        }else{
          for(const a of [-11,11])group(`rotate(${a} 100 160)`,()=>{
            shell(87,16,26,159,12,a<0?rubber:lacquer);rect(91,25,18,72,7,a<0?gold:steel);
            vent(94,114,12,5);dot(100,106,2,cyan);
          });
          dial(100,159,11);bar("M100 172V190",black,7);
        }
      });
    }
    function accessories(){
      const gradientLens=gradient("tinted","#161829 #42647e #172538 #eab68a",.2,1);
      if(category==="여행 가방"){
        mirror(()=>{shell(76,11,7,46,3,steel);foot(57,181);dot(63,184,6,disc);});
        shell(74,9,52,9,4,rubber);shell(39,45,123,137,16,black);shell(38,43,113,138,16,lacquer);
        repeat(6,i=>shell(49+i*17,56,8,112,4,sheen));
        shell(131,93,24,33,4,black);keys(135,101,3,1,6,14,steel);
        rect(79,66,30,12,2,gold);bar("M86 72H102",ink);
      }else if(category==="선글라스"){
        rotate(-11,()=>{
          mirror(()=>{
            bar("M16 88L135 48Q153 41 161 55",black,7);
            const d="M14 84Q50 72 93 88Q87 152 43 143Q12 136 14 84Z";
            path(d,gradientLens,ink,6);path(d,sheen);
            gloss("M22 89L55 84L31 128Q21 114 22 89");fastener(18,89,3);
          });
          bar("M91 97Q100 90 109 97",gold,6);
        });
      }else{
        rotate(12,()=>{
          shell(15,65,170,76,30,enamel);mirror(()=>{
            dot(58,101,42,satin);dot(58,95,41,accent,steel);dot(58,95,36,glass,white,2);
            dot(58,95,27,"#9ac8dc7d",white,1.5);oval(48,82,12,5,"#fffc");
            seam("M33 106Q54 141 83 107",white,1.8,.85);
          });
        });
      }
    }

    function motoring(){
      switch(category){
        case "자동차 부품":
          rotate(-15,()=>{
            dot(93,101,76,steel,smoke);dot(93,101,67,"none","#717681");
            orbit(20,93,101,()=>{dot(93,42,2.7,black);dot(98,51,2,black);});
            dot(93,101,40,disc,steel,3);dot(93,101,26,satin);dot(93,101,15,ink);
            orbit(5,93,101,()=>dot(93,70,5,steel,ink));
            path("M147 46Q200 92 162 150L130 131Q144 96 124 69Z",accent,ink);
            bar("M153 75Q169 98 152 123",black,6);fastener(147,62);fastener(153,134);
          });break;
        case "자동차 시트 커버":
          rotate(-8,()=>{
            for(const x of [82,115])rect(x,33,6,23,2,steel);
            shell(65,9,70,38,13,black);rect(74,13,52,28,9,weave);
            path("M42 142L48 66Q50 43 76 49H124Q150 43 152 66L158 142Z",rubber,ink);
            shell(70,51,60,91,12,casing);rect(70,51,60,91,11,weave);
            repeat(5,i=>seam(`M71 ${63+i*15}l29 8 29 -8`,ink,2,.55));
            shell(32,134,136,46,14,black);shell(56,135,88,37,9,casing);rect(56,135,88,37,9,weave);
            mirror(()=>seam("M61 56Q48 62 52 130L42 148V168",white,1,.8,"3 2"));
          });break;
        case "자동차 배터리":
          bar("M62 51V34Q62 29 68 29H132Q138 29 138 34V51",black,9);
          for(const x of [28,150])shell(x,37,22,22,4,x===28?red:steel);
          shell(22,52,156,116,6,rubber);shell(16,49,168,28,5,black);
          keys(45,56,6,1,19,12,satin);
          shell(35,86,130,66,3,accent);path("M99 90H119L103 112H119L82 149L93 122H78Z",pearl);
          bar("M42 101H60M51 92V110M141 101H157",white,4);vent(42,136,24,3);break;
        case "차량용 공기주입기":
          bar("M39 126C-4 75 37 14 105 34S189 84 166 121",rubber,8);
          seam("M39 125C-4 74 37 13 105 33S189 83 166 120",white,1.4,.55,"2 3");
          shell(38,62,106,111,14,casing);shell(48,74,85,85,10,black);
          gauge(90,108,30);vent(67,143,48,3);
          shell(158,114,17,31,3,gold);rect(163,145,7,12,1,steel);break;
      }
    }
    function gauge(x,y,r){
      at(x,y,()=>{
        dot(0,0,30,steel,ink);dot(0,0,25,pearl,ink,2);
        orbit(24,0,0,i=>{if(i<9||i>15)bar("M0 -21V-17",ink,1.5);});
        bar("M-4 6L12 -15",red,2.5);dot(0,0,4,black);gloss("M-21 -5Q-14 -28 13 -17L-18 11Z");
      },0,r/30);
    }
    function machinery(){
      if(category==="고압 세척기"){
        bar("M70 53V23H127V57",black,8);bar("M80 22H117",satin,8);
        for(const x of [58,135]){shell(x-10,134,23,45,6,rubber);vent(x-7,139,16,8);}
        shell(52,44,91,119,19,casing);shell(66,54,63,95,12,rubber);
        dial(98,77,14);vent(78,100,39,7);dot(97,141,7,gold,ink);
        bar("M99 144Q108 196 151 179Q171 172 160 139",black,5);
        shell(153,93,14,54,4,black);bar("M160 94L163 25",steel,6);rect(157,21,12,16,3,black);return;
      }
      if(category==="펌프"){
        shell(65,42,93,105,15,casing);shell(56,49,43,91,8,steel);vent(105,63,44,13,5);
        shell(32,33,27,43,5,steel);rect(26,32,39,9,3,black);
        dot(56,109,46,accent,ink);dot(56,109,35,steel,ink);dot(56,109,26,disc);dot(56,109,16,dark,satin,3);
        orbit(6,56,109,()=>fastener(56,69));shell(21,151,143,13,4,black);bar("M158 101H180V158",rubber,8);return;
      }
      const gen=category==="발전기";
      bar("M73 58V33H126V58",black,8);bar("M84 33H115",steel,9);
      shell(22,51,156,104,8,casing);shell(30,61,76,84,4,black);
      if(gen){fan(68,103,34);rect(14,41,172,123,12,"none",rubber,9);}
      else{vent(38,71,59,13,5);bar("M132 131Q146 177 184 158",black,6);}
      shell(111,61,59,85,6,rubber);readout(118,69,45,18);dial(128,105,10);dial(152,105,10);
      for(const x of [127,153])dot(x,130,7,black,gold,2);
      foot(37,154);foot(151,154);
    }
    function tools(){
      if(category==="수공구"){
        rotate(34,()=>{
          if(seed%3===0){
            shell(94,31,12,104,1,steel);path("M89 35L93 11H107L111 35Z",satin,smoke);
            shell(77,98,46,84,15,black);shell(81,109,38,66,11,lacquer);rect(73,96,54,13,5,rubber);vent(89,125,22,9);
          }else if(seed%3===1){
            shell(89,31,22,143,6,wood);shell(83,84,34,101,10,black);rect(84,91,32,79,5,weave);vent(89,102,22,10,6);
            path("M44 13H116Q146 13 159 47L121 38L114 52H44Z",steel,ink);shell(35,10,23,46,4,satin);fastener(100,29,6);
          }else{
            shell(85,48,30,108,8,steel);rect(91,69,18,69,8,black);rect(94,75,12,57,4,satin);
            path("M84 62Q47 33 83 8L86 37H113L117 8Q153 35 116 62Z",satin,smoke);
            dot(100,161,26,steel,smoke);dot(100,161,16,disc);orbit(10,100,161,()=>bar("M100 145V147",steel,2));
          }
        });return;
      }
      if(category==="전동 톱"){
        rotate(-18,()=>{
          if(has(/직쏘/)){
            bar("M49 87V61Q49 38 70 38H135V69",rubber,14);
            shell(34,63,117,59,11,casing);shell(109,87,42,51,4,black);
            rect(126,130,9,46,1,steel);vent(127,140,11,8);vent(47,74,39,8);
            shell(38,149,129,11,3,steel);
          }else{
            rect(73,79,114,43,21,satin,rubber,6);rect(70,76,118,49,24,"none",steel,4);
            seam("M82 79H165Q205 100 165 123H82",dark,6,.9,"2 5");
            bar("M108 100H164",black,4);bar("M43 93V54H82V91",black,11);
            shell(12,74,86,77,13,casing);vent(27,91,41,8);bar("M84 59V143",black,10);fastener(26,136);
          }
        });return;
      }
      rotate(-10,()=>{
        path("M59 76H110L95 155H50L67 112Z",rubber,ink);
        path("M64 91H83L72 146H56Z",accent);rect(96,82,12,23,4,red);vent(68,112,15,6);
        shell(37,146,78,32,6,black);rect(40,150,72,8,2,accent);keys(81,163,4,1,6,6,cyan);
        shell(20,37,110,55,11,casing);rect(26,44,38,40,6,black);vent(30,50,29,6,5);
        shell(114,37,25,54,5,rubber);rect(116,39,22,50,4,ribs);
        path("M139 44L164 53V77L139 84Z",satin,ink);rect(162,56,10,17,2,black);bar("M172 64H190",steel,5);
        fastener(77,47);fastener(104,81);rect(70,56,35,14,2,black);bar("M76 63H99",white);
      });
    }

    function wheel(x,y,r){
      dot(x,y,r*.89,"none",rubber,r*.22);dot(x,y,r*.76,"none",satin,r*.06);
      if(r>27)orbit(16,x,y,()=>seam(`M${x} ${y}v${-r*.76}`,smoke,.85,.75));
      else dot(x,y,r*.64,satin);
      dot(x,y,r*.22,black,steel,1.5);
    }
    function transport(){
      if(category==="자전거"){
        wheel(45,124,39);wheel(155,124,39);
        const frame=has(/여성용/)?"M45 124L75 73L93 126L138 68L91 100L75 73Z":"M45 124L75 73L93 126L138 68L75 73Z";
        bar("M45 124L93 126",black,7);bar(frame,ink,8);bar(frame,accent,5);
        bar("M155 124L132 52L156 45M75 73L67 52",black,6);
        bar("M149 45H163M52 53H79",rubber,9);bar("M145 103L140 86",steel,5);
        dot(92,126,14,disc,steel,2);bar("M83 115L105 141H115",satin,4);bar("M101 141H115",black,4);
        if(has(/전기/))bar("M108 104L128 79",black,10);
      }else if(category==="전동 킥보드"){
        wheel(36,156,21);wheel(161,156,21);
        bar("M36 155H125L151 130",rubber,11);bar("M49 149H122",accent,6);
        bar("M161 156L133 28",steel,10);bar("M148 101L134 32",casing,12);
        bar("M115 27H166",black,8);bar("M147 43Q191 90 156 121",ink);
        path("M13 150Q35 110 63 142",black);dot(144,42,5,pearl);
      }else if(category==="인라인스케이트"){
        for(let i=0;i<4;i++)wheel(42+i*39,154,19);
        shell(26,126,150,17,6,satin);keys(49,131,7,1,15,6,black);
        path("M34 32H99L109 82Q119 91 161 104Q181 113 172 128H25Z",casing,ink,2);
        path("M34 32H88L101 105L53 125H25Z",rubber);shell(25,24,77,23,8,black);
        for(let i=0;i<3;i++)bar(`M${39+i*12} ${63+i*25}l${59+i*5} -13`,pearl,8);
        dot(58,94,13,disc,steel,2);vent(135,113,24,3,3);
      }else{
        bar("M46 158H161M69 158L45 48H77M75 137L153 68V42",black,9);
        bar("M43 44H80M140 45L168 34",accent,13);
        path("M48 143Q22 108 70 85L139 104Q179 149 127 154Z",satin,ink);
        cone(74,121,31);dial(132,128,16);bar("M132 128L147 105H164",ink,5);
        shell(129,29,31,20,3,black);readout(133,32,23,13);foot(32,161,27);foot(151,161,27);
      }
    }

    function linen(){
      const thread=gradient("thread","#fff2ce #ffe4a9 #d6b486");
      function cushion(){
        const d="M23 51Q63 60 96 51T178 49Q166 104 179 153Q141 142 98 151Q56 144 21 153Q35 106 23 51Z";
        path(d,pearl,"#a9a4a5");path(d,weave);path(d,sheen);
        seam("M28 58Q70 69 105 58Q146 50 172 56Q160 111 174 147Q146 136 100 146Q57 139 28 147Q40 110 28 58Z","#82787a",1,.68,"2 2");
        for(const x of [49,75,126,149])path(`M${x} 148l${x>100?-8:8} -31l-3 30Z`,roll);
      }
      if(category==="베개"){
        rotate(8,cushion);
        group("translate(5 -17) rotate(-9 100 100) scale(.92)",cushion);
      }else if(category==="아기 침구"){
        shell(20,37,160,102,10,wood);
        group("translate(6 23) scale(.64 .51)",cushion);
        shell(28,82,144,66,9,accent);rect(29,82,142,65,8,weave);
        repeat(7,i=>dot(43+i*18,99+i%2*13,5,pearl));
        repeat(11,i=>shell(21+i*15,101,8,54,2,wood));shell(17,94,166,12,4,wood);shell(17,149,166,14,3,wood);
        mirror(()=>{shell(13,57,13,123,3,wood);dot(19,55,9,wood);});
      }else{
        rotate(13,()=>{
          repeat(25,i=>bar(`M${40+i*5} 15v171`,thread,2.5));
          shell(34,21,132,158,2,accent);rect(39,26,122,148,1,"none",thread,2.5);
          rect(50,37,100,126,1,"none",thread,1.2);
          for(const x of [45,155])repeat(12,i=>dot(x,35+12*i,2.3,thread));
          path("M100 39L147 100L100 161L53 100Z",black,thread,3);
          orbit(8,100,100,()=>path("M100 60L109 85L100 96L91 85Z",thread,accent,1.8));
          dot(100,100,7,accent,thread,2);rect(34,21,132,158,2,weave);
        });
      }
    }
    function housewares(){
      const threadLight=gradient("warmLight","#d79741 #fffada #d79741");
      switch(category){
        case "조명":
          oval(100,169,58,12,black);oval(100,164,55,12,gold);shell(93,61,14,101,5,gold);
          bar("M127 76V128",gold,2);dot(127,129,5,gold);
          path("M62 22Q100 12 138 22L167 93H33Z",textile,ink);
          repeat(15,i=>seam(`M${65+i*5} 24L${37+i*9} 93`,white,1.7,.42));
          oval(100,93,67,10,threadLight,gold,2);oval(100,94,14,9,"#ffffdf");break;
        case "다림판":
          bar("M46 77L150 162M155 77L49 162",steel,8);
          bar("M28 162H66M133 162H171",rubber,9);dial(99,120,6);
          shell(148,46,39,36,2,satin);vent(155,51,26,5);
          path("M13 76Q9 57 70 53H155V84H26Z",accent,smoke);
          path("M13 76Q9 57 70 53H155V84H26Z",weave);bar("M24 83H153",satin,5);break;
        case "양변기":
          shell(45,19,110,82,11,enamel);shell(43,17,114,13,5,pearl);dial(100,24,6,steel);
          path("M30 102Q27 136 64 145L56 177Q100 183 144 177L136 145Q173 136 170 102Z",enamel,"#979ea5");
          oval(100,104,70,35,satin);oval(100,99,70,35,pearl,"#969daa");
          oval(100,98,52,24,enamel);oval(100,102,46,18,glass);
          seam("M44 106Q100 147 156 106",white,2,.84);break;
        case "체중계":
          rotate(-8,()=>{
            shell(23,25,154,155,25,satin);shell(22,21,153,153,24,pearl);
            for(const x of [48,148])for(const y of [49,147]){dot(x,y,19,steel);dot(x,y,15,"none","#fff9");}
            readout(73,37,51,23);gloss("M32 30H120L56 166H37Z");
            bar("M87 146H110",satin,3);
          });break;
      }
    }
    function books(){
      const child=category==="아동 도서";
      rotate(12,()=>{
        shell(38,21,128,166,5,black);shell(34,18,130,164,5,pearl);vent(44,172,114,3,3);
        shell(30,12,126,158,5,casing);rect(33,13,11,155,4,black);rect(46,14,2,154,0,gold);
        if(category==="도서"){
          rect(53,22,95,138,1,"none",gold,2);
          bar("M65 39H136M78 48H124M83 144H117",pearl,3);
          path("M100 61L132 94L100 127L68 94Z",ink,gold,2);
          path("M80 104L94 78L101 90L109 83L120 104Z",gold);
        }else{
          dot(101,90,45,child?"#ffc756":red,gold);
          if(child){
            for(const x of [81,121])dot(x,71,15,wood);
            dot(101,93,29,wood);oval(101,103,16,10,pearl);
            for(const x of [90,112])dot(x,87,3,ink);dot(101,99,4,ink);
          }else path("M128 39L65 103H94L76 148L138 78H105Z",gold,ink,3);
          bar("M68 30H135M83 151H121",white,5);
        }
        rect(44,17,108,147,4,sheen);
      });
    }

    function nursery(){
      if(category==="기저귀"){
        rotate(9,()=>{
          shell(34,33,132,138,14,pearl);rect(35,52,130,42,3,accent);vent(47,39,107,3,3);
          path("M47 70Q98 82 153 70L147 112Q129 112 119 147H81Q73 112 53 112Z",enamel,satin,2);
          seam("M52 83Q100 92 147 83M58 109Q78 110 86 141M142 109Q122 110 114 141",smoke,1,.55,"3 3");
          for(const x of [60,124])rect(x,91,16,12,3,accent);
          path("M100 125C57 96 94 88 100 102C106 88 143 96 100 125",accent);
          vent(48,158,105,3,3);
        });return;
      }
      if(category==="아기 그네"){
        bar("M26 166L78 34Q100 2 122 34L174 166M48 166L94 31M152 166L108 31",steel,8);
        shell(64,24,72,19,9,casing);bar("M78 39L53 112M122 39L147 112",ink,3);
        shell(56,71,88,66,26,textile);shell(48,109,104,31,14,casing);
        bar("M75 78L100 112L125 78M100 112V129",pearl,8);dial(100,111,9);
        mirror(()=>foot(16,165,43));return;
      }
      bar("M55 158L142 83M156 164L48 67L37 45H18",black,7);
      bar("M61 150L132 93M147 154L89 104",steel,4);bar("M14 44H36",rubber,10);
      wheel(53,158,27);wheel(153,163,20);dial(104,122,7);
      path("M46 85C39 25 90 9 124 27L98 92Z",casing,ink);
      path("M47 85C47 52 82 17 124 27L98 92Z",weave);
      seam("M56 82Q58 29 121 26M77 84Q82 40 122 26",white,1.7,.7);
      path("M43 76Q91 87 169 72Q174 110 142 119H77Q44 116 43 76Z",casing,smoke);
      bar("M43 75Q95 87 169 71",satin,7);seam("M52 98Q118 114 161 93",white,1,.8,"3 2");
      dial(94,81,8);
    }
    function toys(){
      if(category==="블록 장난감"){
        for(const [x,y,c] of [[23,114,red],[101,114,"#3f86dc"],[61,69,"#f4be42"]]){
          for(const u of [x+11,x+48])shell(u,y-11,20,13,2,c);
          shell(x,y,77,45,4,c);rect(x+3,y+3,71,38,3,sheen);bar(`M${x+6} ${y+40}h65`,"#0003",4);
        }
      }else if(category==="완구"||category==="장난감"){
        const fur=radial("fur","#ffe5be #d69861 #733f2d");
        mirror(()=>{
          dot(58,45,23,fur);dot(58,45,13,"#eab69a");
          oval(54,124,25,37,fur);
        });
        oval(100,129,47,51,fur);oval(100,133,36,38,casing);oval(100,133,36,38,weave);
        oval(100,73,56,50,fur);oval(100,91,27,19,pearl);oval(100,83,11,7,black);
        bar("M100 90Q94 103 87 95M100 90Q106 103 113 95",ink);
        mirror(()=>{
          dot(79,69,6,dark);dot(77,67,2,white);oval(59,160,24,25,fur);oval(59,164,16,14,"#e9be98");
        });
      }else{
        path("M43 104L64 58Q100 40 135 58L161 105Z",casing,ink);
        path("M58 93L71 63Q98 51 129 62L146 94Z",glass,ink,2);
        bar("M104 59V96",black,5);
        if(category==="유아용 전동차"){bar("M59 57H140",rubber,9);keys(70,39,4,1,16,15,satin);}
        shell(13,91,174,53,16,casing);shell(9,124,182,14,4,satin);
        oval(30,108,13,9,gold);rect(166,96,18,16,4,red);vent(78,111,44,3);
        for(const x of [53,147]){wheel(x,141,26);rim(x,141,15);}
        bar("M70 100H84",steel,3);seam("M98 95V120",ink,1,.5);
      }
    }

    function tableware(){
      if(category==="유리잔"){
        const clear=gradient("clear","#819cadbb #ffffffbf #acb8cb33 #fafaff66 #95a3b388 #e8ffffdd");
        oval(100,174,44,9,clear,satin,1.4);path("M94 106H106Q97 166 132 173H68Q103 166 94 106Z",clear,satin);
        const bowl="M43 31C22 157 178 157 157 31Z";
        path(bowl,clear,"#798fa4");path("M46 65C55 133 145 133 154 65Z",gradient("juice","#561936 #a0204a #e2516a #7e1835"));
        oval(100,65,54,9,"#98203e","#f2989e",1.5);path(bowl,clear);
        oval(100,31,57,9,clear,satin,1.5);seam("M53 43Q48 83 74 95",white,4,.89);sparkle(148,35);return;
      }
      if(category==="식기"){
        dot(88,100,73,enamel,satin);dot(88,100,67,"none",gold,3);dot(88,100,52,pearl,steel,1.5);
        orbit(18,88,100,()=>path("M85 39Q88 30 91 39L88 43Z",accent));
        shell(173,79,8,95,4,gold);oval(177,60,14,26,gold);oval(177,61,11,21,sheen);return;
      }
      if(category==="보온병"){
        rotate(10,()=>{
          shell(58,31,84,154,22,lacquer);shell(58,13,84,43,11,steel);
          rect(59,45,82,9,2,ribs);rect(59,57,82,7,2,rubber);rect(59,157,82,18,5,steel);
          rect(64,77,72,56,7,weave);rect(77,92,46,23,3,black);bar("M85 103H115",gold,3);
          seam("M66 67V151",white,1.7,.7);
        });return;
      }
      if(category==="주방용품"){
        shell(34,27,123,154,20,wood);rect(35,29,121,151,18,grain);
        rect(41,34,109,140,15,"none","#58331e",2);rect(78,41,36,9,4,black);
        for(const x of [52,80,108]){shell(x,63,24,94,7,glass);shell(x,58,24,18,4,steel);rect(x+2,100,20,51,3,x===80?pearl:accent);rect(x+2,101,20,49,3,weave);}
        return;
      }
      oval(100,97,57,11,black);
      for(const [angle,material] of [[-24,wood],[0,satin],[24,black]]){
        group(`rotate(${angle} 100 137)`,()=>{
          bar("M100 44V124",material,8);
          if(angle===24){shell(80,11,40,53,7,black);keys(88,19,3,1,9,35,steel);}
          else{oval(100,41,17,28,material);oval(100,40,13,23,sheen);}
        });
      }
      path("M43 97Q100 111 157 97L150 174Q100 185 50 174Z",lacquer,smoke);
      seam("M45 103Q100 116 155 103M51 171Q100 182 149 171",steel,6,1);vent(79,127,42,4);
    }
    function cookware(){
      switch(category){
        case "주방 후드":
          shell(65,19,70,89,3,steel);vent(73,26,54,6);
          path("M65 84H135L189 129H11Z",has(/블랙/)?black:satin,ink);
          path("M11 139H189L165 165H35Z",black,ink);
          for(const x of [44,104])ventPanel(x);
          function ventPanel(x){rect(x,144,52,15,1,mesh,satin);rect(x+16,145,20,2,1,"#fff7");}
          shell(11,125,178,17,4,black);keys(120,130,6,1,9,7,satin);break;
        case "전기 그릴":
          rotate(-12,()=>{
            foot(31,153,22);foot(149,153,22);
            shell(12,46,176,110,12,casing);shell(19,52,162,76,8,rubber);
            repeat(25,i=>rect(26+i*6.1,56,3.8,67,1.5,satin));
            for(const x of [63,100,137])dial(x,141,10);dot(162,141,3,red);
          });break;
        case "전기레인지":
          rotate(-8,()=>{
            shell(20,23,160,154,8,steel);shell(20,19,158,154,7,rubber);
            for(const [x,y,r] of [[65,62,31],[139,62,24],[65,126,24],[139,123,31]]){
              dot(x,y,r,"none",satin,1.4);dot(x,y,r-5,disc,red,1.4);dot(x,y,r-11,"none","#cf5553",1.2);
            }
            keys(68,157,8,1,8,6,pearl);gloss("M24 24H112L34 166H24Z");
          });break;
        case "냄비·프라이팬":
          rotate(-38,()=>{
            shell(109,90,82,23,9,black);rect(166,96,17,9,4,steel);rect(120,90,14,23,3,steel);
            dot(78,101,66,casing);dot(78,98,62,rubber,steel,3);dot(78,98,50,disc);dot(78,98,47,weave);
            dot(78,98,11,red,ink);for(const y of [89,108])fastener(133,y);
          });break;
        case "멀티쿠커":
          shell(29,48,142,121,28,black);shell(28,66,144,83,16,steel);
          shell(34,35,132,42,18,casing);shell(62,26,76,18,7,rubber);
          shell(54,81,92,56,13,black);readout(75,87,50,20);keys(64,114,7,2,11,8,satin);
          dot(148,109,6,cyan,ink);break;
        case "냄비":
          bar("M40 92H11V115H40M160 92H189V115H160",black,10);
          path("M32 77H168L164 139Q160 166 100 162Q40 166 36 139Z",lacquer,smoke);
          oval(100,76,70,17,satin);path("M34 76Q100 11 166 76Q100 99 34 76Z",glass,steel,2);
          seam("M41 144Q100 163 159 144",steel,5,1);bar("M79 51V39H121V51",black,9);
          for(const x of [47,153])fastener(x,100);break;
      }
    }

    function kitchen(){
      const gradientToast=gradient('toast','#ffdd9f #e4a657 #ffda98',.3,1);
      switch(category){
        case "커피 머신":
          shell(37,19,126,161,17,rubber);shell(46,52,108,111,5,mesh);
          shell(34,17,132,56,14,casing);readout(72,27,56,23);dial(54,39,11);dial(146,39,11);
          shell(71,64,58,22,7,steel);rect(82,83,36,8,3,black);rect(137,77,6,51,2,steel);
          for(const x of [92,108])bar(`M${x} 90v26`,"#874123",2);
          oval(100,152,48,9,satin);oval(130,128,12,13,"none",pearl,6);
          path("M65 111Q65 152 90 152H110Q135 152 135 111Z",pearl);
          oval(100,111,35,7,wood,white,2);oval(100,111,30,4,"#693016");
          shell(33,159,134,17,5,steel);vent(43,165,113,2,3);break;
        case "토스터":
          for(const x of [50,95])group(`rotate(${x===50?-9:7} ${x} 75)`,()=>{
            path(`M${x} 90V53q-10 -30 27 -28t27 28v37Z`,gradientToast,"#a05628",6);
            for(let j=0;j<6;j++)dot(x+7+(j%3)*17,42+(j%2)*12,2,"#ae663549");
          });
          shell(20,79,157,79,19,rubber);shell(18,66,158,82,20,lacquer);
          shell(120,72,51,73,15,steel);rect(140,82,8,48,3,black);shell(140,93,47,11,4,rubber);
          dial(52,115,15);keys(80,107,3,1,10,13,pearl);foot(34,156);foot(145,156);break;
        case "고기 분쇄기":
          shell(22,75,87,87,14,casing);vent(34,125,43,5);dial(47,99,11);
          shell(112,43,25,51,3,steel);path("M78 34H171L161 52H88Z",satin,smoke);
          shell(83,71,77,42,6,satin);oval(156,92,25,33,steel,ink);
          oval(156,92,20,28,satin,ink);
          for(let i=-2;i<=2;i++)for(let j=-3;j<=3;j++)if(i*i+j*j<10)oval(156+6*i,92+7*j,1.9,2.4,black);
          path("M120 137H190L180 162H131Z",steel,smoke);oval(155,137,35,5,black,satin);
          foot(30,159);foot(88,159);break;
        case "핸드믹서":
          rotate(9,()=>{
            bar("M69 60Q70 14 143 32L164 66",black,13);rect(92,20,24,7,3,red);
            shell(24,48,153,62,19,casing);shell(123,54,51,51,12,black);vent(131,62,33,8);
            bar("M35 65H97",steel,4);dial(104,84,10);
            for(const x of [48,86]){
              bar(`M${x} 110v23`,steel,5);
              for(const r of [7,15])oval(x,153,r,23,"none",steel,3);
            }
          });break;
      }
    }

    function laundry(){
      const dishwasher=category==="식기세척기",top=has(/통돌이|상부 투입/);
      const body=brand==="lg"||has(/트윈|건조 겸용/)?satin:pearl;
      foot(47,178);foot(139,178);
      path("M32 19L47 13H169V171L161 180H32Z",steel,smoke);
      shell(32,19,129,161,5,body);
      if(top){
        shell(32,18,130,55,6,black);shell(39,22,116,32,5,glass);
        rect(47,25,98,26,5,"#10213296");gloss("M48 26H102L83 50H48Z");
        readout(80,57,33,13);keys(118,60,5,1,7,7,satin);keys(42,60,4,1,8,7,pearl);
        shell(67,79,58,8,3,satin);
        seam("M43 89V161Q96 175 150 161V89",smoke,2,.2);
        seam("M49 88V156Q96 169 144 156V88",white,2,.7);
      }else{
        shell(32,19,129,31,3,brand==="samsung"?black:enamel);
        shell(37,24,30,20,2,body);rect(42,38,21,3,1,rubber);
        dial(82,34,12,satin);readout(101,25,42,16);keys(102,43,6,1,7,4,black);dot(152,34,3,cyan,ink);
        if(dishwasher){
          shell(34,51,125,116,3,satin);shell(52,60,91,13,5,black);
          rect(51,60,91,6,2,steel);rect(34,165,125,10,1,rubber);vent(55,168,83,2,3);
        }else{
          const r=has(/대용량/)?55:has(/미니|슬림/)?43:51;
          at(96,107,()=>{
            dot(0,1,55,rubber,ink);dot(0,0,52,brand==="samsung"?black:steel);dot(0,0,45,disc,ink,2);
            dot(0,0,38,radial("drum","#65798b #273e51 #0f1e2c #050c18",.7,.88),satin,1.5);
            path("M-33 9Q-22 27 11 10T32 8Q24 31 1 32Q-24 31 -33 9","#91b7c952");
            seam("M-23 22Q6 42 28 12","#cbfaff",1.6,.69);
            gloss("M-36 0Q-32 -38 14 -33Q-2 -3 -32 15Z");
            seam("M-30 -9Q-22 -24 -12 -25",white,3,.65);
            seam("M38 -24Q52 0 38 24",steel,4,1);
          },0,r/55);
          if(has(/트윈/)){shell(34,155,125,23,2,satin);rect(79,158,35,5,1,ink);}
          else{vent(42,166,24,3,3);shell(127,160,23,14,2,enamel);}
        }
      }
      bar("M37 177H155",smoke,2);
    }
    function climate(){
      const gradientFlame=gradient('heat','#ff6a38 #ffe59b #ff6b3c',0,1);
      switch(category){
        case "에어컨":
          shell(9,54,182,87,14,satin);shell(11,53,178,65,11,pearl);
          shell(21,112,157,26,4,rubber);for(const y of [116,124,132])bar(`M26 ${y}h146`,satin,3);
          readout(135,83,33,15);dot(173,91,2,cyan);bar("M29 71H61",steel,4);
          seam("M31 144Q25 158 36 168M62 144Q56 158 67 168M93 144Q87 158 98 168",white,3,.88);break;
        case "온수기":case "보일러":{
          const boiler=category==="보일러"||has(/가스|디지털/);
          for(const x of [71,117]){shell(x,149,12,37,2,steel);shell(x-3,164,18,9,2,x===71?red:"#336cdc");}
          shell(39,15,122,145,boiler?9:33,boiler?pearl:steel);
          if(boiler){vent(59,36,82,9,5);shell(48,100,104,41,6,black);readout(78,109,44,21);for(const x of [63,137])dial(x,119,10,satin);}
          else{rect(82,34,36,7,2,black);gauge(100,91,29);dot(100,134,5,cyan,black);seam("M52 133Q63 155 141 144",white,1.8);}
          break;
        }
        case "온풍기":
          if(has(/탁상/)){
            shell(49,142,102,36,9,rubber);dial(100,163,10);dot(100,87,69,casing,ink);fan(100,87,61);
            for(let i=0;i<5;i++)dot(100,87,19+i*9,"none",black,2);
          }else{
            bar("M72 46V23H128V46",black,7);shell(33,38,134,133,16,casing);shell(44,80,112,79,6,rubber);
            for(const x of [64,100,136])shell(x-6,86,12,67,5,gradientFlame);
            for(const x of [78,122])dial(x,59,13,satin);
            repeat(9,i=>bar(`M45 ${89+i*8}H155`,satin,2));foot(45,170);foot(142,170);
          }break;
        case "가습기":
          for(const x of [81,99,116])seam(`M${x} 44q-11 -11 0 -20t0 -18`,white,5,.85);
          shell(44,48,112,131,26,pearl);oval(100,53,48,12,satin);oval(100,53,26,6,black);
          shell(49,68,102,61,14,glass);path("M51 91Q79 80 102 92T149 88V114Q149 127 136 127H64Q51 127 51 114Z","#509ecb99");
          for(const [x,y,r] of [[116,106,6],[125,118,3],[82,103,3]])dot(x,y,r,"none",white,1);
          vent(60,90,9,7);seam("M74 74V119",white,3,.55);dial(100,151,15);dot(127,151,3,cyan);break;
      }
    }
    function sewing(){
      shell(138,47,47,43,8,steel);rect(165,49,18,39,6,ribs);
      shell(76,24,22,28,2,lacquer);vent(77,28,20,5,3);
      path("M23 59Q21 41 45 41H151Q171 41 171 60V159H116V98Q116 81 98 81H66V107H25Z",pearl,smoke);
      shell(18,137,158,30,5,enamel);rect(31,137,54,6,2,satin);bar("M23 156H171",accent,3);
      shell(24,50,41,59,8,satin);rect(25,57,140,12,4,accent);dial(46,85,13);
      rect(38,108,7,21,1,steel);bar("M42 129V138M34 134H54",ink);
      dial(143,101,18,satin);keys(124,125,5,1,8,8,black);vent(79,72,25,2);
    }

    function vacuum(){
      if(has(/로봇|자동 비움/)){
        oval(100,111,84,67,rubber);oval(100,99,84,66,satin);oval(100,94,83,65,casing,ink);
        oval(100,94,76,59,"none","#24283288");seam("M28 120Q100 154 172 120",ink,2);
        oval(100,74,29,23,black);oval(100,70,28,21,satin);oval(100,70,21,16,rubber);oval(100,70,16,11,mesh);
        rect(82,108,36,13,6,black);dot(93,114,3,cyan);dot(107,114,3,white);rect(76,164,48,8,3,dark);
      }else if(has(/스틱|업라이트|핸디|차량|경량|무선|LED|침구/)){
        rotate(16,()=>{
          shell(95,51,13,115,3,steel);rect(96,77,11,59,2,lacquer);
          bar("M72 31Q38 12 51 62H81",black,10);
          shell(63,17,70,37,11,casing);rect(113,18,23,35,6,ribs);vent(73,25,30,5);
          shell(74,48,54,30,4,glass);rect(81,50,40,23,3,mesh);rect(75,72,52,5,2,accent);
          shell(48,153,108,27,7,rubber);rect(53,165,98,11,3,steel);
          repeat(9,i=>bar(`M${57+i*10} 175l6 -9`,i%2?red:ink,4));
          shell(87,142,28,23,4,black);dot(103,155,7,steel);
        });
      }else{
        const hose="M54 91C12 -5 183 -9 161 65";
        bar(hose,rubber,11);seam(hose,satin,8,.8,"1 3");
        bar("M160 63L135 161",steel,10);bar("M160 63L154 88",black,14);
        path("M105 163L147 148L189 164V178H105Z",rubber,ink);
        bar("M109 171H185",satin,3);
        shell(21,76,91,88,28,casing);shell(34,70,61,86,20,glass);
        rect(43,87,43,51,12,mesh);rect(37,95,55,28,7,sheen);
        shell(38,66,48,21,9,black);vent(47,72,30,3);dot(98,106,6,red,ink);
        wheel(48,147,31);wheel(93,154,16);dial(49,147,13,satin);
      }
    }
    // 품목을 알 수 없는 상품은 포장 이미지로 구분한다.
    function packaging(){
      const wrap=pick([textile,accent,black,wood]);
      const ribbon=seed%2?gold:satin;
      // 번호 끝자리가 비슷한 상품이 모여 있어도 포장 종류가 고르게 섞이게 한다.
      const style=(Math.imul(seed,0x9e3779b1)>>>0)%3;
      if(style===1){
        // 접힌 옆면, 속지와 손잡이가 보이는 쇼핑백
        const paper=gradient("bagPaper","#fbf7ee #eee4d4 #d2bda6",.2,1);
        bar("M85 66C85 -2 146 -2 146 66",black,5);
        path("M46 56L67 43H158L146 60Z",black);
        path("M54 64L37 30L78 40L101 22L144 32L162 15L139 70Z",paper,"#b19e8f");
        path("M37 30L92 62L144 32L112 69Z",pearl);
        path("M145 55L158 43L178 160L148 179Z",wrap,smoke);
        path("M150 55L155 145L178 160L148 179Z","#0004");
        path("M44 54H145L152 179H27Z",accent,smoke);
        path("M44 54H145L152 179H27Z",weave);
        path("M34 170H145L138 63H50Z","none",ribbon,1.8);
        for(const x of [64,121])dot(x,73,5,ink,ribbon,2);
        bar("M64 73C64 2 121 2 121 73",ribbon,5);
        path("M92 91L115 117L92 143L69 117Z",ribbon);
        path("M92 99L107 117L92 135L77 117Z",black);
        bar("M75 151H109",ribbon,2);
        return;
      }
      if(style===2){
        // 원통형 선물 상자의 뚜껑, 금박 장식과 봉인 라벨
        const paper=seed%2?lacquer:gradient("giftPaper","#263948 #51626f #29394a #132030");
        path("M35 53H165V158C165 190 35 190 35 158Z",paper,smoke);
        path("M35 53H165V158C165 190 35 190 35 158Z",weave);
        for(const y of [139,151,159])seam(`M36 ${y}c0 27 128 27 128 0`,gold,y===151?4:1.5,1);
        path("M30 42H170V64C170 92 30 92 30 64Z",ribbon,smoke);
        oval(100,42,70,21,paper,ribbon,3);
        oval(100,42,59,15,"none",ribbon,1.5);
        path("M88 59H112V115L100 107L88 115Z",ribbon);
        dot(100,105,22,red,gold,2);dot(100,105,17,"none","#8e301e",2);
        path("M100 91L111 105L100 119L89 105Z",gold);
        sparkle(139,58,.8);
        return;
      }
      const face="M17 59L107 86V182L17 149Z",side="M107 86L184 54V146L107 182Z";
      path(face,wrap,ink);path(face,weave);path(side,wrap,ink);path(side,"#02071352");
      path("M15 49L94 19L186 45L107 79Z",wrap,ink);
      path("M15 49L107 79L186 45V65L107 99L15 69Z",wrap,ink);
      path("M15 49L107 79L186 45V65L107 99L15 69Z",sheen);
      path("M51 161V81L49 80V60L129 29L147 34L67 67V87L69 88V168Z",ribbon,"#694c3f",.6);
      path("M47 36L64 30L156 58V78L154 79V160L139 167V85L137 86V66Z",ribbon,"#694c3f",.6);
      seam("M17 50L107 80L184 47M107 81V178",white,1,.78);
      if(seed%2!==0){
        mirror(()=>{
          path("M101 50Q60 1 55 28Q49 47 101 50Z",ribbon,"#77593d",1);
          path("M94 46Q54 17 59 33Q65 43 94 46","#43251385");
        });
        shell(91,35,18,17,5,ribbon);
      }
      group("translate(76 108) skewY(19)",()=>{
        rect(0,0,24,35,2,pearl);bar("M5 7H19",gold,2);vent(5,13,13,2,3);
        keys(4,23,6,1,2.8,9,ink);
      });
    }

    function garment() {
      const suit = category==="정장", double = has(/더블/), checked = has(/체크/);
      const wool = checked ? "#303c4e #4a596b #2c3748 #141c29" :
        double ? "#162132 #334258 #18263a #0b121f" :
        has(/세미/) ? "#645548 #978774 #786759 #43362a" : "#15181e #3b404a #272d36 #13161c";
      const quilted = seed%3===1;
      const nylon = quilted ? "#223d42 #547878 #33595e #13292f" : "#74321e #c86833 #9f4826 #582619";
      const colors = suit ? wool : nylon;
      const sleeve = gradient("sleeve",colors,1,.13);
      const front = gradient("front",colors,1,-.08);
      const collar = gradient("collar",colors,.35,1);
      const check = pattern("check",15,'<path d="M1 0V15M0 1H15" stroke="#ede1cd" opacity=".4" stroke-width=".85"/><path d="M5 0V15M0 5H15" stroke="#111923" opacity=".45" stroke-width="1.6"/>');
      const texture = checked ? check : weave;
      const button = double ? gold : black;
      function panel(d,fill) {
        path(d,fill,"#080f1b66",1.1);
        path(d,texture);
      }
      if (!suit) {
        path("M65 45Q56 21 78 9Q100 -1 122 9Q144 21 135 45Z",sleeve);
        path("M70 34Q74 10 100 12Q125 10 130 34L100 61Z",black);
        seam("M68 30Q75 6 100 9Q125 6 132 30",chalk,1,.45,"2 2");
      } else {
        path("M66 33L82 12Q100 7 118 12L134 33L100 132Z",pearl);
        path("M82 14Q100 21 118 14L100 30Z","#8f99a5");
        const tie=gradient("tie",double?"#411d27 #9b4351 #531e32":"#152139 #435777 #1a2741");
        if(!has(/세미/)) {
          path("M97 39L103 39L111 104L100 119L89 104Z",tie);
          path("M89 29Q100 26 111 29L104 43H96Z",tie);
          seam("M98 44L96 80",chalk,1,.26);
        }
        mirror(()=>{
          path("M82 13L100 27L89 43L76 22Z",pearl,"#33405244");
          seam("M83 16L98 27L89 40",chalk,1,.8);
        });
      }
      mirror(()=>{
        const arm=suit ? "M58 35Q42 34 39 43Q32 57 31 82L24 118Q23 124 24 129L16 170L40 175Q46 153 48 136L58 105L69 62Z"
          : "M56 37Q42 34 36 51L25 82Q20 89 23 95Q16 104 19 111L13 139Q9 149 15 160L37 166L54 114L67 68Z";
        panel(arm,sleeve);
        seam("M42 50Q34 80 32 96L24 146",chalk,1.5,.24);
        path("M31 90L54 79L30 99L45 96L27 116L45 111L22 129L29 109Z",roll);
        seam("M31 104L46 95M25 121L43 112",ink,1.1,.34);
        if(suit) {
          seam("M17 166L40 171M36 168L44 131",ink,1,.68);
          for(let j=0;j<4;j++) oval(34+j*.9,164-j*5,1.85,2,button,"#c4b6a480",.5);
        } else {
          if (quilted) for(const y of [68,89,112,136]) group("translate("+((86-y)*.23)+" "+y+")",()=>{
            path("M28 -7Q32 2 55 1L53 7Q33 6 28 -1Z",roll);
            seam("M27 -4Q34 4 55 3",ink,1,.75);
          });
          path("M15 159L38 164L34 175L12 170Z",black);
          seam("M15 168L35 172",chalk,1,.45,"1 2");
        }
        const body=suit ? "M81 15Q65 28 47 35Q55 56 52 83Q55 106 53 124L49 178Q64 187 83 184Q97 183 101 161L103 122L86 38Z"
          : "M76 23L48 36Q57 57 49 89L45 155Q44 174 51 179L101 182V47Z";
        panel(body,front);
        seam("M48 36Q57 57 51 87",ink,2,.58);
        seam("M49 36Q59 57 53 87",chalk,1,.29,"2 2");
        if(suit) {
          path("M53 83Q68 108 61 144L52 164Q62 124 53 83M88 135L99 123L74 151Z","#080b123b");
          seam("M60 85Q70 110 64 175",ink,1,.53);
          seam("M61 86Q71 111 65 175",chalk,.75,.19);
          path("M55 131L85 128L86 139L56 142Z",collar,ink,.65);
          seam("M56 132L84 129",chalk,.8,.4);
          path("M81 14L60 44L72 48L62 54Q78 82 100 125L100 111Q87 72 81 14Z","#090c165e");
          panel("M81 13L59 43L74 46L62 50Q81 77 100 118Q85 62 81 13Z",collar);
          seam("M79 18L62 42L79 46L65 51L91 94",chalk,.95,.4,"1 1.7");
          seam("M60 44L78 47",ink,1.2,.92);
        } else {
          if(!quilted){
            path("M49 37L75 27L99 49V83L51 75Z",black);
            seam("M52 76L97 84",chalk,1,.72);
            path("M51 118L80 124V159L50 158Z",collar,ink,.8);
            seam("M52 126L79 131",ink,2,1);
            oval(65,133,2,2,steel);
          }
          if(quilted) for(const y of [60,83,106,129,152,174]) group("translate(0 "+y+")",()=>{
            path("M51 -14Q77 -8 99 -13V9Q68 5 49 3Z",roll);
            seam("M51 -3Q74 2 99 0",ink,1.25,.7);
            seam("M51 -1Q74 4 99 2",chalk,.8,.48);
          });
          path("M67 23Q87 34 100 52V69Q76 64 65 42L55 34Z",collar);
          seam("M66 26Q79 46 95 54",chalk,1.4,.55);
          seam("M76 51L73 79",ink,2,1);rect(70,72,6,9,2,black);
          if(quilted){seam("M58 148L75 118",ink,5,1);seam("M60 148L77 118",chalk,.85,.75);}
          rect(48,175,52,8,2,black);
        }
      });
      if(suit) {
        if(double) panel("M82 54L119 111V178Q106 184 88 181L80 133L98 106Z",front);
        for(const x of double?[88,112]:[100]) for(const y of double?[113,137,161]:[121,145]){
          oval(x,y+1,4,4,"#0006");oval(x,y,3.6,3.6,button,"#cec4b0",.45);
          oval(x-.75,y,.5,.6,ink);oval(x+.75,y,.5,.6,ink);
        }
        path("M116 78L123 72L128 75L134 69L140 76Z",pearl);
        seam("M115 79L142 76",ink,4,.75);seam("M115 80L142 77",chalk,1,.4);
      } else {
        rect(97,49,6,134,1,black);
        seam("M100 51V182",chalk,1.6,.75,"1 1.6");
        rect(96,53,8,14,2,steel);rect(97,61,6,14,2,black);
        path("M115 85L135 82V91L115 94Z",black);
        seam("M119 89L131 87",chalk,1.5,.85);
      }
    }

    function footwear() {
      const sport = category==="운동화", boot=has(/부츠|털안감/), tall=has(/롱부츠/);
      const heel=has(/힐/), suede=has(/스웨이드/), patent=has(/에나멜/);
      const leather=gradient("leather",suede?"#916344 #b98d67 #724731 #55352b":
        patent||has(/블랙|첼시|스틸레토/)?"#0b0e15 #414351 #141624 #070910":
        pick(["#472721 #955737 #633521 #2e1b18","#15191d #444953 #22242c #0e1016"]),.15,1);
      const mesh = pattern("mesh",4,'<circle cx="1" cy="1" r=".9" fill="#121a2a" opacity=".5"/><circle cx="3" cy="3" r=".8" fill="#fff" opacity=".6"/>');
      if(heel) {
        const block=has(/블록/);
        group("rotate(-7 100 100)",()=>{
          path(block?"M20 88L53 92L44 152H22Z":"M20 81L49 89Q30 99 28 154H23Z",leather);
          path("M17 50Q35 45 49 58C72 72 91 110 131 106L170 126L189 142Q148 162 117 146C87 119 64 94 22 97Q14 80 17 50Z",gold);
          path("M21 53Q52 49 70 84Q103 124 151 114L177 134Q142 143 120 134Q66 95 21 53Z","#cf9b7e");
          path("M17 50C44 44 69 111 116 119Q139 112 141 105Q181 119 190 141Q176 154 122 148C97 143 74 93 21 95Q14 79 17 50Z",leather);
          seam("M21 93C73 89 98 143 124 147Q160 153 188 142",ink,4,1);
          seam("M26 55C54 69 83 126 118 121L140 110",chalk,1.2,.55);
          path("M125 131Q145 115 176 132Q150 125 125 136Z","#fff6");
          rect(22,150,block?22:7,5,1,ink);
        });
        return;
      }
      if(boot) {
        const top=tall?9:50;
        group("rotate(-6 100 100)",()=>{
          const upper=`M43 ${top}Q65 ${top-6} 99 ${top}L95 104Q105 125 125 133C143 142 166 134 175 154L175 162Q146 173 110 167L44 157L39 137Q45 119 43 ${top}Z`;
          path(upper,leather,ink,1);path(upper,sheen);
          oval(71,top,28,4,ink);seam("M49 "+(top+5)+"L50 129L43 147",chalk,1,.65,"2 2");
          if(has(/첼시/)) {path("M56 52L87 52L83 99Q70 122 57 99Z",black);rect(43,40,6,21,2,ink);}
          if(has(/털안감/)) {rect(38,45,66,19,7,pearl);rect(38,45,66,19,7,weave);}
          for(const y of [103,113,124]) seam("M49 "+y+"q20 9 42 -1",ink,2,.42);
          path("M41 151L99 157Q128 168 175 156L178 165Q142 176 108 170Q94 161 79 162L76 176H40Z",black);
          seam("M44 151L99 157Q134 168 173 156",chalk,1,.8,"2 2");
          path("M124 145Q144 139 166 150L148 147Z","#fff6");
        });
        return;
      }
      group("rotate(-12 100 100)",()=>{
        const sole=has(/올블랙/)?black:sport?pearl:black;
        const body=sport?(has(/올블랙/)?black:has(/방수/)?textile:pearl):leather;
        if(!sport && has(/키높이/)) path("M13 121L188 136L188 153Q149 166 92 153L14 145Z",black);
        const trim=has(/화이트|테니스/)?steel:has(/올블랙/)?ink:brand==="adidas"?black:accent;
        if(sport) {
          path("M22 87L14 64L21 61L36 85",trim);
          path("M65 79L78 51Q90 46 102 81Z",body);
        }
        const foot="M14 118Q13 100 19 75Q20 66 30 68Q55 84 71 66Q80 52 92 65L126 98C148 111 183 106 189 131L181 138L115 143L54 126L17 124Z";
        path(foot,body,"#18232e88",1.25);
        if((sport&&!has(/테니스|화이트/))||suede) path(foot,sport?mesh:weave);
        path("M22 70Q46 71 69 64L78 64Q56 90 22 70Z",black);
        path("M17 117Q9 119 12 135L52 142Q78 139 105 151Q143 162 191 142L190 127Q150 140 105 129Q66 116 17 117Z",sole,ink,1);
        if(sport) {
          path("M12 132L56 138L71 136L102 145Q145 157 191 138L188 146Q148 165 105 153L65 143L47 145L12 138Z",black);
          for(let i=0;i<12;i++)seam("M"+(23+i*13)+" "+(i>6?147:132+i*1.8)+"l-2 8",chalk,1.4,.7);
          path("M16 116L20 78Q39 80 54 109L110 111L132 133L93 126Z",trim);
          path("M17 118L34 95Q50 100 68 123Z",body);
          path("M98 125Q135 102 170 114Q142 119 133 133Z",body);
          if(brand==="adidas") {
            for(let i=0;i<3;i++)group("translate("+i*13+" "+i*4+")",()=>path("M50 113L68 83L76 86L59 116Z",black));
          } else {
            path("M43 91Q76 116 117 103L91 119L63 115Z",trim);
            seam("M47 98L79 118L113 105",chalk,1.7,.8);
          }
          if(has(/키즈/)) {
            path("M63 87L88 65L97 77L73 94ZM84 99L106 78L114 90L96 104Z",trim,ink,.8);
          }
          if(has(/쿠션|청키/))rect(18,122,42,11,5,trim,ink,.6);
          if(has(/청키/))path("M15 134Q56 142 96 143T187 138L180 153L138 162L98 157L69 146L42 148L14 143Z",pearl);
        } else {
          path("M13 131L63 136L58 151L12 146Z",black);
          path("M17 118L21 82Q43 83 46 119Z",leather);
          seam("M22 82Q41 90 42 116M65 70Q64 106 87 112L115 98",ink,2,.75);
          seam("M23 81Q43 88 44 116M67 71Q66 104 87 109L115 96",chalk,1,.6,"1.5 2");
          seam("M121 96Q111 110 109 126",ink,1.6,.72);
          if(!suede) path("M119 119Q146 105 177 120Q148 115 127 125ZM25 79L25 107L31 91Z",patent?"#ffffffab":"#ffffff47");
        }
        seam("M16 116Q65 118 103 129T187 128",ink,2,.9);
        seam("M17 119Q61 121 103 132T187 131",chalk,1.2,.84,"2 2");
        if(!has(/키즈/))for(let i=0;i<5;i++)group("translate("+(76+i*8)+" "+(70+i*7)+")",()=>{
          oval(0,5,3,3,steel,ink,.6);
          seam("M0 6Q4 0 15 -2",ink,sport?5:3,.86);
          seam("M0 5Q4 -1 15 -3",sport&&!has(/올블랙/)?chalk:"#737784",sport?3:1,1);
        });
      });
    }

    function handbag() {
      const hide=gradient("hide",pick(["#502b1b #b66b38 #8f4626 #64321c","#181921 #52505a #252531 #0f1016","#4c1526 #9e4751 #732131 #3c1623"]),.75,1);
      if(category==="지갑") {
        group("rotate(-14 100 100)",()=>{
          rect(21,49,158,105,9,hide);rect(25,53,150,97,7,weave);
          if(has(/멀티/)) for(let i=0;i<3;i++) {
            rect(30,57+i*18,116,50,5,i===0?steel:i===1?accent:gold);
            rect(23,70+i*18,152,43,6,hide);seam("M30 "+(75+i*18)+"h138",chalk,1,.7,"2 2");
          }
          rect(126,82,56,29,10,has(/컬러/)?accent:hide,ink);oval(141,96,6,6,gold);
          seam("M27 57V144H171",chalk,1,.65,"2 2");
        });return;
      }
      const wide=has(/보스턴/), drawstring=has(/드로스트링/);
      if(drawstring) {
        mirror(()=>seam("M61 51Q17 195 48 158",ink,4,1));
        const bag="M54 26Q99 14 147 26L139 47Q160 90 159 156Q149 182 49 166Q32 123 59 48Z";
        path(bag,black);path(bag,weave);
        for(const x of [64,78,113,128]) seam("M"+x+" 25l-1 27 -9 68",chalk,3,.12);
        seam("M57 43Q100 54 143 43",steel,4,1);rect(94,44,12,12,4,ink);
        seam("M99 54L85 104M101 54L114 93",ink,3,1);rect(58,124,83,32,6,black);return;
      }
      if(has(/투웨이/))seam("M32 93C-9 -13 209 -10 171 102",black,6,1);
      seam("M66 86C54 1 146 1 134 86",ink,10,1);
      seam("M66 86C54 1 146 1 134 86",hide,7,1);
      const body=wide?"M10 151Q8 86 42 74Q96 67 158 74Q192 84 190 151L179 164H22Z":
        "M39 66Q99 63 161 66L174 158Q170 170 153 168H47Q28 168 26 158Z";
      path(body,hide,ink,1.3);path(body,weave);path(body,sheen);
      if(wide){
        mirror(()=>{
          path("M33 83Q12 113 20 159H38Q30 114 45 76Z",hide);
          rect(59,77,13,85,2,hide,ink,1);seam("M62 80V158",chalk,1,.8,"2 2");
          rect(59,70,13,11,3,"none",gold,3);
        });
        rect(85,97,30,13,3,hide,gold);
      }else{
        path("M39 67H161L157 111Q100 140 43 111Z",hide,ink,1.3);
        seam("M43 71L47 108Q100 134 153 108L157 71",chalk,1,.6,"2 2");
        rect(88,111,24,17,4,gold);rect(94,117,12,4,2,ink);
        for(const x of [65,135])oval(x,74,5,5,gold);
      }
      seam("M34 157Q96 163 166 157",chalk,1,.6,"2 2");
    }


    function furniture() {
      const oak=has(/화이트/)?pearl:has(/월넛|가죽/)?gradient("darkwood","#8f6040 #593a29 #39291f",0,1):wood;
      const upholstery=has(/베이지|호텔/)?gradient("linen","#faf4e9 #dacdbc #bca792",.2,1):
        has(/가죽/)?gradient("leather","#ab7956 #73422e #56311e #301e19",.2,1):textile;
      const pillow = (x,y,w,h,fill)=>{
        const d=`M${x} ${y+4}q${w/2} -7 ${w} 0q-2 ${h/2} 1 ${h-3}q${-w/2} 5 ${-w-3} 0q4 ${-h/2} 2 ${3-h}Z`;
        path(d,fill,"#20222c50",1);path(d,weave);path(d,sheen);
        seam(`M${x+3} ${y+7}q${w/2} -6 ${w-6} 0`,chalk,1,.68);
        seam(`M${x+4} ${y+h-2}q${w/2} 5 ${w-6} 0`,ink,.7,.36);
      };
      const board=(x,y,w,h,c=oak)=>{
        rect(x,y,w,h,2,c,"#25171160");if(c===oak && !has(/화이트/))rect(x,y,w,h,2,grain);
        seam("M"+(x+1)+" "+(y+1)+"h"+(w-2),chalk,1,.35);
      };
      if (category==="소파") {
        const chaise=has(/코너|카우치/), fold=has(/펼침|접이/);
        const count=has(/접이/)?2:3;
        mirror(()=>path("M23 140H33L28 158H21Z",oak));
        rect(14,52,172,89,15,upholstery);rect(15,103,170,42,7,upholstery);
        for(let i=0;i<count;i++) {
          const x=28+i*144/count,w=144/count;
          pillow(x,50,w-1,58,upholstery);
          for(const a of [x+w*.3,x+w*.7]){oval(a,78,2.4,2.7,"#0003");oval(a,79,1.4,1.4,"#fff4");}
          const extend=chaise&&i===(has(/코너/)?0:2)||fold;
          const base=extend?158:121;
          path(`M${x} 98h${w}l4 ${base-98}h${-w-8}Z`,upholstery);
          rect(x-2,base-5,w+3,16,5,upholstery,"#271e2255");rect(x-2,base-5,w+3,16,5,sheen);
          seam(`M${x} ${base-3}h${w-2}`,chalk,1,.65);
        }
        mirror(()=>{
          rect(7,81,24,61,8,upholstery,ink,.7);rect(7,81,24,61,8,sheen);
          seam("M10 87Q19 78 28 87V139",chalk,1,.56);
        });
        if(has(/가죽/)&&seed%3===1)group("rotate(-15 144 91)",()=>pillow(125,73,34,33,pearl));
        if(!fold)group("rotate(12 53 93)",()=>pillow(35,73,34,34,pearl));
        if(has(/코너|베이지/))group("rotate(-10 146 90)",()=>pillow(127,74,34,33,accent));
        return;
      }
      if (category==="침대" || category==="매트리스") {
        const bunk=has(/이층/), single=has(/싱글|어린이|접이/), mattress=category==="매트리스";
        if(bunk) {
          for(const x of [17,172]) board(x,16,10,169);
          for(const y of [57,138]){
            rect(28,y-19,144,26,7,upholstery);
            pillow(33,y-31,42,17,pearl);board(16,y,168,12);
          }
          board(19,26,162,6);board(20,42,160,5);
          for(const x of [121,157]) board(x,24,6,158);
          for(let y=45;y<181;y+=22)board(126,y,32,5);return;
        }
        group(single?"translate(30 0) scale(.7 1)":"translate(0 0)",()=>{
          if (!mattress) {
            if (has(/접이/)) {
              seam("M29 109L81 171L157 104M166 109L117 171L45 104",steel,7,1);
              rect(21,92,158,23,7,upholstery);pillow(31,75,47,22,pearl);
              seam("M100 95V114",ink,2,.6);return;
            }
            mirror(()=>board(27,146,10,27));
            rect(26,30,148,89,9,has(/모던|화이트/)?oak:upholstery);
            for(let j=0;j<6;j++)rect(30+j*23.5,34,22,55,7,sheen);
            board(15,129,170,30);
          }
          const depth=mattress?39:22;
          rect(15,125,170,depth,7,mattress?textile:pearl);
          path("M15 127L31 72Q32 66 40 66H160Q166 66 169 72L185 127Q185 134 178 135H22Q15 134 15 127Z",pearl,"#929daa");
          if (mattress){
            const n=4+seed%4;
            for(let i=0;i<n;i++) for(let j=0;j<4;j++) {
              const x=41+i*118/(n-1),y=76+j*16;
              oval(x,y,4,2,"#8595a544");oval(x+1,y+1,3,1,"#fffd");
            }
            seam("M18 141H182M18 158H182",chalk,1.4,.8);
            rect(85,143,30,13,2,pearl);rect(90,148,20,3,1,ink);return;
          }
          if(single)pillow(52,52,96,35,pearl);
          else mirror(()=>pillow(36,51,63,35,pearl));
          const cover="M27 83Q99 92 173 83L187 130L184 147Q170 140 158 145Q109 136 49 145Q22 140 14 147L12 130Z";
          path(cover,has(/호텔|화이트/)?pearl:upholstery);path(cover,weave);
          for(const x of [32,62,88,124,167])path(`M${x} 95l-8 45 14 -2Z`,sheen);
          path("M25 82Q100 92 175 82L178 98Q100 107 22 98Z",pearl);
          seam("M26 95Q100 103 174 95",ink,1,.28);
          if(has(/모션/))path("M21 95L42 43L99 52L109 98Z",sheen);
        });
        return;
      }
      if(category==="식탁") {
        const island=has(/아일랜드/),metal=has(/철제|유리/);
        const top=has(/유리/)?gradient("glass","#89b3c288 #f2faffaa #91b4c5aa"):has(/대리석|세라믹/)?pearl:oak;
        if (island) {
          board(30,76,140,86);for(const x of [34,101]){board(x,81,65,73,pearl);rect(x+21,88,23,4,2,steel);}
        } else if(has(/2인/)){
          rect(90,81,20,75,3,steel);oval(100,156,42,8,black);
          oval(100,78,78,28,wood);oval(100,72,78,27,top);
        } else mirror(()=>{
          path("M41 76H49L47 137H39Z",metal?black:oak);
          path("M24 90H35L26 159H16Z",metal?black:oak);
        });
        if (!has(/2인/)){
          board(9,89,182,10,metal?steel:oak);
          path("M8 90L36 53H164L192 90Z",top,"#33221755");
          if(top===oak)path("M8 90L36 53H164L192 90Z",grain);
          if(has(/대리석/))seam("M29 85L62 65L82 66L107 54M95 89L128 68L163 61",ink,1.4,.23);
        }
        oval(109,71,22,4,"#23252230");
        path("M91 44H105Q104 52 111 60Q114 72 98 72Q82 72 85 60Q92 52 91 44Z",pearl);
        seam("M98 45L88 22M99 46L111 26","#465642",2,1);
        path("M96 40Q75 34 76 20Q90 24 96 40M102 41Q103 24 123 21Q119 37 102 41","#486859");
        return;
      }
      if(category==="식탁 의자") {
        const chair=()=>{
          mirror(()=>{
            path("M59 34Q63 113 48 175H58L70 108L68 32Z",oak);
            path("M57 107L65 107L71 151H63Z",oak);
          });
          board(58,26,84,18);
          if(has(/빈티지|월넛/)){for(let j=0;j<6;j++)board(67+j*12,39,6,53);}
          else pillow(59,24,82,54,upholstery);
          path("M47 113L61 88H139L153 113Z",upholstery);rect(47,106,106,15,5,upholstery);
          board(48,117,104,7);
        };
        if(has(/세트/)){group("translate(-13 24) scale(.67)",chair);group("translate(78 38) scale(.67)",chair);}
        else chair();
        return;
      }
      const low=has(/낮은|미디어|벽걸이/), open=category==="가구"&&seed%3!==0;
      const h=low?63:122,y=low?77:30;
      const cols=has(/모듈|미디어/)?3:2+seed%2;
      if(!has(/벽걸이/)) mirror(()=>board(32,y+h-3,10,17));
      board(21,y,158,h);board(17,y-5,166,8);
      for(let j=0;j<cols;j++){
        const w=148/cols,x=26+j*w;
        if(open&&j!==1){
          rect(x,y+6,w-2,h-11,1,"#463127");
          for(let k=0;k<3;k++) {
            const base=y+39+k*36;
            board(x,base,w-1,4);
            for(let i=0;i<4;i++){
              const ht=14+(seed+i*7+k*5)%15;
              rect(x+4+i*8,base-ht,7,ht,1,[pearl,accent,textile,wood][i]);
            }
          }
        }else{
          const n=low?1:has(/클래식/)?2:1+(seed+j)%3;
          for(let i=0;i<n;i++){
            const r=(h-10)/n,t=y+6+i*r;
            board(x,t,w-2,r-2,has(/화이트|모듈/)?pearl:oak);
            rect(x+w*.32,t+6,w*.36,3,1,has(/클래식/)?gold:black);
          }
        }
      }
    }


    function appliances() {
      const enamel=has(/화이트/)?pearl:has(/스테인리스|메탈/)?steel:has(/블랙/)?black:accent;
      const glass = gradient("glass","#141921 #3e5060 #18212b #0e141d",.9,.65);
      const windowTint=gradient("window","#72a5b7ab #efffffce #679db185 #c4edff8e #407699b0");
      const housing=gradient("housing","#f7f9fa #ccd1d6 #edf2f6 #a8adb3",.18,1);
      const wire=pattern("holes",4,'<circle cx="2" cy="2" r="1" fill="#000" opacity=".6"/>');
      const knob=(x,y,r)=>{
        oval(x,y+1,r+1,r+1,ink);oval(x,y,r,r,steel);
        oval(x,y,r-2,r-2,housing);seam("M"+x+" "+(y-r+2)+"v4",ink,1.4,1);
      };
      const display=(x,y)=>{
        rect(x,y,29,11,2,ink);
        for (let i=0;i<4;i++) rect(x+4+i*6,y+3,3,5,.6,"none","#73e2d9",.85);
      };
      if(category==="냉장고") {
        const mini=has(/원룸/), french=has(/프렌치/), quad=has(/4도어|매직/);
        const retro=has(/레트로/), smart=has(/정수기|스마트/);
        const width=has(/슬림/)?74:french||quad?126:98, h=mini?116:176;
        const y=100-h/2, x=100-width/2, top=has(/김치/)?68:quad||french?99:mini?36:55;
        const face=retro?accent:has(/메탈/)||brand==="lg"?steel:housing;
        group("translate("+x+" "+y+")",()=>{
          rect(5,5,width,h-5,retro?13:5,black);
          rect(0,0,width,h,retro?14:5,ink);
          const door=(x,y,w,h)=>{
            rect(x,y,w,h,retro?12:3,face);
            rect(x+1,y+1,w-2,h-3,retro?10:2,sheen);
            seam("M"+(x+4)+" "+(y+3)+"h"+(w-8),chalk,1.25,.9);
          };
          if(french||quad){
            for(const side of [0,1]){
              const dx=side*(width/2+1);
              door(dx,0,width/2-1,top);
              if(quad)door(dx,top+3,width/2-1,h-top-3);
              rect(width/2+(side?4:-8),46,4,48,2,steel,ink,.5);
            }
            if(french){door(0,top+3,width,h-top-3);rect(12,top+10,width-24,4,2,steel,ink,.7);}
          }else{
            door(0,0,width,top);door(0,top+3,width,h-top-3);
            if (retro)for(const a of [top-12,top+10])rect(7,a,30,5,2,steel,ink,.6);
            else if(!has(/빌트인/))for(const a of [top-27,top+8])rect(5,a,4,21,2,steel,ink,.5);
          }
          if(smart||has(/매직/)){
            rect(15,top+10,32,47,3,glass);display(16,top+11);rect(20,top+27,22,25,3,black);
          }else if(brand==="lg"||has(/4도어/))rect(width-31,22,9,46,2,glass);
          if(has(/김치/)) for(const a of [top+36,top+72])rect(0,a,width,4,1,black);
          rect(width-29,10,19,3,1,"#646a71");
          rect(7,h-1,10,4,1,ink);rect(width-17,h-1,10,4,1,ink);
        });return;
      }
      if(category==="다리미") {
        if(has(/스탠드/)){
          rect(94,29,8,128,3,steel);rect(91,89,14,11,3,black);
          seam("M52 161C7 108 40 85 55 49",black,6,1);
          path("M48 51Q48 20 77 23H124Q146 24 151 52L134 57L115 42H79L64 58Z",enamel);
          seam("M65 49L97 25L136 48",chalk,2,.76);rect(83,14,33,14,5,black);
          rect(38,146,121,36,15,black);rect(48,128,96,42,16,enamel);
          rect(62,132,56,32,9,windowTint);knob(131,151,9);return;
        }
        if(has(/수직/)) {
          rect(76,57,47,110,18,pearl);rect(70,122,61,60,15,enamel);
          rect(45,27,100,57,20,enamel);oval(49,55,17,32,steel);oval(47,55,13,26,wire);
          rect(89,89,12,19,6,black);return;
        }
        group(has(/미니/)? "translate(21 17) scale(.8)":"rotate(-7 100 100)",()=>{
          seam("M167 95Q186 90 188 128",black,5,1);
          path("M71 89Q86 44 116 45H148Q166 45 169 72L175 135H150L149 78Q142 58 119 65L82 98Z",pearl,"#29344055");
          path("M68 89Q86 48 115 46L147 46Q160 47 164 59L117 58Q97 59 86 89Z",enamel);
          rect(77,57,21,9,3,black);rect(112,82,24,12,4,steel);
          path("M10 137Q42 94 80 80Q93 75 110 97L147 94L158 82L176 135Z",enamel,ink,.7);
          path("M44 126Q89 81 104 100Q120 109 151 99L156 126Z",windowTint);
          seam("M70 118H145",chalk,1.6,.8,"4 3");
          path("M10 133L177 130L178 145H8Z",steel,ink,.7);rect(11,140,165,6,2,black);
          oval(164,105,4,6,"#f69345");
        });return;
      }
      if(category==="전기포트") {
        const retro=has(/레트로|클래식/);
        if(retro)seam("M55 87Q48 -9 128 30Q152 39 142 88",black,12,1);
        else seam("M132 58Q196 43 172 113Q160 144 138 140",black,13,1);
        path("M63 69L15 50Q34 91 59 113Z",steel);seam("M17 51L60 65",ink,3,.8);
        path(retro?"M66 60H125Q168 97 161 158H33Q24 106 66 60Z":"M55 45Q99 34 137 46L149 153Q143 170 50 160L45 152Z",enamel,ink,1);
        oval(96,retro?60:45,retro?33:41,8,black);
        rect(83,retro?45:30,26,13,6,steel);
        if(retro)knob(94,105,17);
        else {rect(92,67,17,67,9,glass);for(let i=0;i<6;i++)rect(94,76+i*9,7,1,.5,chalk);}
        rect(38,152,118,17,7,black);rect(44,152,106,4,2,steel);rect(116,160,15,3,1,"#82f8f9");return;
      }
      if(category==="블렌더") {
        if(has(/핸드/)){
          group("rotate(13 100 100)",()=>{
            rect(78,12,44,92,20,black);rect(81,19,38,70,17,enamel);
            knob(100,45,10);rect(95,99,10,69,4,steel);
            path("M73 182Q76 151 100 154Q124 151 127 182Z",steel);
          });return;
        }
        seam("M125 37Q185 26 154 86L126 101",steel,9,1);
        path("M52 33L136 33L127 118H70L61 50L45 37Z",windowTint,"#627e8c",1.5);
        path("M64 61L132 61L126 115H71Z",enamel);
        oval(98,61,34,6,"#ffffff88");path("M64 39L77 110H82L76 38Z","#fff8");
        for(let i=0;i<6;i++)rect(104,50+i*10,i%2?8:14,1.5,.6,chalk);
        rect(51,22,90,13,4,black);rect(81,13,31,10,3,steel);rect(67,112,63,15,4,black);
        path("M63 121H134Q150 158 143 183H54Q49 152 63 121Z",has(/프로|유리/)?steel:enamel,ink,1);
        rect(54,175,89,9,3,black);
        if(has(/타이머|다기능/)){display(83,134);for(const x of [80,99,118])knob(x,159,6);}
        else knob(98,147,17);
        return;
      }
      if(category==="가스레인지") {
        const burners=seed%3===0?2:4;
        group(burners===2?"translate(0 26) scale(1 .79)":"translate(0 0)",()=>{
          rect(13,26,174,150,10,black);rect(14,23,172,146,10,seed%2?steel:glass);
          for(const x of [58,142]) for(const y of burners===2?[85]:[59,122]){
            const r=burners===2?35:((x+y)%5+22);
            oval(x,y,r+2,r+2,black,steel,2);oval(x,y,r-6,r-6,steel);oval(x,y,r-10,r-10,ink);
            for(const deg of [0,90,180,270])group("rotate("+deg+" "+x+" "+y+")",()=>{
              rect(x-2,y-r-5,5,19,1,ink);rect(x-1,y-r-5,1,15,.5,"#687181");
            });
          }
          for(let j=0;j<burners;j++)knob(100+(j-(burners-1)/2)*26,157,7);
        });return;
      }
      const oven=category==="오븐", touch=has(/터치|자동 조리|컨벡션/);
      group(oven?"translate(20 22)":has(/컴팩트/)?"translate(25 50) scale(.82 .87)":"translate(9 43)",()=>{
        const w=oven?160:182,h=oven?154:113, left=10,top=oven?38:10;
        const door=oven?140:121;
        rect(0,0,w,h,6,has(/화이트/)?pearl:steel,ink,.9);
        rect(left,top,door,h-top-10,5,black);
        rect(17,top+13,door-24,h-top-35,3,glass);
        rect(18,top+14,door-26,h-top-37,3,wire);
        if(oven){
          if(has(/로티세리/)){
            oval(76,92,30,30,black,steel,2);
            for(const angle of [0,90,180,270]) group("rotate("+angle+" 76 92)",()=>oval(87,85,11,6,steel));
            rect(20,90,109,4,2,steel);
          }else for(const y of [79,99,119])rect(24,y,102,3,1,steel);
          rect(15,43,129,7,3,steel);
          if(touch){
            rect(9,7,142,24,3,black);
            for(const x of [24,39,54,106,121,136])oval(x,19,3,3,"none",chalk);
          } else {knob(27,19,10);knob(133,19,10);}
          display(65,14);
        }else{
          rect(119,22,7,68,3,steel);
          rect(137,9,37,94,4,black);display(141,17);
          if(touch)for(let i=0;i<12;i++)rect(144+i%3*9,37+Math.floor(i/3)*11,6,5,1,housing);
          else for(const y of [50,80])knob(155,y,11);
          rect(142,92,26,6,2,steel);
        }
        path(oven?"M25 54H74L44 126H25Z":"M22 24H67L37 81H22Z","#ffffff16");
      });
    }

    switch (category) {
      case "소파": case "침대": case "식탁": case "식탁 의자": case "수납장": case "가구": case "매트리스": furniture(); break;
      case "다리미": case "전기포트": case "가스레인지": case "전자레인지": case "오븐": case "블렌더": case "냉장고": appliances(); break;
      case "정장": case "아웃도어 재킷": garment(); break;
      case "구두": case "운동화": footwear(); break;
      case "가방": case "지갑": handbag(); break;
      case "주얼리": jewelry(); break;
      case "타이어": case "자동차 휠": tire(); break;
      case "손목시계": watch(); break;
      case "스마트폰": case "태블릿": case "휴대폰 케이스": mobile(); break;
      case "노트북": case "모니터": case "TV": display(); break;
      case "데스크톱": case "게임기": computer(); break;
      case "헤드폰": case "휴대폰 액세서리": case "마이크": case "서브우퍼": case "차량용 스피커": case "휴대용 스피커": audio(); break;
      case "게임 컨트롤러": case "게임 타이틀": gaming(); break;
      case "유선 전화기": case "차량 경보기": case "단속 카메라 감지기": case "카오디오": phones(); break;
      case "블랙박스": case "디지털 카메라": case "캠코더": photo(); break;
      case "디지털 피아노": case "키보드": case "마우스": case "프린터": peripheral(); break;
      case "CPU": case "메인보드": case "메모리 모듈": case "메모리 카드": circuits(); break;
      case "외장 저장장치": case "하드디스크": case "파워 서플라이": case "공유기": case "케이블·충전기": storage(); break;
      case "향수": case "메이크업": case "헤어케어": case "스포츠 영양제": cosmetics(); break;
      case "헤어 스타일러": case "바리캉": styler(); break;
      case "선글라스": case "콘택트렌즈": case "여행 가방": accessories(); break;
      case "자동차 부품": case "자동차 시트 커버": case "자동차 배터리": case "차량용 공기주입기": motoring(); break;
      case "용접기": case "발전기": case "고압 세척기": case "펌프": machinery(); break;
      case "수공구": case "전동 톱": case "전동 드릴": case "전동 공구": tools(); break;
      case "자전거": case "전동 킥보드": case "인라인스케이트": case "운동기구": transport(); break;
      case "러그·카펫": case "베개": case "아기 침구": linen(); break;
      case "조명": case "다림판": case "양변기": case "체중계": housewares(); break;
      case "도서": case "만화책": case "아동 도서": books(); break;
      case "유모차": case "아기 그네": case "기저귀": nursery(); break;
      case "유아용 전동차": case "자동차 장난감": case "완구": case "장난감": case "블록 장난감": toys(); break;
      case "보온병": case "식기": case "유리잔": case "주방용품": case "조리도구": tableware(); break;
      case "냄비": case "냄비·프라이팬": case "멀티쿠커": case "전기레인지": case "전기 그릴": case "주방 후드": cookware(); break;
      case "커피 머신": case "토스터": case "고기 분쇄기": case "핸드믹서": kitchen(); break;
      case "세탁기": case "식기세척기": laundry(); break;
      case "에어컨": case "온수기": case "보일러": case "가습기": case "온풍기": climate(); break;
      case "재봉틀": sewing(); break;
      case "청소기": vacuum(); break;
      case "기타":
      default: packaging(); break;
    }
    // 목록에서 쓰지 않는 재질까지 카드마다 DOM으로 만들지 않는다.
    for(const ref of new Set(art.match(/url\(#[^)]+\)/g))) defs+=materials.get(ref) || "";
    svg.innerHTML = "<defs>" + defs + '</defs><g stroke-linecap="round" stroke-linejoin="round">' + art + "</g>";
    return model;
  }

  // 실제 카드 제목과 가격만 사용한다. 같은 줄에서 이름이 겹칠 때 가격대를 표시한다.
  function homeCaption(card, category, brand, title, duplicate) {
    const hasBrand = brand && title.toLowerCase().startsWith(brand);
    const feature = (hasBrand ? title.slice(brand.length) : title).replace(category, "").trim();
    const price = card.parentElement.querySelector(".shelf-card-price")?.textContent || "";
    const amount = price.startsWith("$") ? Number(price.slice(1).replaceAll(",", "")) : NaN;
    const range = Number.isFinite(amount) && amount >= 100 ? "$" + Math.floor(amount / 100) * 100 + "대" : "";
    const caption = document.createElement("span");
    caption.className = "art-caption";
    const wordmark = document.createElement("strong");
    wordmark.textContent = hasBrand ? title.slice(0, brand.length) : brand || category;
    const badge = document.createElement("span");
    badge.textContent = duplicate && range ? range : feature || range || category;
    caption.append(wordmark, badge);
    return { caption, alternate: Math.floor(amount / 100) % 2 === 0 };
  }

  const home = document.body.classList.contains("picks-home");
  const cart = document.getElementById("store-cart-items");
  const products = cart ? new Map(JSON.parse(document.getElementById("store-products")?.textContent || "[]")
    .map(product => [String(product.id), product])) : new Map();

  function illustrate(thumbnail, titles) {
    const card = thumbnail.parentElement;
    // Django 상세 주소의 상품 ID는 경로에 있다. 재생 시각 쿼리는 그림에 영향을 주지 않는다.
    const link = card.matches("a") ? card : card.querySelector(".cart-item-name");
    const id = thumbnail.dataset.productId || link?.pathname.match(/\/store\/products\/([^/]+)\/$/)?.[1];
    const product = products.get(id);
    const category = thumbnail.dataset.category || product?.category_display ||
      card.querySelector(".product-meta, .shelf-card-category")?.textContent.trim();
    if (!category) {
      globalThis.shopDisplay?.picture(thumbnail, id);
      return;
    }
    const rawBrand = thumbnail.dataset.brand || card.dataset.brand || product?.brand ||
      card.querySelector(".product-info")?.dataset.brand || card.querySelector(".brand-name")?.textContent;
    const brand = (rawBrand || "").trim().toLowerCase().replace(/^unknown$/, "");
    const seed = hash(id || brand + category);
    const hue = Object.hasOwn(colors, brand) ? colors[brand] : hash(brand || category) % 360;
    const title = card.querySelector("h3, #detail-title, .shelf-card-name, .cart-item-name, .receipt-item-info strong")
      ?.textContent.trim() || "";
    const wide = home && card.closest("#recommendation-shelf, #popular-shelf");
    const caption = wide && homeCaption(card, category, brand, title, titles.get(title) > 1);
    const phone = wide && category === "스마트폰";
    const angle = phone ? (caption.alternate ? -9 : 12) : undefined;
    const stage = document.createElement("span");
    stage.className = "lp-stage";
    stage.append(drawVector(category, brand, seed, title, angle));

    thumbnail.setAttribute("aria-hidden", "true");
    thumbnail.style.setProperty("--lp-hue", hue);
    thumbnail.style.setProperty("--lp-paint", hue + (seed % 5 - 2) * 6);
    thumbnail.classList.add("lp-art");
    if (wide) {
      thumbnail.classList.add("product-art", "lp-wide");
      if (phone) {
        thumbnail.classList.add("phone-art");
        if (caption.alternate) thumbnail.classList.add("art-alt");
        if (/폴더블/.test(title)) thumbnail.classList.add("lp-fold");
      }
      thumbnail.append(caption.caption);
    } else if (card.closest("#recent-shelf, .cart-items, .receipt-items")) {
      thumbnail.classList.add("lp-compact");
    } else if (card.classList.contains("shelf-card-link")) {
      thumbnail.classList.add("lp-small");
    }
    thumbnail.querySelector(".category-icon")?.remove();
    thumbnail.append(stage);
    globalThis.shopDisplay?.picture(thumbnail, id);
  }

  function renderArt(root) {
    const thumbnails = root.querySelectorAll(".category-thumbnail:not(.lp-art)");
    if (!thumbnails.length) return;
    const titles = new Map();
    if (home) {
      for (const name of root.querySelectorAll(".shelf-card-name")) {
        const title = name.textContent.trim();
        titles.set(title, (titles.get(title) || 0) + 1);
      }
    }
    for (const thumbnail of thumbnails) {
      illustrate(thumbnail, titles);
    }
  }

  // 추천의 원인을 추정하지 않고 실제 최근 조회 목록의 첫 분류만 안내한다.
  function updateContext() {
    const badge = document.querySelector(".pick-context");
    if (!badge) return;
    const category = document.querySelector("#recent-shelf:not([hidden]) .shelf-card-category")?.textContent.trim();
    const visible = category && document.querySelector("#recommendation-shelf:not([hidden]) .shelf-card");
    badge.textContent = visible ? "최근 본 " + category : "";
    badge.hidden = !visible;
  }

  // 추천·최근 본 상품·장바구니의 목록 교체만 관찰한다. 링크와 노출을 추적하는 카드 노드는 유지한다.
  const observer = new MutationObserver(records => {
    for (const list of new Set(records.map(record => record.target))) renderArt(list);
    if (home) updateContext();
  });
  for (const list of document.querySelectorAll("[data-shelf-items], #store-cart-items")) {
    observer.observe(list, { childList: true });
    renderArt(list);
  }
  renderArt(document);
  if (home) updateContext();
})();
