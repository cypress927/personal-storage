const assert=require("node:assert/strict");

// Encode a short, original movie in the browser. No checked-in media, device
// permissions, codecs installed by the test or network requests off the host.
module.exports=async ({page,btn,nav,dialog})=>{
  await page.setViewportSize({width:1440,height:900});
  await nav("照片空间");
  const media=await page.evaluate(async()=>{
    const probe=document.createElement("video");
    const type=["video/mp4;codecs=avc1.42E01E","video/mp4;codecs=av01.0.05M.08","video/mp4"]
      .find(t=>MediaRecorder.isTypeSupported(t)&&probe.canPlayType(t));
    if(!type)throw Error("此浏览器没有可录制并播放的 MP4 格式");
    const canvas=document.createElement("canvas");
    canvas.width=192;canvas.height=144;
    const ctx=canvas.getContext("2d");
    const draw=i=>{
      ctx.fillStyle=i<6?"#1c7592":"#f3a132";
      ctx.fillRect(0,0,192,144);
      ctx.fillStyle="white";
      ctx.fillRect(24+11*i,52,28,28);
    };
    draw(0);
    const image=canvas.toDataURL().split(",")[1],stream=canvas.captureStream(12);
    try {
      const recorder=new MediaRecorder(stream,{mimeType:type}),chunks=[];
      recorder.ondataavailable=e=>chunks.push(e.data);
      const done=new Promise((resolve,reject)=>{
        recorder.onstop=resolve;
        recorder.onerror=e=>reject(e.error);
      });
      recorder.start();
      for(let i=0;i<12;i++){
        draw(i);
        await new Promise(resolve=>setTimeout(resolve,90));
      }
      recorder.stop();
      await done;
      const reader=new FileReader();
      const video=await new Promise((resolve,reject)=>{
        reader.onload=()=>resolve(reader.result.split(",")[1]);
        reader.onerror=()=>reject(reader.error);
        reader.readAsDataURL(new Blob(chunks));
      });
      return {type:recorder.mimeType,image,video};
    } finally {
      for(const track of stream.getTracks())track.stop();
    }
  });
  const name="实况播放验证.png", bytes=Buffer.from(media.video,"base64");
  assert.equal(bytes.toString("ascii",4,8),"ftyp");
  await btn("添加实况照片").click();
  const pickers=dialog.locator("input[type=file]");
  await pickers.first().setInputFiles({name,mimeType:"image/png",buffer:Buffer.from(media.image,"base64")});
  await pickers.last().setInputFiles({name:"实况播放验证.mp4",mimeType:"video/mp4",buffer:bytes});
  await btn("确认配对并保存",dialog).click();
  await dialog.waitFor({state:"hidden"});
  await btn("查看照片 "+name).click();

  const video=dialog.locator("video[controls]");
  await video.scrollIntoViewIfNeeded();
  const played=await video.evaluate(async el=>{
    el.muted=true;
    const canvas=document.createElement("canvas");
    canvas.width=canvas.height=1;
    const ctx=canvas.getContext("2d",{willReadFrequently:true});
    let low=255,high=0,frames=0;
    const sample=()=>{
      ctx.drawImage(el,8,8,1,1,0,0,1,1);
      const red=ctx.getImageData(0,0,1,1).data[0];
      low=Math.min(low,red);high=Math.max(high,red);frames++;
      if(!el.ended)el.requestVideoFrameCallback(sample);
    };
    el.requestVideoFrameCallback(sample);
    await el.play();
    await new Promise((resolve,reject)=>{
      const timeout=setTimeout(()=>reject(Error("实况视频播放超时")),5000);
      el.onended=()=>{clearTimeout(timeout);resolve()};
      el.onerror=()=>{clearTimeout(timeout);reject(Error(el.error.message))};
    });
    return {width:el.videoWidth,height:el.videoHeight,time:el.currentTime,frames,change:high-low};
  });
  assert.deepEqual([played.width,played.height],[192,144]);
  assert(played.time>0.5&&played.frames>=2&&played.change>120,JSON.stringify(played));
  await dialog.getByText("实况视频已播完",{exact:true}).waitFor();
  const href=await dialog.getByRole("link",{name:/下载实况视频/}).getAttribute("href");
  const downloaded=await page.request.get(new URL(href,page.url()).href);
  assert(downloaded.ok());
  assert.deepEqual(await downloaded.body(),bytes);
  await btn("关闭",dialog).click();
  await nav("我的文件");
  console.log("实况配对、连续预览播放及原片下载通过",media.type,played);
};
