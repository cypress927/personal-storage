'use strict';
// Each worker loads one engine. All assets are from a fixed, verified local
// manifest. Serial inference bounds peak memory and avoids duplicated loads.
let queue=Promise.resolve();
self.onmessage=({data:{id,mode,payload}})=>{
  queue=queue.then(async()=>{
    try {
      const value = mode==='faces' ? await faces(payload) :
        mode==='image' ? await classify(payload) : await text(payload);
      self.postMessage({id,value});
    } catch (error) {
      self.postMessage({id,error:String(error.message||error).slice(0,240)});
    }
  });
};

async function pixels(blob, square) {
  if (typeof createImageBitmap==='undefined' || typeof OffscreenCanvas==='undefined')
    throw Error('此浏览器不支持后台图片解码，请使用新版本浏览器重试');
  let bitmap;
  try { bitmap=await createImageBitmap(blob) }
  catch { throw Error('无法解码原图，请确认格式完整或更换支持该格式的浏览器重试') }
  try {
    const ratio=Math.min(1,1280/Math.max(bitmap.width,bitmap.height));
    const w=square||Math.max(1,Math.round(bitmap.width*ratio));
    const h=square||Math.max(1,Math.round(bitmap.height*ratio));
    const surface=new OffscreenCanvas(w,h);
    const ctx=surface.getContext('2d',{willReadFrequently:true});
    ctx.fillStyle='white';
    ctx.fillRect(0,0,w,h);
    ctx.imageSmoothingQuality='high';
    ctx.drawImage(bitmap,0,0,w,h);
    return ctx.getImageData(0,0,w,h);
  } finally { bitmap.close() }
}

let ready=false;
async function faces(blob) {
  if(!ready) {
    if (!self.faceapi) {
      importScripts('/models/face-api.min.js');
      // A worker has no DOM. The detector consumes a tensor, and only ever
      // creates offscreen canvases. Do not shim window or document.
      const unused=class {};
      faceapi.env.setEnv({
        Canvas:OffscreenCanvas, Image:unused, Video:unused, ImageData,
        CanvasRenderingContext2D:unused, createCanvasElement:()=>new OffscreenCanvas(1,1),
        fetch:self.fetch.bind(self)
      });
      await faceapi.tf.setBackend('cpu');
    }
    const nets=faceapi.nets;
    for (const net of [nets.tinyFaceDetector,nets.faceLandmark68TinyNet,nets.faceRecognitionNet]) {
      if(!net.isLoaded) await net.loadFromUri('/models');
    }
    ready=true;
  }
  const image=await pixels(blob);
  const input=faceapi.tf.browser.fromPixels(image);
  try {
    const detections=await faceapi.detectAllFaces(input,
      new faceapi.TinyFaceDetectorOptions({inputSize:512,scoreThreshold:0.5})
    ).withFaceLandmarks(true).withFaceDescriptors();
    const result=[];
    const clamp=value=>Math.max(0,Math.min(1,value));
    for (const {detection,descriptor} of detections) {
      const b=detection.box, x=clamp(b.x/image.width),y=clamp(b.y/image.height);
      const w=clamp((b.x+b.width)/image.width)-x, h=clamp((b.y+b.height)/image.height)-y;
      if(w>0 && h>0 && descriptor.length===128 && descriptor.every(Number.isFinite))
        result.push({box:[x,y,w,h],vector:Array.from(descriptor)});
    }
    return result;
  } finally {input.dispose()}
}

// Chinese CLIP ViT-B/16 quantized ONNX. The upstream combined graph accepts a
// text batch independently of the image batch and exposes both embeddings.
let session, vocab, prompts;
const labels=['人像','多人合影','婴儿','婚礼','聚会','运动','演唱会','宠物猫','狗','鸟','鱼','马','动物','花卉','树木','森林','草地','日落','夜景','蓝天白云','彩虹','海边','湖泊','河流','瀑布','雪景','雪山','沙漠','公园','城市','乡村','街道','建筑','桥梁','古建筑','室内','厨房','卧室','沙发','美食','水果','生日蛋糕','咖啡','汽车','自行车','摩托车','火车','飞机','船','电脑','手机','书本','屏幕截图','文件文档','票据','二维码','绘画','太空'];
async function clip() {
  if(session) return;
  if (!self.ort) {
    importScripts('/models/ort.wasm.min.js');
    ort.env.wasm.numThreads=1;
    ort.env.wasm.wasmPaths=location.origin+'/models/';
  }
  const response=await fetch('/models/vocab.txt');
  if(!response.ok) throw Error('找不到中文词表，请检查本机模型');
  vocab=new Map((await response.text()).split(/\r?\n/).map((s,i)=>[s,i]));
  session=await ort.InferenceSession.create('/models/clip.onnx',{executionProviders:['wasm']});
}

