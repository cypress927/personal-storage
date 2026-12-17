(() => {
  'use strict';
  async function resources(action, pack, id) {
    const headers={'X-Drive':'1','Content-Type':'application/json'};
    if (typeof account!=='undefined' && account) headers['X-Drive-User']=String(account);
    let response, result;
    try {
      response = await fetch('/api/models',action ? {
        method:'POST',headers,body:JSON.stringify({action,pack,id,confirm:action==='remove'})
      } : {cache:'no-store',headers});
      result = await response.json();
    } catch {
      throw Error('连接中断，请刷新模型状态后核对结果');
    }
    if (!response.ok) throw new Error(result.error||'未能读取本机模型状态');
    return result;
  }
  window.DriveVision = {
    threshold:0.34,
    status:()=>resources(), install:pack=>resources('install',pack), cancel:(pack,id)=>resources('cancel',pack,id),
    verify:pack=>resources('verify',pack), remove:pack=>resources('remove',pack),
    text:query=>request('/api/embedding',{query}),
    score(a,b) {
      if (a?.length!==512 || b?.length!==512) return -1;
      let dot=0,aa=0,bb=0;
      for (let i=0;i<a.length;i++) {
        dot+=a[i]*b[i]; aa+=a[i]*a[i]; bb+=b[i]*b[i];
      }
      return aa && bb ? dot / Math.sqrt(aa*bb) : -1;
    },
  };
})();
