const {pathToFileURL}=require("node:url");
const path=require("node:path");
const assert=require("node:assert/strict");

// Open the generated page directly. All styles and illustrations must still
// render with no network, on a phone as well as at desktop width.
module.exports=async function(browser){
  const context=await browser.newContext({offline:true});
  try{
    const page=await context.newPage();
    const file=pathToFileURL(path.resolve(__dirname,"../docs/网盘设计方案.html"));
    await page.goto(file.href);
    await page.evaluate(()=>Promise.all([...document.images].map(i=>i.decode())));
    const report=await page.evaluate(()=>({
      figures:document.images.length,
      inline:[...document.images].every(i=>i.src.startsWith('data:image/svg+xml;base64,')&&i.naturalWidth>0),
      links:[...document.links].every(a=>a.hash&&document.getElementById(a.hash.slice(1))),
      sections:document.querySelectorAll('main section').length,
      rows:document.querySelectorAll('#s3 table:first-of-type tbody tr').length
    }));
    assert.deepEqual(report,{figures:5,inline:true,links:true,sections:10,rows:11});
    await page.locator('nav a[href="#s3"]').click();
    assert.equal(new URL(page.url()).hash,"#s3");
    await page.locator("#size-files").check();
    assert.equal(await page.locator("#files img").evaluate(i=>i.clientWidth),1440);
    await page.locator("#size-files").uncheck();
    for(const width of [1366,390,320]){
      await page.setViewportSize({width,height:850});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    }
    console.log("离线文档验证通过，五张图、十个章节、十一项功能、页内链接和移动布局均可用");
  }finally{await context.close()}
};