// BERT Chinese tokenization. Han and punctuation tokens stand alone. Other
// runs use greedy WordPiece matching, including the continuation prefix.
function tokenize(raw) {
  const value=raw.normalize('NFC').toLowerCase().normalize('NFD').replace(/\p{Mn}/gu,'');
  const runs=value.match(/[\p{Script=Han}\p{P}\p{S}]|[^\s\p{Script=Han}\p{P}\p{S}\p{C}]+/gu)||[];
  const ids=[vocab.get('[CLS]')];
  for(const word of runs){
    const chars=Array.from(word), pieces=[];
    let start=0;
    while(start<chars.length) {
      let end=chars.length, id;
      while(end>start) {
        id=vocab.get((start?'##':'')+chars.slice(start,end).join(''));
        if(id!==undefined)break;
        end--;
      }
      if(id===undefined){pieces.length=0;pieces.push(vocab.get('[UNK]'));break}
      pieces.push(id);
      start=end;
    }
    ids.push(...pieces);
  }
  ids.push(vocab.get('[SEP]'));
  if (ids.length>52) throw Error('语义描述超过 52 个词元，请缩短后重试');
  return ids;
}
function unit(data) {
  const scale=Math.hypot(...data);
  if (!Number.isFinite(scale) || !scale) throw Error('模型未生成有效的特征');
  return Array.from(data,a=>a/scale);
}
async function run(terms, pixels=new Float32Array(3*224*224)) {
  const batch=terms.map(tokenize), len=Math.max(...batch.map(t=>t.length));
  const ids=new BigInt64Array(len*batch.length), mask=new BigInt64Array(ids.length);
  batch.forEach((t,i)=>t.forEach((n,j)=>{ids[i*len+j]=BigInt(n);mask[i*len+j]=1n}));
  const feed={
    input_ids:new ort.Tensor('int64',ids,[batch.length,len]),
    attention_mask:new ort.Tensor('int64',mask,[batch.length,len]),
    pixel_values:new ort.Tensor('float32',pixels,[1,3,224,224])
  };
  let outputs={};
  try {
    outputs=await session.run(feed,['text_embeds','image_embeds']);
    return {
      texts:batch.map((_,i)=>unit(outputs.text_embeds.data.subarray(i*512,i*512+512))),
      image:unit(outputs.image_embeds.data)
    };
  } finally {
    for(const tensor of [...Object.values(feed),...Object.values(outputs)])tensor.dispose();
  }
}
async function text(query) {
  if (!query||query.length>256) throw Error('请填写简短的中文语义描述');
  await clip();
  return (await run([query])).texts[0];
}
async function classify({blob,withScenes}) {
  const {data}=await pixels(blob,224);
  await clip();
  const area=224*224, input=new Float32Array(3*area);
  const mean=[.48145466,.4578275,.40821073],std=[.26862954,.26130258,.27577711];
  for(let c=0;c<3;c++){
    for(let i=0;i<area;i++)
      input[c*area+i]=(data[4*i+c]/255-mean[c])/std[c];
  }
  const out=await run(!withScenes||prompts?['照片']:labels.map(label=>'一张'+label+'的照片'),input);
  const vector=out.image;
  if(!withScenes)return {scenes:[],vector};
  if(!prompts)prompts=out.texts;
  const ranked=prompts.map((embedding,i)=>({
    name:labels[i],score:embedding.reduce((sum,x,k)=>sum+x*vector[k],0)
  })).sort((a,b)=>b.score-a.score);
  const threshold=Math.max(.34,ranked[0].score-.032);
  const scenes=ranked.slice(0,4).filter(x=>x.score>=threshold).map(x=>x.name);
  return {scenes,vector};
}
