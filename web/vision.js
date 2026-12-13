// Keep optional, CPU-intensive inference away from the application's event loop.
// Images and text go to a dedicated same-origin worker, never a cloud endpoint.
(() => {
  'use strict';
  const active = new Map();
  const close = (pack, message='分析已停止，可稍后重试') => {
    const task = active.get(pack);
    if (!task) return;
    active.delete(pack);
    clearTimeout(task.timer);
    task.worker.terminate();
    for (const job of task.queue.values()) job.reject(new Error(message));
    task.queue.clear();
  };
  function worker(pack) {
    if (active.has(pack)) return active.get(pack);
    const task = {worker:new Worker('/vision-worker.js'), queue:new Map(), ticket:0};
    const abort = () => {
      if (active.get(pack)===task) close(pack,'无法运行本地分析引擎，请检查浏览器支持及本机模型');
    };
    // Arm the timeout for the job at the head of the worker's FIFO only.
    task.schedule=()=>{
      clearTimeout(task.timer);
      task.timer = task.queue.size
        ? setTimeout(()=>close(pack,'分析超时，请重试或更换浏览器'),120000)
        : setTimeout(()=>close(pack),90000);
    };
    task.worker.onerror = abort;
    task.worker.onmessageerror = abort;
    task.worker.onmessage = ({data}) => {
      const job = task.queue.get(data.id);
      if (!job) return;
      task.queue.delete(data.id);
      if (data.error) job.reject(new Error(data.error));
      else job.resolve(data.value);
      task.schedule();
    };
    active.set(pack,task);
    return task;
  }
  function infer(pack, mode, payload) {
    return new Promise((resolve,reject) => {
      const task=worker(pack), id=++task.ticket;
      task.queue.set(id,{resolve,reject});
      if (task.queue.size===1) task.schedule();
      try { task.worker.postMessage({id,mode,payload}) }
      catch { close(pack,'浏览器无法传递图片，请重新打开页面后重试') }
    });
  }
  async function resources(action, pack) {
    const headers={'X-Drive':'1','Content-Type':'application/json'};
    if (typeof account!=='undefined' && account) headers['X-Drive-User']=String(account);
    let response, result;
    try {
      response = await fetch('/api/models',action ? {
        method:'POST',headers,body:JSON.stringify({action,pack,confirm:action==='remove'})
      } : {cache:'no-store',headers});
      result = await response.json();
    } catch {
      throw Error('连接中断，请刷新模型状态后核对结果');
    }
    if (!response.ok) throw new Error(result.error||'未能读取本机模型状态');
    if (!result.faces) close('faces');
    if (!result.semantic) close('clip');
    return result;
  }
  function dispose() {
    for (const pack of active.keys()) close(pack);
  }
  window.DriveVision = {
    threshold:0.34,
    status:()=>resources(), verify:pack=>resources('verify',pack), remove:pack=>resources('remove',pack),
    faces:blob=>infer('faces','faces',blob),
    classify:(blob,withScenes=true)=>infer('clip','image',{blob,withScenes}),
    async text(query) {
      if (!active.has('clip') && !(await resources()).semantic)
        throw Error('中文图文模型未就绪，请在管理员 → 照片索引检查安装');
      return infer('clip','text',String(query).trim());
    },
    score(a,b) {
      if (a?.length!==512 || b?.length!==512) return -1;
      let dot=0,aa=0,bb=0;
      for (let i=0;i<a.length;i++) {
        dot+=a[i]*b[i]; aa+=a[i]*a[i]; bb+=b[i]*b[i];
      }
      return aa && bb ? dot / Math.sqrt(aa*bb) : -1;
    },
    dispose
  };
  window.addEventListener('pagehide',dispose);
})();
