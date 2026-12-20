const {once}=require('node:events');
const {rm}=require('node:fs/promises');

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

module.exports={closeInstance,removeScratch};
