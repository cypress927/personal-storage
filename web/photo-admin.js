(() => {
  'use strict';
  const fields = {
    faces: ['人脸','提取人脸特征，在同一账号内按相似度归组。可在照片详情中纠正或忽略。','faces'],
    scenes: ['场景与物体','根据画面添加候选标签，同一张照片可以有多个标签。','clip'],
    semantic: ['语义搜索','用中文描述画面查找照片。搜索和新照片分析都需要中文图文模型。','clip'],
    geo: ['地理位置','读取原图内的 GPS 坐标，结合离线地名估算位置。优先使用手动位置。'],
    thumbs: ['缩略图','按需生成照片预览，不保留缩略图文件。关闭后仍可打开原图。']
  };
  const kinds=['geo','faces','scenes','semantic'];
  const packs={faces:'人脸模型',clip:'中文图文模型'};
  const assets=Vue.reactive({loaded:null,busy:false,error:''});
  let checking;
  function loadModels(action='status',pack) {
    if (checking) return checking;
    assets.busy=true;
    assets.error='';
    checking=DriveVision[action](pack).then(result=>{
      assets.loaded=result;
    }).catch(e=>{
      assets.error=e.message;
      if (action!=='verify') assets.loaded=null;
    }).finally(()=>{
      assets.busy=false;
      checking=null;
    });
    return checking;
  }
  const available=k=>!fields[k][2]||assets.loaded?.[fields[k][2]];
  function summarize(state) {
    const counts=Object.fromEntries(kinds.map(k=>[k,{ready:0,pending:0,error:0}]));
    const tasks=[],failed=[];
    let ready=0, pending=0;
    for (const n of state.nodes||[]) {
      if (!n.photo||n.trash) continue;
      const work=[];
      for (const k of kinds) {
        const status=n.photo.index[k];
        if (status==='off') continue;
        counts[k][status]++;
        if (status==='pending') {
          pending++;
          work.push(k);
        } else if (status==='ready') ready++;
        else if (status==='error') failed.push({node:n,kind:k,error:n.photo.errors[k]});
      }
      if (work.length) tasks.push({node:n,kinds:work});
    }
    return {counts,tasks,failed,ready,pending};
  }

  // Analyze only the untrashed, committed version. Never publish a result
  // after a setting change, logout or replacement of the source image.
  async function analyze(d,n,requested) {
    const epoch=d.s.photoSettings.epoch, owner=d.user.id, version=n.current;
    const current=()=>!document.hidden && d.user?.id===owner && d.s.photoSettings.epoch===epoch &&
      d.map[n.id]?.current===version && d.map[n.id].photo && !d.map[n.id].trash;
    const work=requested.filter(available);
    async function publish(kind,value,error) {
      if (!current()) return;
      await send({action:'photoIndex',epoch,id:n.id,version,kind,value,error});
    }
    if (work.includes('geo')) await publish('geo',null);
    if (!current() || !work.some(k=>k!=='geo')) return;
    const response=await fetch(d.url(version,true),{cache:'no-store',headers:{'X-Drive-User':String(owner)}});
    if (!response.ok) throw Error('无法读取照片，请刷新状态后重试');
    const blob=await response.blob();
    if (work.includes('faces')&&current()) {
      let faces, error;
      try {faces=await DriveVision.faces(blob)}
      catch(e){error=e.message}
      await publish('faces',faces,error);
    }
    const label=work.includes('scenes'), semantic=work.includes('semantic');
    if ((label||semantic)&&current()) {
      let data, error;
      try {data=await DriveVision.classify(blob,label)}
      catch(e){error=e.message}
      if (label) await publish('scenes',data?.scenes,error);
      if (semantic) await publish('semantic',data?.vector,error);
    }
  }
  window.PhotoQueueMixin={
    data:()=>({photoRunning:'',photoPaused:'',photoHold:false,photoTimer:null,photoDirty:false,photoRetry:[]}),
    computed:{
      photoSummary(){return summarize(this.s)},
      photoWork(){
        const batch=new Map();
        for (const {id,kind} of this.photoRetry) {
          const node=this.map[id];
          if (!node?.photo || node.trash || node.photo.index[kind]!=='error' || !available(kind)) continue;
          if (!batch.has(id)) batch.set(id,{node,kinds:[]});
          batch.get(id).kinds.push(kind);
          if (batch.size===8) break;
        }
        for (const job of this.photoSummary.tasks) {
          if (batch.size===8) break;
          if (!job.kinds.some(available) || batch.has(job.node.id)) continue;
          batch.set(job.node.id,job);
        }
        return Array.from(batch.values());
      },
      photoMissing(){
        return Object.keys(packs).filter(pack=>kinds.some(k=>fields[k][2]===pack &&
          !available(k) && (this.photoSummary.counts[k].pending||this.photoSummary.counts[k].error)));
      }
    },
    watch:{
      s(next,prev){
        if (!next.user) {
          DriveVision.dispose();
          this.photoRetry=[];
          this.photoPaused='';
          this.photoDirty=false;
        } else if (next.photoSettings?.epoch!==prev.photoSettings?.epoch) {
          this.photoRetry=[];
          this.photoPaused='';
          if (prev.photoSettings) DriveVision.dispose();
          if (kinds.some(k=>fields[k][2] && next.photoSettings?.[k])) loadModels();
        }
        this.queuePhotos();
      },
      photoWork(){this.queuePhotos()},
      photoHold(){this.queuePhotos()}
    },
    mounted(){
      document.addEventListener('visibilitychange',this.queuePhotos);
    },
    beforeUnmount(){
      document.removeEventListener('visibilitychange',this.queuePhotos);
      clearTimeout(this.photoTimer);
      DriveVision.dispose();
    },
    methods:{
      queuePhotos(){
        clearTimeout(this.photoTimer);
        if (document.hidden || !this.user || this.photoRunning || this.photoPaused || this.photoHold ||
            (!this.photoDirty && !this.photoWork.length)) return;
        this.photoTimer=setTimeout(this.processPhotos,450);
      },
      photoDeferred(){
        return document.hidden || this.busy || this.mode || this.syncing || this.processing ||
          Object.keys(this.running).length || this.searching || this.indexBusy ||
          this.selection.length || document.querySelector('dialog[open]');
      },
      async processPhotos(){
        if (!this.user || this.photoRunning || this.photoPaused || this.photoHold) return;
        if (this.photoDeferred()) {this.queuePhotos();return}
        const epoch=this.s.photoSettings.epoch, start=Date.now();
        try {
          // Bound each batch by time and count, then refresh once from the
          // server. A search or dialog keeps its current snapshot until done.
          if (!this.photoDirty) {
            for (const {node,kinds} of this.photoWork) {
              if (this.photoHold || this.photoDeferred() || this.s.photoSettings?.epoch!==epoch || Date.now()-start>5000) break;
              this.photoRunning=node.name;
              if (this.photoRetry.length) this.photoRetry=this.photoRetry.filter(r=>r.id!==node.id || !kinds.includes(r.kind));
              await analyze(this,node,kinds);
              this.photoDirty=true;
            }
          }
          if (this.photoDirty && !this.photoDeferred() && this.user) {
            this.photoRunning='正在核对结果';
            await this.refresh();
            if (this.error) throw Error(this.error);
            this.photoDirty=false;
          }
        } catch(e) {
          if (this.s.photoSettings?.epoch===epoch) this.photoPaused=e.message;
        } finally {
          this.photoRunning='';
          this.queuePhotos();
        }
      },
      async retryPhotos(failed=[]){
        if (this.photoRunning) return;
        this.photoRunning='正在核对任务';
        try {
          await loadModels();
          await this.refresh();
          this.photoPaused=this.error||'';
          this.photoDirty=false;
          this.photoRetry=failed.map(({node,kind})=>({id:node.id,kind}));
          if (!this.photoPaused && !assets.error) this.feedback(failed.length?'已安排重试照片分析':'已刷新照片分析状态');
        } finally {
          this.photoRunning='';
          this.queuePhotos();
        }
      }
    }
  };

  window.PhotoTasks={
    props:{drive:Object},
    data:()=>({fields,packs,assets,available}),
    computed:{summary(){return this.drive.photoSummary}},
    template:`
      <section class="panel card stack photo-ops">
        <div class="line-between"><h2>照片分析</h2>
          <small>已完成 {{summary.ready}} · 待处理 {{summary.pending}} · 失败 {{summary.failed.length}}</small>
        </div>
        <p class="muted">每张照片的每类索引各计一项。登录后在前台页面逐张分析，上传、搜索、选择文件或关闭页面时暂停。回收站内的照片恢复后再处理。</p>
        <p role="status" v-if="drive.photoRunning">正在处理 · {{drive.photoRunning}}</p>
        <p v-if="drive.photoHold" class="notice">当前页面已暂停。正在分析的照片会先处理完毕。刷新网页后恢复自动分析。</p>
        <div class="notice" v-if="drive.photoPaused">{{drive.photoPaused}}</div>
        <div class="notice" v-if="assets.error">{{assets.error}}</div>
        <p class="notice" v-else-if="assets.loaded && drive.photoMissing.length">
          待安装 {{drive.photoMissing.map(k=>packs[k]).join('、')}}。请联系本机管理员安装后刷新状态。
        </p>
        <div class="actions">
          <button v-if="drive.user.admin" @click="drive.openSetting({section:'照片索引'})">照片索引</button>
          <button @click="drive.photoHold=!drive.photoHold">{{drive.photoHold?'继续本页分析':'暂停本页分析'}}</button>
          <button :disabled="!!drive.photoRunning||assets.busy" @click="drive.retryPhotos()">{{drive.photoPaused?'重试照片分析':'刷新分析状态'}}</button>
          <button v-if="summary.failed.length" :disabled="drive.photoHold||!!drive.photoRunning||assets.busy||!summary.failed.some(t=>available(t.kind))"
            @click="drive.retryPhotos(summary.failed)">重试失败项</button>
        </div>
        <div class="photo-op" v-for="t in summary.failed" :key="t.node.id+'-'+t.kind">
          <span>{{t.node.name}} · {{fields[t.kind][0]}}<small>{{t.error}}</small></span>
          <div class="actions">
            <button class="link" @click="drive.locate(t.node)">打开位置</button>
            <button class="link" :disabled="drive.photoHold||!!drive.photoRunning||assets.busy||!available(t.kind)" @click="drive.retryPhotos([t])">重试</button>
          </div>
        </div>
      </section>`
  };

  window.PhotoSettings={
    props:{state:Object,run:Function},
    data:()=>({fields,packs,assets,available,busy:false,message:'',modelMessage:'',failed:false,prompt:null}),
    computed:{
      settings(){return this.state.photoSettings},
      summary(){return summarize(this.state)},
      locked(){return this.busy || assets.busy}
    },
    mounted(){loadModels()},
    methods:{
      bytes:n=>asBytes(n),
      active(pack){return kinds.some(k=>fields[k][2]===pack && this.settings[k])},
      ask(action,kind,title){
        if (this.locked) return;
        this.prompt={action,kind,title,epoch:this.settings.epoch};
        this.$nextTick(()=>openDriveDialog(this.$refs.confirm,this.$refs.cancel));
      },
      dismiss(){
        this.$refs.confirm.close();
        this.prompt=null;
      },
      async apply(){
        const {action,kind,title,epoch}=this.prompt;
        if (this.locked || epoch!==this.settings.epoch) return;
        this.dismiss();
        if (action==='remove') await this.modelAction(action,kind);
        else await this.update({action,kind,confirm:true,epoch},title+'已提交');
      },
      async update(payload,status){
        if (this.locked) return;
        this.busy=true;
        this.modelMessage='';
        this.message='';
        this.failed=false;
        try {
          await this.run(payload);
          this.message=status;
        } catch(e){this.failed=true;this.message=e.message}
        finally {this.busy=false}
      },
      set(kind,on){
        this.update({action:'photoSettings',epoch:this.settings.epoch,[kind]:on},
          fields[kind][0]+(on?'已开启':'已关闭')+(kind==='thumbs'?'':on?'，将补齐缺失的索引':'，保留原有索引'));
      },
      async modelAction(action,pack){
        if (this.locked) return;
        this.message='';
        this.modelMessage='';
        this.failed=false;
        await loadModels(action,pack);
        if (!assets.error) this.modelMessage=pack ? packs[pack]+(action==='verify'?'校验通过':'已移除') : '已刷新模型状态';
      }
    },
    template:`
    <div class="stack photo-ops">
      <section class="panel card stack">
        <div class="line-between"><h2>照片索引</h2><small>适用于所有账号 · 每项即时保存</small></div>
        <p class="muted">关闭后停止生成与匹配，已有索引可在重新开启时直接复用。重建会先清除该项的全部自动结果。只有关闭后才能单独清除。人工标记与纠正会保留。</p>
        <p class="muted">记录数和索引内容大小包含所有账号与回收站。待处理和失败只统计当前账号可分析的照片，具体原因和重试入口在「任务与记录 → 照片分析」。</p>
        <p role="status" v-if="message" :class="failed?'error':'notice'">{{message}}</p>
        <div v-for="([name,tip,pack],key) in fields" :key="key" class="photo-op">
          <div>
            <strong>{{name}} · {{settings[key]?'已开启':'已关闭'}}</strong>
            <small>{{tip}}</small>
            <small v-if="state.photoStats[key]">
              {{state.photoStats[key].count}} 条记录 · {{bytes(state.photoStats[key].bytes)}} · 待处理 {{summary.counts[key].pending}} · 失败 {{summary.counts[key].error}}
            </small>
            <small v-if="pack && !available(key)">{{assets.error?'检查失败':assets.loaded?'待安装':'正在检查'}} · {{packs[pack]}}</small>
          </div>
          <div class="actions">
            <button :aria-label="(settings[key]?'关闭':'开启')+name" :disabled="locked||(!settings[key]&&!available(key))"
              @click="set(key,!settings[key])">{{settings[key]?'关闭':'开启'}}</button>
            <template v-if="key!=='thumbs'">
              <button v-if="settings[key]" :aria-label="'重建'+name+'索引'" :disabled="locked||!available(key)"
                @click="ask('photoRebuild',key,'重建'+name+'索引')">重建</button>
              <button class="danger" v-else :aria-label="'清除'+name+'索引'" :disabled="locked||!state.photoStats[key].count"
                @click="ask('photoClear',key,'清除'+name+'索引')">清除索引</button>
            </template>
          </div>
        </div>
      </section>
      <section class="panel card stack">
        <div class="line-between"><h2>照片分析模型</h2>
          <button :disabled="locked" @click="modelAction('status')">{{assets.busy?'处理中…':'刷新模型状态'}}</button>
        </div>
        <p class="muted">只从本机模型目录加载，图片与查询不发送至第三方。人脸和场景识别可能出错。只有本机管理员可以校验或移除模型。请先关闭使用该模型的全部功能。</p>
        <p v-if="assets.error" class="error" role="alert">{{assets.error}}</p>
        <p v-else-if="modelMessage" class="notice" role="status">{{modelMessage}}</p>
        <div class="photo-op" v-for="(name,pack) in packs" :key="pack">
          <div>
            <strong>{{name}} · {{!assets.loaded?'状态未知':assets.loaded[pack]?'已安装':assets.loaded.present[pack]?'文件不完整':'未安装'}}</strong>
            <small v-if="assets.loaded">{{bytes(assets.loaded.bytes[pack])}} · {{pack==='faces'?'人脸':'场景与物体、语义搜索'}}</small>
          </div>
          <div class="actions">
            <button :disabled="locked||!assets.loaded?.present[pack]" :aria-label="'校验'+name" @click="modelAction('verify',pack)">校验</button>
            <button class="danger" :disabled="locked||!assets.loaded?.present[pack]||active(pack)" :aria-label="'移除'+name"
              @click="ask('remove',pack,'移除'+name)">移除</button>
          </div>
        </div>
        <details>
          <summary>安装或修复模型</summary>
          <p>人脸模型约 7.4 MB。中文图文模型约 202.2 MB。请保留模型目录中的许可证文件。</p>
          <p>在仓库根目录运行下方命令。可用 faces 或 clip 替换 all，只下载所需模型。程序位于 dist 目录时追加 --dist。完成后刷新模型状态。</p>
          <code>python3 tools/models.py install all</code>
          <p>Windows 可用 <code>py -3</code> 替换 python3。离线部署时把已校验的 models 目录复制到程序旁边。模型文件不计入账号配额。</p>
        </details>
      </section>
      <dialog ref="confirm" aria-labelledby="photo-confirm-title" @cancel.prevent="dismiss">
        <form v-if="prompt" @submit.prevent="apply">
          <h2 id="photo-confirm-title">{{prompt.title}}</h2>
          <p v-if="prompt.action==='remove'">移除本机的{{packs[prompt.kind]}}，影响全部账号。保留照片、已有索引和人工标记。再次使用需要重新安装模型。</p>
          <template v-else>
            <p>将清除所有账号（包括回收站）的{{fields[prompt.kind][0]}}自动分析结果，共 {{state.photoStats[prompt.kind].count}} 条。原图和人工标记会保留。</p>
            <p v-if="prompt.action==='photoRebuild'">各账号登录后逐张重新分析，回收站内的照片恢复后再处理。结果可能变化。</p>
            <p v-else>无法撤销。重新开启后需要再次分析。</p>
          </template>
          <p v-if="prompt.epoch!==settings.epoch" class="error">设置已变化，请取消并重新检查。</p>
          <footer>
            <button type="button" ref="cancel" @click="dismiss">取消</button>
            <button class="btn danger" :disabled="locked||prompt.epoch!==settings.epoch">{{prompt.title}}</button>
          </footer>
        </form>
      </dialog>
    </div>`
  };
})();
