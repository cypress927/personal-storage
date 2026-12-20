const {once}=require('node:events');
const fs=require('node:fs');
const {rm}=require('node:fs/promises');
const path=require('node:path');

const work=path.resolve(__dirname,'../.work');

// As in support.py, prebuilt inputs stay in .work, only instances use the
// per-module directory. Never take an arbitrary path from the environment.
function createInstance(prefix){
  const name=process.env.CLOUD_DRIVE_TEST_TMP;
  let parent=work;
  if(name!==undefined){
    if(!/^t-[A-Za-z0-9_-]+$/.test(name))throw new Error('测试临时目录名称无效');
    parent=path.join(work,'tmp',name);
    for(const dir of [work,path.join(work,'tmp'),parent]){
      const entry=fs.lstatSync(dir);
      if(!entry.isDirectory()||entry.isSymbolicLink())
        throw new Error('测试临时目录必须是仓库 .work/tmp 内的普通目录');
    }
  }
  return fs.mkdtempSync(path.join(parent,prefix));
}

// On Windows the executable or a browser download may still be busy just
// after shutdown. Retry transient locks, but surface persistent failures.
function removeScratch(directory){
  return rm(directory,{recursive:true,force:true,maxRetries:5});
}

async function closeInstance(root,browser,server,signal){
  try {
    if(browser)await browser.close();
  } finally {
    if(server?.pid && server.exitCode===null && server.signalCode===null){
      const closed=once(server,'close');
      server.kill(signal);
      await closed;
    }
    await removeScratch(root);
  }
}

module.exports={work,createInstance,closeInstance,removeScratch};
