const jsonHeaders = {"Content-Type":"application/json; charset=utf-8","Cache-Control":"no-store"};
const encoder = new TextEncoder();
const empty = headers => new Response(null,{status:204,headers});
const result = (body,status=200,headers={}) => Response.json(body,{status,headers:{...jsonHeaders,...headers}});
const error = (message,status=400) => result({error:message},status);
const hex = bytes => [...new Uint8Array(bytes)].map(byte=>byte.toString(16).padStart(2,"0")).join("");
async function signature(password, value) {
    const key = await crypto.subtle.importKey("raw",encoder.encode(password),{name:"HMAC",hash:"SHA-256"},false,["sign"]);
    return hex(await crypto.subtle.sign("HMAC",key,encoder.encode(value)));
}
function equal(a,b) {
    if(typeof a!=="string"||a.length!==b.length)return false;
    let different=0;
    for(let i=0;i<a.length;i++)different|=a.charCodeAt(i)^b.charCodeAt(i);
    return different===0;
}
async function loggedIn(request,secret) {
    const cookie=request.headers.get("Cookie")||"";
    const match=cookie.match(/(?:^|;\s*)card_session=(\d{10})\.([0-9a-f]{64})(?:;|$)/);
    return !!(match&&Number(match[1])>Date.now()/1000&&equal(match[2],await signature(secret,match[1])));
}
const cookie = (value,age) => `card_session=${value}; Path=/; Max-Age=${age}; HttpOnly; Secure; SameSite=Strict`;
const dataUrl = /^data:image\/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$/;
const sample = /^\/card-assets\/(cover|festival|sauna|skate|samsung-(?:chip|phone|summit|briefing))\.jpg$/;
function imageData(value) {
    const match=typeof value==="string"&&value.match(dataUrl);
    if(!match||match[2].length>10_000_000)throw Error("이미지 형식을 확인해 주세요.");
    const bytes=Uint8Array.from(atob(match[2]),c=>c.charCodeAt(0));
    const type=match[1];
    const valid=type==="png"?bytes.slice(0,8).join(",")==="137,80,78,71,13,10,26,10":
        type==="jpeg"?bytes[0]===255&&bytes[1]===216&&bytes[2]===255:
        String.fromCharCode(...bytes.slice(0,4))==="RIFF"&&String.fromCharCode(...bytes.slice(8,12))==="WEBP";
    if(!valid)throw Error("이미지 파일을 읽을 수 없습니다.");
    return {bytes,type:"image/"+type};
}
async function storeImage(value,env) {
    if(value===""||sample.test(value)) return value;
    const {bytes,type}=imageData(value);
    const digest=hex(await crypto.subtle.digest("SHA-256",bytes));
    const key="images/"+digest;
    await env.MEDIA.put(key,bytes,{httpMetadata:{contentType:type}});
    return "r2:"+key;
}
async function transformImages(project,convert) {
    for(const card of project.cards) {
        card.image=await convert(card.image);
        for(const layer of card.layers) if(layer.kind==="image")layer.src=await convert(layer.src);
    }
    return project;
}
function validProject(project) {
    return project&&typeof project.title==="string"&&project.title.length<=500&&typeof project.source==="string"&&project.source.length<=2000
        &&Array.isArray(project.cards)&&project.cards.length===4&&project.cards.every(c=>c&&/^#[0-9a-f]{6}$/i.test(c.background)
        &&typeof c.image==="string"&&Array.isArray(c.layers)&&c.layers.length<=40&&c.layers.every(b=>b
        &&["text","image"].includes(b.kind)&&[b.x,b.y,b.w,b.h].every(Number.isFinite)
        &&b.x>=0&&b.y>=0&&b.w>=24&&b.h>=24&&b.x+b.w<=1080&&b.y+b.h<=1350
        &&(b.kind==="image"?typeof b.src==="string":typeof b.text==="string"&&b.text.length<=4000
          &&Number.isFinite(b.size)&&b.size>=12&&b.size<=240&&/^(400|700|900)$/.test(b.weight)
          &&/^#[0-9a-f]{6}$/i.test(b.color)&&["serif","sans-serif"].includes(b.font)
          &&["left","center","right"].includes(b.align))));
}
async function payload(request) {
    if(!request.headers.get("Content-Type")?.startsWith("application/json"))throw Error("JSON 요청이 필요합니다.");
    const text=await request.text();
    if(text.length>24_000_000)throw Error("첨부 이미지 용량을 줄여 주세요.");
    return JSON.parse(text);
}
async function htmlPage(env,request,file) {
    const response=await env.ASSETS.fetch(new URL("/card-assets/"+file,request.url));
    return new Response(response.body,{status:response.status,headers:{
        "Content-Type":"text/html; charset=utf-8","Cache-Control":"no-store",
        "X-Frame-Options":"DENY","X-Content-Type-Options":"nosniff"
    }});
}
async function revision(body) {
    return '"' + hex(await crypto.subtle.digest("SHA-256",encoder.encode(body))) + '"';
}
async function published(env) {
    const row=await env.DB.prepare("SELECT body FROM card_publication WHERE id=1").first();
    return row ? JSON.parse(row.body) : null;
}
function readerSource(value) {
    try {
        const url=new URL(value);
        return ["http:","https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
    } catch {
        return "";
    }
}
async function publish(request,env) {
    const input=await payload(request);
    const row=await env.DB.prepare("SELECT body FROM card_project WHERE id=1").first();
    if(!row || await revision(row.body)!==input.revision) return error("저장한 카드가 바뀌었습니다. 다시 배포해 주세요.",409);
    if(!Array.isArray(input.cards)||input.cards.length!==4)return error("카드 이미지 4장이 필요합니다.");
    const images=input.cards.map(imageData);
    for(const image of images){
        const {bytes,type}=image;
        const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
        if(type!=="image/png"||bytes.length<24||view.getUint32(16)!==1080||view.getUint32(20)!==1350)
            return error("1080×1350 PNG 카드 4장을 다시 만들어 주세요.");
    }
    const project=JSON.parse(row.body);
    const id=crypto.randomUUID().replaceAll("-","");
    const publication={id,title:project.title,source:readerSource(project.source),
        captions:project.cards.map(card=>card.layers.filter(box=>box.kind==="text").map(box=>box.text).join("\n"))};
    await Promise.all(images.map((image,i)=>env.MEDIA.put(`published/${id}/${i+1}.png`,image.bytes)));
    const update=await env.DB.prepare(
        "INSERT INTO card_publication(id,body) SELECT 1,? WHERE EXISTS(SELECT 1 FROM card_project WHERE id=1 AND body=?) ON CONFLICT(id) DO UPDATE SET body=excluded.body"
    ).bind(JSON.stringify(publication),row.body).run();
    if(!update.meta.changes) return error("저장한 카드가 바뀌었습니다. 다시 배포해 주세요.",409);
    return result(publication,201);
}
export default {
    async fetch(request,env) {
        const {pathname,origin}=new URL(request.url);
        const method=request.method;
        if(pathname==="/card-assets/editor.html"||pathname==="/card-assets/login.html")return new Response(null,{status:404});
        if(method==="GET"&&pathname==="/cardnews")return htmlPage(env,request,"reader.html");
        if(method==="GET"&&pathname==="/cardnews/data")return result(await published(env));
        const readerImage=pathname.match(/^\/cardnews\/images\/([0-9a-f]{32})\/([1-4])\.png$/);
        if(method==="GET"&&readerImage){
            const active=await published(env);
            if(active?.id!==readerImage[1])return error("공개된 카드가 없습니다.",404);
            const image=await env.MEDIA.get(`published/${active.id}/${readerImage[2]}.png`);
            return image?new Response(image.body,{headers:{"Content-Type":"image/png","Cache-Control":"no-store","X-Content-Type-Options":"nosniff"}}):error("카드를 찾을 수 없습니다.",404);
        }
        if(pathname==="/")return env.ASSETS.fetch(new Request(new URL("/index.html",request.url),request));
        if(!pathname.startsWith("/admin"))return env.ASSETS.fetch(request);
        if(!env.ADMIN_PASSWORD)return error("관리자 설정을 확인해 주세요.",503);
        if(!["GET","HEAD"].includes(method)&&request.headers.get("Origin")!==origin)return error("관리자 화면에서 다시 시도해 주세요.",403);
        try{
            if(pathname==="/admin/login"&&method==="POST"){
                const {password}=await payload(request);
                const safePassword=typeof password==="string"&&password.length<256?password:"";
                if(!equal(await signature(env.ADMIN_PASSWORD,safePassword),await signature(env.ADMIN_PASSWORD,env.ADMIN_PASSWORD)))
                    return error("비밀번호를 확인해 주세요.",401);
                const expires=String(Math.floor(Date.now()/1000)+28800);
                return empty({"Set-Cookie":cookie(expires+"."+await signature(env.ADMIN_PASSWORD,expires),28800)});
            }
            const allowed=await loggedIn(request,env.ADMIN_PASSWORD);
            if(pathname==="/admin"&&method==="GET")return htmlPage(env,request,allowed?"editor.html":"login.html");
            if(!allowed)return error("관리자 로그인이 필요합니다.",401);
            if(pathname==="/admin/logout"&&method==="POST")return empty({"Set-Cookie":cookie("",0)});
            if(pathname==="/admin/publish"&&method==="POST")return await publish(request,env);
            if(pathname==="/admin/publish"&&method==="DELETE"){
                await env.DB.prepare("DELETE FROM card_publication WHERE id=1").run();
                return empty();
            }
            if(pathname==="/admin/project"){
                if(method==="GET"){
                    const row=await env.DB.prepare("SELECT body FROM card_project WHERE id=1").first();
                    return result(row?await transformImages(JSON.parse(row.body),src=>
                        src.startsWith("r2:")?"/admin/media/"+src.slice(10):src):null,200,row?{"X-Card-Revision":await revision(row.body)}:{});
                }
                if(method==="PUT"){
                    const project=await payload(request);
                    if(!validProject(project))return error("카드 형식과 배치를 확인해 주세요.");
                    await transformImages(project,src=>{
                        const owned=src.match(/^\/admin\/media\/([0-9a-f]{64})$/);
                        return owned?"r2:images/"+owned[1]:storeImage(src,env);
                    });
                    await env.DB.prepare("INSERT INTO card_project(id,body) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body")
                        .bind(JSON.stringify(project)).run();
                    return empty();
                }
                if(method==="DELETE"){
                    await env.DB.prepare("DELETE FROM card_project WHERE id=1").run();
                    let cursor;
                    do {
                        const page = await env.MEDIA.list({prefix:"exports/", cursor});
                        if (page.objects.length) await env.MEDIA.delete(page.objects.map(item => item.key));
                        cursor = page.truncated ? page.cursor : undefined;
                    } while (cursor);
                    return empty();
                }
            }
            const media=pathname.match(/^\/admin\/media\/([0-9a-f]{64})$/);
            if(media&&method==="GET"){
                const image=await env.MEDIA.get("images/"+media[1]);
                return image?new Response(image.body,{headers:{"Content-Type":image.httpMetadata.contentType,"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"}}):error("이미지가 없습니다.",404);
            }
            if(pathname==="/admin/export"&&method==="POST"){
                const {png,number}=await payload(request);
                if(![1,2,3,4].includes(number))return error("카드 번호를 확인해 주세요.");
                const {type,bytes}=imageData(png);
                if(type!=="image/png")return error("PNG만 저장할 수 있습니다.");
                const digest=hex(await crypto.subtle.digest("SHA-256",bytes));
                await env.MEDIA.put(`exports/card-${number}-${digest}.png`,bytes,{httpMetadata:{contentType:type}});
                return empty();
            }
            return error("요청한 화면이 없습니다.",404);
        }catch(err){
            console.error(err);
            return error("요청을 처리하지 못했습니다. 입력 내용을 확인해 주세요.",400);
        }
    }
};
