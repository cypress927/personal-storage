const assert = require("node:assert/strict");

// A minimal MOV track with no decodable frames exercises the fallback when
// a phone's original video format cannot be played by the local browser.
function movie(){
  const atom=(name,data)=>{
    const header=Buffer.alloc(8);
    header.writeUInt32BE(data.length+8);
    header.write(name,4);
    return Buffer.concat([header,data]);
  };
  const track=atom("mdia",atom("hdlr",Buffer.concat([Buffer.alloc(8),Buffer.from("vide")])));
  return Buffer.concat([atom("ftyp",Buffer.from("qt      ")),atom("moov",atom("trak",track)),
    atom("mdat",Buffer.from("video data"))]);
}

module.exports = async ({page,btn,nav,dialog,url,shot})=>{
  const wall=page.locator(".photo-page");
  const resize=(width,height)=>page.setViewportSize({width,height});
  const choose=async name=>btn(name,wall).click();
  const submit=async name=>{
    await btn(name,dialog).click();
    await dialog.waitFor({state:"hidden"});
  };
  const label=(name,scope=dialog)=>scope.getByLabel(name,{exact:true});
  const frames=()=>page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  async function reachable(target,scroll=true){
    if(scroll)await target.evaluate(el=>el.scrollIntoView({block:"center",inline:"nearest"}));
    await frames();
    const hit=await target.evaluate(el=>{
      const b=el.getBoundingClientRect();
      const at=document.elementFromPoint(b.x+b.width/2,b.y+b.height/2);
      if(b.width>0&&b.height>0&&at&&el.contains(at))return true;
      return [innerWidth,innerHeight,el.outerHTML.slice(0,150),b.x,b.y,at?.outerHTML.slice(0,100)];
    });
    assert.equal(hit,true,JSON.stringify(hit));
  }
  async function checkDialog(last){
    const title=dialog.locator("h2").first();
    await reachable(title,false);
    assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1&&el.scrollTop<=1&&el.scrollHeight>el.clientHeight));
    const b=await dialog.boundingBox();
    await page.mouse.move(b.x+9,b.y+b.height/2);
    for(const down of [true,false]){
      await page.mouse.wheel(0,down?3500:-3500);
      await page.waitForFunction(down=>{
        const el=document.querySelector("dialog.ph-dialog[open]");
        return down?el.scrollHeight-el.scrollTop-el.clientHeight<2:el.scrollTop<2;
      },down);
      await reachable(down?last:title,false);
    }
  }

  await resize(1440,900);
  await page.goto(url);
  await page.reload();
  await nav("媒体空间");
  const [first,second]=["天际-样片甲.png","天际-样片乙.png"];
  const png=async color=>Buffer.from(await page.evaluate(color=>{
    const canvas=document.createElement("canvas");
    canvas.width=180;canvas.height=135;
    const g=canvas.getContext("2d"),sky=g.createLinearGradient(0,0,0,135);
    sky.addColorStop(0,color);sky.addColorStop(1,"#ffe4b8");
    g.fillStyle=sky;g.fillRect(0,0,180,135);
    g.fillStyle="#fffbef";g.beginPath();g.arc(115,62,23,0,2*Math.PI);g.fill();
    g.fillStyle="#364a56";g.beginPath();g.moveTo(0,120);g.lineTo(70,76);g.lineTo(180,110);g.lineTo(180,135);g.lineTo(0,135);g.fill();
    return canvas.toDataURL().split(",")[1];
  },color),"base64");
  for(const [name,color] of [[first,"#5894a8"],[second,"#ed6f53"]]){
    const picker=page.waitForEvent("filechooser");
    await btn("上传照片和视频").click();
    await (await picker).setFiles({name,mimeType:"image/png",buffer:await png(color)});
    await btn("照片详情 "+name,wall).waitFor();
  }
  await wall.locator(".ph-image img").evaluateAll(imgs=>Promise.all(imgs.slice(0,2).map(img=>img.decode().catch(()=>{}))));
  await shot("photos");
  // Removing a star removes the item from this view and its action bar.
  await choose("收藏 "+first);
  await btn("取消收藏 "+first,wall).waitFor();
  await choose("收藏");
  await label("选择照片 "+first,wall).check();
  await choose("取消收藏 "+first);
  await label("选择照片 "+first,wall).waitFor({state:"detached"});
  assert.equal(await btn("移入回收站",wall).count(),0);
  await choose("媒体库");
  for(const name of [first,second])await label("选择照片 "+name,wall).check();
  await choose("添加到相册");
  const album="山间的落日";
  await label("相册名称").fill(album);
  await submit("添加");
  await choose("相册");
  await choose("打开相册 "+album);
  await choose("编辑相册");
  await label("封面").selectOption({index:1});
  assert(await btn("删除相册",dialog).isDisabled());
  await submit("保存");
  // Slow originals must not disappear on the slideshow timer. A failed read
  // stays on the same photo, and a late error from it cannot affect the next.
  const original=/\/api\/download\?version=\d+&preview=1$/;
  let release;
  const stalled=new Promise(resolve=>{release=resolve});
  const hold=async route=>{await stalled;await route.abort()};
  await page.route(original,hold,{times:1});
  try{
    await choose("查看照片 "+first);
    await dialog.getByText("正在加载图片…",{exact:true}).waitFor();
    await btn("幻灯片",dialog).click();
    await btn("暂停",dialog).waitFor();
    assert.equal(await dialog.locator(".ph-countdown").count(),0);
    release();
    await btn("重试预览",dialog).waitFor();
    assert(await btn("幻灯片",dialog).isDisabled());
    await resize(320,240);
    await reachable(btn("重试预览",dialog));
    await btn("重试预览",dialog).click();
    const picture=dialog.getByRole("img",{name:first,exact:true});
    await picture.waitFor();
    const stale=await picture.elementHandle();
    await btn("幻灯片",dialog).click();
    await dialog.locator(".ph-countdown").waitFor({state:"attached"});
    await btn("暂停",dialog).click();
    await btn("下一项",dialog).click();
    await dialog.getByRole("img",{name:second,exact:true}).waitFor();
    await stale.evaluate(img=>img.dispatchEvent(new Event("error")));
    await stale.dispose();
    await frames();
    assert.equal(await btn("重试预览",dialog).count(),0);
    assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await submit("关闭");
  }finally{
    release();
    await page.unroute(original,hold);
    await resize(1440,900);
  }
  await choose("照片详情 "+first);
  await label("拍摄时间").fill("2024-03-04T11:00");
  await label("地点名称").fill("西湖");
  await label("纬度").fill("30.25");
  await label("经度").fill("120.15");
  await submit("保存");
  await choose("时间与排序");
  await label("年份",wall).selectOption("2024");
  await label("时间分组",wall).selectOption("day");
  await choose("时间与排序");
  await btn("查看所有年份",wall).waitFor();
  await wall.getByText("2024 年 3 月 4 日",{exact:false}).first().waitFor();
  await choose("照片详情 "+first);
  assert.equal(await label("地点名称").inputValue(),"西湖");
  await btn("标记与纠正人物",dialog).click();
  await label("新人物名称").fill("临时标记");
  assert(await btn("新增人物标记",dialog).isDisabled());
  await btn("放弃本次标记修改",dialog).click();
  assert.equal(await label("新人物名称").inputValue(),"");
  await label("新人物名称").fill("晓荷");
  await submit("保存标记");
  await choose("人物");
  await choose("编辑人物 晓荷");
  await label("隐藏人物").check();
  await submit("保存");
  assert.equal(await btn("查看人物 晓荷",wall).count(),0);
  await label("显示隐藏的人物",wall).check();
  await choose("查看人物 晓荷");
  await btn("查看照片 "+first,wall).waitFor();

  await choose("地点");
  await wall.locator(".pm-dot").first().waitFor();
  await label("地点分组",wall).selectOption("place");
  await label("选择地点",wall).selectOption("西湖");
  await label("按距离查找",wall).check();
  await label("中心纬度",wall).fill("30.25");
  await label("中心经度",wall).fill("120.15");
  await label("半径（公里）",wall).fill("0.5");
  await btn("查看照片 "+first,wall).waitFor();
  assert.equal(await btn("查看照片 "+second,wall).count(),0);
  await wall.locator(".pm-chart").evaluate(el=>el.scrollIntoView({block:"center"}));
  await shot("photo-map");
  await resize(320,240);
  await reachable(btn("用地图中心",wall));
  await reachable(btn("查看照片 "+first,wall));
  await choose("媒体库");
  await choose("时间与排序");
  await label("时间来源",wall).selectOption("uploaded");
  await choose("重置时间与排序");
  assert.equal(await label("时间来源",wall).inputValue(),"taken");
  await choose("时间与排序");
  await choose("查看照片 "+first);
  await btn("下一项",dialog).click();
  await btn("上一项",dialog).click();
  await btn("幻灯片",dialog).click();
  await btn("暂停",dialog).click();
  await btn("全屏",dialog).click();
  await reachable(btn("退出全屏",dialog));
  await submit("关闭");

  await label("选择照片 "+second,wall).check();
  await choose("更多操作");
  for(const [w,h] of [[1280,720],[960,541],[960,540],[761,360],[760,360],[640,300],[390,844],[320,240]]){
    await resize(w,h);
    await reachable(btn("上传照片和视频"));
    await reachable(btn("移动到文件空间",wall));
    await reachable(btn("照片详情 "+first,wall));
    await reachable(label("选择照片 "+second,wall));
    assert(await label("选择照片 "+second,wall).evaluate(el=>{
      const card=el.closest("article");
      return card.scrollHeight<=card.clientHeight+1;
    }),"选中照片不应出现嵌套滚动条");
    assert(await page.evaluate(()=>["main.main",".photo-page"].every(s=>{
      const el=document.querySelector(s);
      return el.scrollWidth<=el.clientWidth+1;
    })),"媒体库横向溢出 "+w+"×"+h);
  }
  await resize(960,600);
  await choose("照片详情 "+first);
  const enlarged=await page.addStyleTag({content:":root { font-size: 24px !important }"});
  await resize(320,240);
  await checkDialog(btn("保存",dialog));
  await btn("标记与纠正人物",dialog).click();
  await checkDialog(btn("保存标记",dialog));
  await submit("取消");
  await reachable(btn("添加实况照片"));
  await reachable(btn("照片详情 "+second,wall));
  await enlarged.evaluate(el=>el.remove());
  await resize(1440,900);
  await choose("相册");
  await choose("打开相册 "+album);
  await label("选择照片 "+second,wall).check();
  await choose("从相册移除");
  await submit("移除");
  assert.equal(await btn("查看照片 "+second,wall).count(),0);
  await choose("媒体库");
  await btn("查看照片 "+second,wall).waitFor();
  await label("选择照片 "+second,wall).check();
  await choose("更多操作");
  await choose("复制到文件空间");
  await submit("确认复制到文件空间");
  await label("选择照片 "+second,wall).check();
  await choose("更多操作");
  await choose("移动到文件空间");
  await dialog.getByText(/目标文件夹同名/).waitFor();
  assert(await btn("确认移动到文件空间",dialog).isDisabled());
  await btn("改为复制并保留原件",dialog).click();
  assert(await btn("确认复制到文件空间",dialog).isDisabled());
  await submit("取消");

  const live="天际-实况.png";
  await btn("添加实况照片").click();
  await dialog.locator("input[type=file]").first().setInputFiles({
    name:live,mimeType:"image/png",buffer:await png("#766ec1")
  });
  await dialog.locator("input[type=file]").last().setInputFiles({
    name:"天际-实况.MOV",mimeType:"video/quicktime",buffer:movie()
  });
  await resize(320,240);
  await reachable(btn("确认配对并保存",dialog));
  await require("./retry.cjs")(page,"livePair",dialog,btn("确认配对并保存",dialog),async()=>{
    await dialog.waitFor({state:"hidden"});
  });
  await btn("查看照片 "+live,wall).waitFor();
  assert(await label("选择照片 "+live,wall).isChecked());
  await choose("照片详情 "+live);
  await dialog.getByText(/浏览器无法播放实况视频/).waitFor();
  await reachable(btn("重试加载视频",dialog));
  await btn("重试加载视频",dialog).click();
  await dialog.getByText(/浏览器无法播放实况视频/).waitFor();
  await reachable(dialog.getByRole("link",{name:/下载实况视频/}));
  await reachable(btn("打包原图和视频",dialog));
  await submit("取消");
  if(!await btn("移动到文件空间",wall).isVisible())await choose("更多操作");
  await choose("移动到文件空间");
  await dialog.getByText(/无法跨空间转移/).waitFor();
  assert(await btn("确认移动到文件空间",dialog).isDisabled());
  await submit("取消");
  await resize(1440,900);
  // Choose the newer Live Photo first. Neither list may sort by version id,
  // and its companion must remain adjacent to the still image.
  await label("选择照片 "+first,wall).check();
  await choose("分享链接");
  await dialog.getByText(/接收者可下载 3 份/).waitFor();
  await btn("创建分享链接",dialog).click();
  await dialog.getByText(/已固定 3 个文件版本/).waitFor();
  const address=await dialog.getByLabel("本机链接").inputValue();
  await submit("分享管理");
  const share=page.locator(".collection-share").filter({hasText:live});
  await share.locator("summary").click();
  const names=[live,"天际-实况.MOV",first];
  assert.deepEqual((await share.locator(".collection-list span").allTextContents())
      .map(row=>row.split(" · ")[0]),names);
  const visitor=await page.context().browser().newPage();
  try{
    visitor.setDefaultTimeout(5000);
    await visitor.goto(address);
    await btn("查看分享清单",visitor).click();
    const files=visitor.locator(".collection-public .collection-list strong");
    await files.nth(2).waitFor();
    assert.deepEqual(await files.allTextContents(),names);
  }finally{await visitor.close()}
  await btn("撤销链接",share).click();
  await submit("撤销链接");
  await nav("我的文件");
  await page.locator(".filename",{hasText:second}).first().waitFor();
};
