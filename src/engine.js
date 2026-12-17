// This context has no filesystem, network, browser, or Node bindings. All model
// bytes come from the verified manifest. Rust decodes and orients the pixels.
globalThis.self=globalThis;
globalThis.URL=class {
  constructor(path,base='file:///models/'){
    this.origin='file://';this.href=path.startsWith('file:')?path:base+path;
  }
};
globalThis.location={href:'file:///models/',origin:'file://'};
globalThis.performance={timeOrigin:0,now:()=>Date.now()};
globalThis.navigator={hardwareConcurrency:1,userAgent:'Personal Storage'};
globalThis.queueMicrotask=f=>Promise.resolve().then(f);
globalThis.setTimeout=f=>{queueMicrotask(f);return 0};
globalThis.clearTimeout=()=>{};
globalThis.TextDecoder=class {
  decode(input) {
    const u=new Uint8Array(input.buffer||input,input.byteOffset||0,input.byteLength);
    let raw='';
    for(let i=0;i<u.length;i+=8192)raw+=String.fromCharCode(...u.subarray(i,i+8192));
    try{return decodeURIComponent(escape(raw))}catch{return raw}
  }
};
globalThis.TextEncoder=class {
  encode(s){return Uint8Array.from(unescape(encodeURIComponent(s)),c=>c.charCodeAt(0))}
};
globalThis.assets=Object.create(null);
globalThis.fetch=async path=>{
  const bytes=assets[path.split('/').pop()];
  if(!bytes)throw Error('缺少本地模型资源');
  const text=()=>new TextDecoder().decode(bytes);
  return {ok:true,status:200,arrayBuffer:async()=>bytes.buffer,text:async()=>text(),json:async()=>JSON.parse(text())}
};
globalThis.ImageData=class {
  constructor(data,width,height){Object.assign(this,{data,width,height})}
};
globalThis.OffscreenCanvas=class {};
globalThis.importScripts=()=>{};
async function pixels(blob){return new ImageData(new Uint8ClampedArray(blob.data.buffer),blob.width,blob.height)}

let ocrEngine;
async function ocr({width,height,data}) {
  if (!ocrEngine) {
    const t=await TesseractCore({print:()=>{},printErr:()=>{}});
    for(const lang of ['chi_sim','eng'])t.FS.writeFile('/'+lang+'.traineddata',assets[lang]);
    const api=new t.TessBaseAPI();
    if(api.Init(null,'chi_sim+eng',1)!==0)throw Error('无法加载内置 OCR 语言包');
    api.SetVariable('tessedit_pageseg_mode','11');
    ocrEngine={t,api};
  }
  const {t,api}=ocrEngine;
  const ptr=t._malloc(data.length);
  try {
    t.HEAPU8.set(data,ptr);
    api.SetImage(ptr,width,height,4,width*4);
    api.SetSourceResolution(300);
    if(api.Recognize(null)!==0)throw Error('图片文字识别失败');
    const text=api.GetUTF8Text().replace(/(\p{Script=Han})[ \t]+(?=\p{Script=Han})/gu,'$1').trim();
    // Tesseract's box format uses bottom-left coordinates. Map the symbols
    // to the normalized string, never interpolate boxes for missing glyphs.
    const symbols=api.GetBoxText(0).trimEnd().split('\n');
    const boxes=[];
    let pos=0;
    for(const row of symbols) {
      const parts=/^(.+?) (\d+) (\d+) (\d+) (\d+) \d+$/.exec(row);
      if(!parts)continue;
      const [,symbol,l,b,r,top]=parts;
      const at=text.indexOf(symbol,pos);
      if(at<0)continue;
      pos=at+symbol.length;
      boxes.push([at,pos,+l,height-top,+r,height-b]);
    }
    return {text,width,height,boxes};
  } finally {api.Clear();t._free(ptr)}
}
async function perform({kind,query,width,height},data) {
  const image={data,width,height};
  if(kind==='ocr')return ocr(image);
  if(kind==='faces')return faces(image);
  if(kind==='text')return text(query);
  if(kind==='semantic'||kind==='scenes')return classify(image,kind==='scenes');
  throw Error('未知的分析类型');
}
