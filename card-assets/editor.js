const $ = id => document.getElementById(id);
const canvas = $("canvas");
const W = 1080, H = 1350;
const images = new Map();
const undo = [];
let project, page = 0, selected = -1, dragging, paintVersion = 0, loadVersion = 0;
const card = () => project.cards[page];
const layer = () => card().layers[selected];
const status = message => { $("status").textContent = message; };
const blank = () => ({title:"",source:"",cards:Array.from({length:4},()=>({background:"#11141b",image:"",layers:[]}))});
const remember = () => { undo.push(structuredClone(project)); if(undo.length>30) undo.shift(); };
const bound = (value,min,max) => Math.max(min,Math.min(max,value));
function fit(box) {
    box.w=bound(box.w,24,W);box.h=bound(box.h,24,H);
    box.x=bound(box.x,0,W-box.w);box.y=bound(box.y,0,H-box.h);
}
function imageFor(src) {
    if (!images.has(src)) {
        const img = new Image();
        img.src = src;
        images.set(src,img.decode().then(()=>img).catch(()=>null));
    }
    return images.get(src);
}
function cover(ctx,img,x,y,w,h) {
    const factor=Math.max(w/img.width,h/img.height);
    const sw=w/factor,sh=h/factor;
    ctx.drawImage(img,(img.width-sw)/2,(img.height-sh)/2,sw,sh,x,y,w,h);
}
function textLines(ctx,text,width) {
    const result=[];
    for(const paragraph of text.split("\n")){
        let line="";
        for(const ch of paragraph){
            if(line&&ctx.measureText(line+ch).width>width){ result.push(line);line=""; }
            line+=ch;
        }
        result.push(line);
    }
    return result;
}
function drawText(ctx,box) {
    let size=box.size, lines=[];
    do {
        ctx.font=`${box.weight} ${size}px "${box.font === "serif" ? "Noto Serif CJK KR" : "Noto Sans CJK KR"}", ${box.font}`;
        lines=textLines(ctx,box.text,box.w);
        if(lines.length*size*1.26<=box.h||size<=2)break;
        size=Math.max(2,Math.floor(size*.92));
    } while(true);
    ctx.textBaseline="top";ctx.fillStyle=box.color;ctx.textAlign=box.align;
    const x=box.x+(box.align==="center"?box.w/2:box.align==="right"?box.w:0);
    for(let i=0;i<lines.length;i++)ctx.fillText(lines[i],x,box.y+i*size*1.26,box.w);
}
async function draw(target,which,mark=-1) {
    const ctx=target.getContext("2d");
    ctx.fillStyle=which.background;ctx.fillRect(0,0,W,H);
    if(which.image){
        const image=await imageFor(which.image);
        if(image)cover(ctx,image,0,0,W,H);
    }
    for(const box of which.layers){
        if(box.kind==="text")drawText(ctx,box);
        else {
            const image=await imageFor(box.src);
            if(image)ctx.drawImage(image,box.x,box.y,box.w,box.h);
        }
    }
    if(mark>=0&&which.layers[mark]){
        const b=which.layers[mark];
        ctx.strokeStyle="#c7f782";ctx.lineWidth=5;ctx.strokeRect(b.x,b.y,b.w,b.h);
        ctx.fillStyle="#c7f782";ctx.fillRect(b.x+b.w-24,b.y+b.h-24,24,24);
    }
}
async function paint() {
    const version=++paintVersion;
    const frame=document.createElement("canvas");frame.width=W;frame.height=H;
    await draw(frame,structuredClone(card()),selected);
    if(version===paintVersion)canvas.getContext("2d").drawImage(frame,0,0);
}
const textFields=["text","font","size","color","weight","align"];
function refresh(){
    $("title").value=project.title;$("source").value=project.source;
    $("background").value=card().background;
    $("position").textContent=`${page+1} / 4`;
    $("layers").replaceChildren(new Option("선택 없음","-1"),...card().layers.map((e,i)=>new Option(e.kind==="text"?e.text.split("\n")[0].slice(0,35):"이미지 "+(i+1),i)));
    $("layers").value=selected;
    const box=layer();
    $("text-tools").hidden=box?.kind!=="text";
    $("replace-tools").hidden=box?.kind!=="image";
    $("dimensions").hidden=!box;
    if(box){
        $("width").value=box.w;$("height").value=box.h;
        if(box.kind==="text")for(const id of textFields)$(id).value=box[id];
    }
    paint();
}
function replace(next,keepHistory=true){if(keepHistory)remember();project=next;page=0;selected=-1;refresh();}
function changePage(delta){page=bound(page+delta,0,3);selected=-1;refresh();}
$("prev").onclick=()=>changePage(-1);$("next").onclick=()=>changePage(1);
for(const [id,delta] of [["earlier",-1],["later",1]])$(id).onclick=()=>{
    const next=page+delta;if(next<0||next>3)return;
    remember();[project.cards[page],project.cards[next]]=[project.cards[next],project.cards[page]];
    page=next;refresh();
};
$("layers").onchange=()=>{selected=Number($("layers").value);refresh();};
$("blank").onclick=()=>replace(blank());
for (const [id, file, message] of [
    ["example", "example.json", "대표 기사를 불러왔습니다."],
    ["samsung", "samsung.json", "삼성 보도 카드를 불러왔습니다."]
]) {
    $(id).onclick = async () => {
        const version = ++loadVersion;
        try {
            const sample = await api("/card-assets/" + file);
            if (version !== loadVersion) return;
            replace(sample);
            status(message);
        } catch (error) {
            if (version === loadVersion) status(error.message);
        }
    };
}
$("undo").onclick=()=>{if(undo.length)replace(undo.pop(),false);};
for(const id of ["title","source"])$(id).onchange=()=>{remember();project[id]=$(id).value;};
$("background").onchange=()=>{remember();card().background=$("background").value;paint();};
for(const id of textFields)$(id).onchange=()=>{
    if(layer()?.kind!=="text")return;
    remember();layer()[id]=id==="size"?bound(Number($(id).value)||12,12,240):$(id).value;
    refresh();
};
for(const [id,key] of [["width","w"],["height","h"]])$(id).onchange=()=>{
    if(!layer())return;
    remember();layer()[key]=Number($(id).value)||24;fit(layer());refresh();
};
$("add-text").onclick=()=>{
    remember();
    card().layers.push({kind:"text",text:"새 문구",font:"sans-serif",size:64,color:"#ffffff",weight:"700",align:"left",x:90,y:110,w:900,h:180});
    selected=card().layers.length-1;refresh();
};
$("delete-layer").onclick=()=>{if(layer()){remember();card().layers.splice(selected,1);selected=-1;refresh();}};
function point(event){const b=canvas.getBoundingClientRect();return{x:(event.clientX-b.left)*W/b.width,y:(event.clientY-b.top)*H/b.height};}
canvas.onpointerdown=event=>{
    const p=point(event), current=layer();
    const resize=current&&Math.abs(p.x-current.x-current.w)<32&&Math.abs(p.y-current.y-current.h)<32;
    if(!resize)selected=card().layers.findLastIndex(b=>p.x>=b.x&&p.x<=b.x+b.w&&p.y>=b.y&&p.y<=b.y+b.h);
    refresh();if(!layer())return;
    remember();dragging={p,base:{...layer()},resize};canvas.setPointerCapture(event.pointerId);
};
canvas.onpointermove=event=>{
    if(!dragging)return;
    const {p,base,resize}=dragging,now=point(event);
    const dx=Math.round(now.x-p.x),dy=Math.round(now.y-p.y),box=layer();
    if(resize){box.w=base.w+dx;box.h=base.h+dy;}
    else{box.x=base.x+dx;box.y=base.y+dy;}
    fit(box);$("width").value=box.w;$("height").value=box.h;paint();
};
canvas.onlostpointercapture=()=>{dragging=null;};
function readFile(file) {
    return new Promise((resolve,reject)=>{
        const r=new FileReader();r.onload=()=>resolve(r.result);r.onerror=reject;r.readAsDataURL(file);
    });
}
for(const id of ["add-image","replace-image","flattened"])$(id).onchange=async()=>{
    const file=$(id).files[0];$(id).value="";if(!file)return;
    try{
        if(!/^image\/(png|jpeg|webp)$/.test(file.type)||file.size>2500000)throw Error("PNG, JPEG, WebP 이미지를 2.5MB 이하로 선택해 주세요.");
        const src=await readFile(file),img=await imageFor(src);if(!img)throw Error("이미지를 읽을 수 없습니다.");
        remember();
        if(id==="flattened")card().image=src;
        else if(id==="replace-image"&&layer()?.kind==="image")layer().src=src;
        else {
            const ratio=Math.min(900/img.width,620/img.height,1);
            const box={kind:"image",src,x:90,y:550,w:Math.max(24,Math.round(img.width*ratio)),h:Math.max(24,Math.round(img.height*ratio))};
            card().layers.push(box);selected=card().layers.length-1;
        }
        refresh();
    }catch(e){status(e.message);}
};
async function api(url,method="GET",body){
    const r=await fetch(url,{method,headers:method==="GET"?{}:{"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body)});
    if(!r.ok) throw Error((await r.json().catch(()=>null))?.error||"요청을 완료하지 못했습니다.");
    return r.status===204?null:r.json();
}
$("save").onclick=async()=>{try{await api("/admin/project","PUT",project);status("저장했습니다.");}catch(e){status(e.message);}};
$("load").onclick = async () => {
    const version = ++loadVersion;
    try {
        const saved = await api("/admin/project");
        if (version !== loadVersion) return;
        if (saved) replace(saved);
        status(saved ? "저장 내용을 불러왔습니다." : "저장한 카드가 없습니다.");
    } catch (error) {
        if (version === loadVersion) status(error.message);
    }
};
$("remove").onclick=async()=>{if(!confirm("저장된 카드뉴스를 삭제할까요?"))return;try{await api("/admin/project","DELETE");replace(blank());status("삭제했습니다.");}catch(e){status(e.message);}};
$("logout").onclick=async()=>{await api("/admin/logout","POST",{});location.reload();};
$("export").onclick=async()=>{
    try{
        const output=document.createElement("canvas");output.width=W;output.height=H;
        const number=page+1;
        await document.fonts.ready;
        await draw(output,structuredClone(card()));
        const png=output.toDataURL("image/png");
        await api("/admin/export","POST",{png,number});
        const link=document.createElement("a");link.href=png;link.download=`dongne-card-${number}.png`;link.click();
        status("PNG를 저장했습니다.");
    }catch(e){status(e.message);}
};
async function publicationStatus() {
    const published = await api("/cardnews/data");
    $("publication-link").hidden = !published;
    $("unpublish").disabled = !published;
}
$("publish").onclick = async () => {
    const button = $("publish");
    button.disabled = true;
    try {
        const response = await fetch("/admin/project");
        if (!response.ok) throw Error("저장한 카드를 불러오지 못했습니다.");
        const saved = await response.json();
        if (!saved) throw Error("먼저 카드뉴스를 저장해 주세요.");
        await document.fonts.ready;
        const cards = [];
        const frame = document.createElement("canvas");
        frame.width = W; frame.height = H;
        for (const savedCard of saved.cards) {
            await draw(frame, savedCard);
            cards.push(frame.toDataURL("image/png"));
        }
        await api("/admin/publish", "POST", {revision:response.headers.get("X-Card-Revision"), cards});
        await publicationStatus();
        status("저장한 카드 4장을 공개했습니다. 독자 화면 열기에서 확인할 수 있습니다.");
    } catch (error) {
        status(error.message);
    } finally {
        button.disabled = false;
    }
};
$("unpublish").onclick = async () => {
    if (!confirm("독자 화면에서 카드뉴스를 내릴까요?")) return;
    try {
        await api("/admin/publish", "DELETE");
        await publicationStatus();
        status("공개를 내렸습니다.");
    } catch (error) {
        status(error.message);
    }
};
project=blank();refresh();$("load").click();
publicationStatus().catch(()=>{ $("unpublish").disabled=true; });
