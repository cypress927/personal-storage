const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");

module.exports = async ({page,btn,url})=>{
  const action = async (name,fields)=>{
    const result=await page.request.post(url+"/api/action",{
      headers:{"X-Drive":"1"}, data:{action:name,key:randomUUID(),...fields}
    });
    assert.equal(result.status(),200);
    return result.json();
  };
  const state=async()=> (await page.request.get(url+"/api/state")).json();
  const publish=async(name,text,target)=>{
    const data=Buffer.from(text);
    const task=await action("createUpload",{name,parent:0,size:data.length,
      target:target?.id||0,target_rev:target?.rev||0});
    const part=await page.request.post(url+"/api/part?id="+task.id+"&offset=0",{
      headers:{"X-Drive":"1"},data
    });
    assert.equal(part.status(),200);
    const ready=await action("finishUpload",{id:task.id});
    const saved=await action("saveUpload",{id:task.id,rev:ready.rev});
    return (await state()).nodes.find(n=>n.id===saved.node);
  };
  const a=await publish("分享甲.txt","初版\n保留行");
  await publish("分享甲.txt","新版\n保留行",a);
  const b=await publish("分享乙.txt","你好");
  await page.goto(url);
  await page.reload();
  const dlg=page.locator(".collection-dialog[open]");
  const toolbar=page.locator(".toolbar");
  await btn("分享甲.txt 更多").click();
  await btn("历史版本").click();
  await btn("文本差异",dlg).first().click();
  await dlg.locator(".collection-diff .added",{hasText:"新版"}).waitFor();
  await dlg.locator(".collection-diff .removed",{hasText:"初版"}).waitFor();
  await btn("返回时间线",dlg).click();
  await btn("版本设置",dlg).last().click();
  await dlg.locator("textarea").fill("初稿留档");
  await dlg.getByRole("checkbox",{name:"指定保留"}).check();
  await btn("保存版本设置",dlg).click();
  await dlg.locator(".version-note",{hasText:"初稿留档"}).waitFor();
  await btn("分享此版本",dlg).last().click();
  await btn("取消",dlg).click();
  await dlg.locator(".version-note",{hasText:"初稿留档"}).waitFor();
  await btn("清理历史版本",dlg).click();
  await dlg.locator("input[type=number]").fill("0");
  await btn("预览清理",dlg).click();
  await dlg.getByText("已跳过受保护的版本",{exact:false}).waitFor();
  assert.equal(await btn("确认彻底删除",dlg).isEnabled(),false);
  await btn("关闭",dlg).click();
  await page.getByLabel("选择 "+a.name,{exact:true}).uncheck();
  for(const n of [b,a])await page.getByLabel("选择 "+n.name,{exact:true}).check();
  await btn("分享链接",toolbar).click();
  await dlg.getByLabel("分享版本 · "+a.name).selectOption(String(a.current));
  await dlg.locator("input[type=number]").fill("1");
  const prior=(await state()).shares.length;
  await require("./retry.cjs")(page, "collShare", dlg, btn("创建分享链接",dlg),
    ()=>dlg.locator("input[readonly]").waitFor());
  assert.equal((await state()).shares.length,prior+1);
  const address=await dlg.locator("input[readonly]").inputValue();
  await btn("分享管理",dlg).click();
  const shares=page.locator(".collection-shares");
  await shares.locator(".collection-due").first().waitFor();
  const link=shares.locator(".collection-share").filter({hasText:b.name});
  const filter=shares.getByLabel("分享状态",{exact:true});
  await filter.selectOption("active");
  await link.getByRole("checkbox").check();
  await btn("暂停分享",link).click();
  await link.waitFor({state:"hidden"});
  await filter.selectOption("paused");
  await link.waitFor();
  assert(!await link.getByRole("checkbox").isChecked());
  await btn("恢复分享",link).click();
  await link.waitFor({state:"hidden"});
  await filter.selectOption("all");
  await link.waitFor();
  const visitor=await page.context().browser().newPage();
  try {
    visitor.setDefaultTimeout(5000);
    await visitor.goto(address);
    await btn("查看分享清单",visitor).click();
    const rows=visitor.locator(".collection-public .collection-list form");
    await rows.nth(1).waitFor();
    assert.equal(await rows.count(),2);
    const versions=await rows.locator("[name=version]").evaluateAll(inputs=>inputs.map(i=>Number(i.value)));
    assert.deepEqual(versions,[b.current,a.current]);
    await shares.getByLabel("全选",{exact:false}).check();
    await btn("批量撤销",shares).click();
    await btn("撤销链接",dlg).click();
    await dlg.waitFor({state:"hidden"});
    await btn("刷新清单",visitor).click();
    await visitor.getByRole("alert").waitFor();
  } finally {await visitor.close()}
  console.log("浏览器验证通过：版本时间线、文本差异、保留保护、精确版本分享、到期提醒、清单领取及撤销");
};
