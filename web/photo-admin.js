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
  window.adminDestinations['照片索引']=[...Object.values(fields).map(([name])=>name),'照片分析模型',...Object.values(packs)];
  const assets=Vue.reactive({loaded:null,busy:false,error:''});
  let checking;
  function loadModels(action='status',pack,id) {
    if (checking) return checking;
    assets.busy=true;
    assets.error='';
    checking=DriveVision[action](pack,id).then(result=>{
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

  window.PhotoQueueMixin={
    data:()=>({statusTimer:null,statusError:''}),
    computed:{
      photoSummary(){return summarize(this.s)},
      photoMissing(){
        return Object.keys(packs).filter(pack=>assets.loaded&&!assets.loaded[pack]&&
          kinds.some(k=>fields[k][2]===pack && this.s.photoSettings?.[k]))
      },
      indexPaused(){const b=this.s.background;return b?.site.all||b?.mine.all}
    },
    watch:{
      's.photoSettings.epoch'(){if(this.user&&kinds.some(k=>fields[k][2]&&this.s.photoSettings?.[k]))loadModels()}
    },
    mounted(){
      if(this.publicToken)return;
      const observe=async()=>{
        this.statusTimer=null;
        try{
          const s=this.s;
          if(!document.hidden && this.user && s.background){
            const latest=await request('/api/background');
            if(this.s!==s||latest.owner!==this.user?.id)return;
            this.statusError='';
            const changed=s.background.rev!==latest.rev||s.indexEpoch!==latest.textEpoch||s.photoSettings.epoch!==latest.photoEpoch;
            if(changed){
              if(this.searching)this.indexChanged=true;
              else if(!this.busy&&!this.mode&&!this.processing&&!this.selection.length&&!this.error&&
                !document.querySelector('dialog[open],:active:is(button,a,input,select,textarea)')&&
                ['tasks','photos','files'].includes(this.page))await this.refresh();
              else if(this.page==='admin')Object.assign(s.background,{site:latest.site,pending:latest.pending,failed:latest.failed,limits:latest.limits});
            }else{s.background=latest}
          }
        }catch(e){this.statusError=e.message}
        finally{this.statusTimer=setTimeout(observe,['tasks','admin'].includes(this.page)?1500:3800)}
      };
      this.statusTimer=setTimeout(observe,1200);
    },
    beforeUnmount(){clearTimeout(this.statusTimer)}
  };
  window.PhotoTasks={
    props:{drive:Object},
    data:()=>({assets,packs}),
    computed:{summary(){return this.drive.photoSummary}},
    template:`
      <section class="panel card stack photo-ops">
        <div class="line-between"><h2>照片分析</h2>
          <small>已完成 {{summary.ready}} · 待处理 {{summary.pending}} · 失败 {{summary.failed.length}}</small>
        </div>
        <p class="muted">每张照片的每类索引各计一项。服务端在后台分析，回收站中的照片恢复后再处理。</p>
        <div v-if="drive.statusError||assets.error" class="notice">{{drive.statusError||assets.error}}</div>
        <p class="notice" v-if="drive.photoMissing.length">等待安装或修复{{drive.photoMissing.map(k=>packs[k]).join('、')}}。{{drive.user.admin?'请在照片索引中管理模型。':'请联系本机管理员。'}}</p>
        <div class="actions">
          <button v-if="drive.user.admin" @click="drive.openSetting({section:'照片索引'})">照片索引</button>
          <button :disabled="drive.refreshing" @click="drive.refreshNow()">{{drive.refreshing?'正在刷新…':'刷新分析状态'}}</button>
        </div>
      </section>`
  };

  window.PhotoSettings={
    props:{state:Object,run:Function,refresh:Function},
    emits:['settings'],
    data:()=>({fields,packs,assets,available,busy:false,message:'',modelMessage:'',failed:false,prompt:null,modelTimer:null,watchModels:false}),
    computed:{
      settings(){return this.state.photoSettings},
      queue(){return this.state.background},
      locked(){return this.busy || assets.busy},
      job(){return assets.loaded?.job},
      downloading(){return ['downloading','publishing','cancelling'].includes(this.job?.phase)},
      modelLocked(){return this.locked || !assets.loaded?.localAdmin || this.downloading}
    },
    mounted(){
      this.watchModels=true;
      loadModels().then(()=>this.pollModels());
    },
    beforeUnmount(){this.watchModels=false;clearTimeout(this.modelTimer)},
    methods:{
      bytes:n=>asBytes(n),
      async refreshStats(){
        if(this.locked)return;
        this.busy=true;
        try{
          this.failed=!await this.refresh();
          this.message=this.failed?'未能读取统计，请重试。':'已更新全站照片索引统计。';
        }finally{this.busy=false}
      },
      pollModels(){
        clearTimeout(this.modelTimer);
        if (!this.watchModels || !this.downloading) return;
        this.modelTimer=setTimeout(async()=>{
          const job=this.job;
          if(!this.locked){
            try {
              const current=await DriveVision.status();
              if(this.watchModels && job===this.job && !this.locked){
                assets.loaded=current;
                assets.error='';
              }
            } catch(e) {
              if(this.watchModels && job===this.job && !this.locked) assets.error=e.message;
            }
          }
          this.pollModels();
        },1200);
      },
      installLabel(pack){
        if(this.job?.pack===pack && this.job.phase==='failed')return '重试下载';
        return assets.loaded?.present[pack]?'下载并修复':'下载并安装';
      },
      active(pack){return kinds.some(k=>fields[k][2]===pack && this.settings[k])},
      ask(action,kind,title){
        if (this.locked) return;
        this.prompt={action,kind,title,epoch:this.settings.epoch,error:''};
        this.$nextTick(()=>openDriveDialog(this.$refs.confirm,this.$refs.cancel));
      },
      dismiss(){
        if(this.busy||assets.busy)return;
        this.$refs.confirm.close();
        this.prompt=null;
      },
      async apply(){
        const {action,kind,title,epoch}=this.prompt;
        if (this.locked || epoch!==this.settings.epoch) return;
        this.prompt.error='';
        const ok=action==='remove'
          ? await this.modelAction(action,kind)
          : await this.update({action,kind,confirm:true,epoch},title+'已提交');
        if(!this.prompt)return;
        if(ok){
          this.$refs.confirm?.close();
          this.prompt=null;
        }else{
          this.prompt.error=this.message||assets.error;
          this.$nextTick(()=>this.$refs.formError?.focus());
        }
      },
      async update(payload,status){
        if (this.locked) return;
        this.busy=true;
        this.modelMessage='';
        this.message='';
        this.failed=false;
        try {
          await this.run(payload,this.prompt);
          this.message=status;
          return true;
        } catch(e){
          this.failed=true;
          this.message=e.message;
          if(!e.unconfirmed)await this.refresh();
          return false;
        }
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
        await loadModels(action,pack,this.job?.id);
        if (!assets.error) {
          if(action==='status') this.modelMessage='已刷新模型状态';
          if(action==='remove') this.modelMessage=packs[pack]+'已移除';
          if(action==='verify') this.modelMessage=packs[pack]+'校验通过';
          if(action==='install' && !this.downloading && assets.loaded?.[pack]) this.modelMessage=packs[pack]+'已就绪';
        } else if(action==='verify') {
          // Re-read availability after verification so that the repair action
          // becomes available if a previously valid resource has changed.
          try{assets.loaded=await DriveVision.status()}catch{assets.loaded=null}
        }
        this.pollModels();
        return !assets.error;
      }
    },
    template:`
    <div class="stack photo-ops">
      <section class="panel card stack">
        <div class="line-between"><h2>照片索引</h2><small>适用于所有账号 · 每项即时保存</small></div>
        <p class="muted">关闭后停止生成与匹配，已有索引可在重新开启时直接复用。重建成功后才替换对应结果。只有关闭后才能单独清除。人工标记与纠正会保留。</p>
        <div class="line-between">
          <span class="muted">全站统计 · 已有索引包含回收站，待处理和失败只计在用照片。</span>
          <div class="actions">
            <button class="link" :disabled="locked" @click="refreshStats">刷新统计</button>
            <button class="link" @click="$emit('settings','后台索引')">管理暂停与重试</button>
          </div>
        </div>
        <p role="status" class="index-result" :class="failed?'error':'muted'">{{message}}</p>
        <div v-for="([name,tip,pack],key) in fields" :key="key" class="photo-op" :data-setting="name">
          <div>
            <strong>{{name}} · {{settings[key]?'已开启':'已关闭'}}</strong>
            <small>{{tip}}</small>
            <small v-if="state.photoStats[key]">
              {{state.photoStats[key].count}} 条记录 · {{bytes(state.photoStats[key].bytes)}} · 待处理 {{queue.pending[key]||0}} · 失败 {{queue.failed[key]||0}}
              <span v-if="queue.site.all||queue.site[key]"> · 已暂停</span>
            </small>
            <small v-if="pack">{{assets.error?'检查失败':available(key)?'已安装':assets.loaded?'待安装':'正在检查'}} ·
              <button class="link" @click="$emit('settings','照片索引',packs[pack])">查看{{packs[pack]}}</button>
            </small>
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
        <p class="muted">点击下载后，网盘主机会联网获取固定资源并校验。关闭页面后仍继续，安装不会自动开启分析。图片和查询只在网盘主机处理。</p>
        <p class="index-result" :class="assets.error?'error':'muted'" role="status">{{assets.error||modelMessage||(state.remote?'请在网盘主机上打开本机地址管理模型。':'仅本机管理员可管理模型。')}}</p>
        <div class="photo-op" v-for="(name,pack) in packs" :key="pack" :data-setting="name">
          <div>
            <strong>{{name}} · {{!assets.loaded?'状态未知':assets.loaded[pack]?'已安装':assets.loaded.present[pack]?'缺失或损坏':'未安装'}}</strong>
            <small>安装后 {{assets.loaded?bytes(assets.loaded.expected[pack]):'—'}} · {{pack==='faces'?'人脸':'场景与物体、语义搜索'}}</small>
            <small v-if="active(pack)">移除前请先关闭依赖此模型的分析。</small>
            <template v-if="job?.pack===pack">
              <small :class="{error:job.phase==='failed'}" role="status">{{job.message}}</small>
              <template v-if="downloading">
                <progress class="model-download" :value="job.received" :max="job.total" :aria-label="name+'下载进度'"></progress>
                <small>已下载 {{bytes(job.received)}} / {{bytes(job.total)}}</small>
              </template>
            </template>
          </div>
          <div class="actions">
            <button v-if="downloading && job.pack===pack" :disabled="locked || job.phase!=='downloading'"
              :aria-label="'取消下载'+name" @click="modelAction('cancel',pack)">取消下载</button>
            <button v-else-if="!assets.loaded?.[pack]" :disabled="modelLocked" class="btn"
              :aria-label="installLabel(pack)+name" @click="modelAction('install',pack)">{{installLabel(pack)}}</button>
            <button :disabled="modelLocked||!assets.loaded?.present[pack]" :aria-label="'校验'+name" @click="modelAction('verify',pack)">校验</button>
            <button class="danger" :disabled="modelLocked||!assets.loaded?.present[pack]||active(pack)" :aria-label="'移除'+name"
              @click="ask('remove',pack,'移除'+name)">移除</button>
          </div>
        </div>
        <details>
          <summary>下载来源、离线安装和移除</summary>
          <p>模型来自 GitHub、Hugging Face 和 npm。人脸模型约 7.4 MB，中文图文模型约 202.2 MB。下载量包含运行资源压缩包，安装时需要额外暂存空间。模型不计入个人配额。图片文字识别已内置。</p>
          <p>离线部署可将已校验的 models 目录及许可文件复制到正在使用的程序旁，点“刷新模型状态”。使用仓库工具时请选择实际运行目录，dist 下的程序使用 dist/models。</p>
          <p>移除前请关闭依赖该模型的所有功能。已有索引将保留。</p>
        </details>
      </section>
      <dialog ref="confirm" aria-labelledby="photo-confirm-title" @cancel.prevent="dismiss">
        <form v-if="prompt" @submit.prevent="apply" :aria-busy="locked">
          <h2 id="photo-confirm-title">{{prompt.title}}</h2>
          <p v-if="prompt.action==='remove'">移除本机的{{packs[prompt.kind]}}，影响全部账号。保留照片、已有索引和人工标记。再次使用需要重新安装模型。</p>
          <template v-else>
            <p v-if="prompt.action!=='photoRebuild'">将清除所有账号（包括回收站）的{{fields[prompt.kind][0]}}自动分析结果，共 {{state.photoStats[prompt.kind].count}} 条。原图和人工标记会保留。</p>
            <p v-if="prompt.action==='photoRebuild'">服务端对所有账号逐张重新分析，成功后替换对应结果。保留原图和人工修正。回收站中的照片恢复后再处理。</p>
            <p v-else>无法撤销。重新开启后需要再次分析。</p>
          </template>
          <p v-if="prompt.epoch!==settings.epoch&&!locked" class="error" role="alert">设置已变化，请取消并重新检查。</p>
          <p v-else-if="prompt.error" class="error" role="alert" ref="formError" tabindex="-1">{{prompt.error}}</p>
          <footer>
            <button type="button" ref="cancel" :disabled="locked" @click="dismiss">取消</button>
            <button class="btn" :class="prompt.action==='photoRebuild'?'primary':'danger'" :disabled="locked||prompt.epoch!==settings.epoch">{{locked?'处理中…':prompt.title}}</button>
          </footer>
        </form>
      </dialog>
    </div>`
  };
})();
