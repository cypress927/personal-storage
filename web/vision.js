(() => {
  'use strict';
  function resources(action, pack, id) {
    return request('/api/models',action ? {action,pack,id,confirm:action==='remove'} : undefined);
  }
  window.DriveVision = {
    status:()=>resources(), install:pack=>resources('install',pack), cancel:(pack,id)=>resources('cancel',pack,id),
    verify:pack=>resources('verify',pack), remove:pack=>resources('remove',pack),
    semantic:(query,trash)=>request('/api/semantic',{query,trash})
  };
})();
