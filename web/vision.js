(() => {
  'use strict';
  function resources(action, pack, id) {
    return request('/api/models',action ? {action,pack,id,confirm:action==='remove'} : undefined);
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
